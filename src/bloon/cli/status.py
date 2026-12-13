"""Bloon CLI - Status dashboard command.

# Future: Shipping velocity tracking
# Detect "lulls" in productivity - no commits/PRs in N hours.
# Could track: commits per day, PRs merged, tasks completed.
# "Rubber hits the road" metric for actual code production vs. planning.
"""

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import click
import yaml
from rich.markup import escape

from bloon.cli.common import (
    console,
    error_console,
    focus_root,
    focused_task_id,
    format_duration,
    get_db,
)
from bloon.cli.main import main
from bloon.config import get_project_from_cwd
from bloon.db import (
    get_activity,
    get_focus,
    get_interrupted_sessions,
    get_recent_activity,
    get_subtask_progress,
    get_task,
    get_total_session_time,
    list_focus,
    list_projects,
    list_tasks,
    queue_list,
    queue_next,
)
from bloon.identity import CLAIM_FIELDS, format_claim


def _format_time_ago(timestamp_str: str) -> str:
    """Format a timestamp as relative time (e.g., '2 hours ago')."""
    try:
        # Handle ISO format with or without timezone
        ts = timestamp_str.replace("Z", "+00:00").replace(" ", "T")
        if "+" not in ts and "-" not in ts[10:]:
            # No timezone info, assume local
            dt = datetime.fromisoformat(ts)
            now = datetime.now()
        else:
            dt = datetime.fromisoformat(ts)
            now = datetime.now(dt.tzinfo) if dt.tzinfo else datetime.now()

        delta = now - dt
        seconds = delta.total_seconds()

        if seconds < 60:
            return "just now"
        elif seconds < 3600:
            minutes = int(seconds / 60)
            return f"{minutes}m ago"
        elif seconds < 86400:
            hours = int(seconds / 3600)
            return f"{hours}h ago"
        else:
            days = int(seconds / 86400)
            return f"{days}d ago"
    except Exception:
        return timestamp_str[:16]


def _get_priority_tasks(conn, max_priority: int = 1) -> list[dict]:
    """Get open P0/P1 tasks across all projects."""
    all_high_priority = []
    for priority in range(0, max_priority + 1):
        tasks = list_tasks(conn, priority=priority, status="open")
        # Filter to only top-level tasks (not subtasks)
        top_level = [t for t in tasks if not t.get("parent_id")]
        all_high_priority.extend(top_level)
    return all_high_priority


def _build_status_data(
    conn, hours: int = 24, project: str | None = None, all_roots: bool = False
) -> dict:
    """Build the complete status dashboard data.

    Args:
        conn: Database connection
        hours: Hours of recent activity to include
        project: Filter to specific project (None = all projects)
        all_roots: Report interrupted sessions from every worktree instead of
            only the current one
    """
    data = {
        "current_focus": None,
        "focus_task": None,
        "umbrella_progress": None,
        "queue": {
            "count": 0,
            "next": None,
            "items": [],
        },
        "priority_tasks": {
            "p0": [],
            "p1": [],
        },
        "recent_activity": [],
        "interrupted_sessions": [],
        "projects": [],
        "filtered_project": project,  # Track what filter is applied
    }

    data["claimed_tasks"] = [
        {key: task.get(key) for key in ("id", "title", "status", *CLAIM_FIELDS)}
        for task in list_tasks(conn, project=project)
        if task.get("claimed_machine")
    ]

    # Current focus
    focus_id = focused_task_id(conn)
    if focus_id:
        data["current_focus"] = focus_id
        focus_task = get_task(conn, focus_id)
        if focus_task:
            data["focus_task"] = {
                "id": focus_task["id"],
                "title": focus_task["title"],
                "status": focus_task["status"],
                "priority": focus_task["priority"],
                "project": focus_task["project"],
                **{key: focus_task.get(key) for key in CLAIM_FIELDS},
            }

            # Check if focus is on a subtask - show parent progress
            if focus_task.get("parent_id"):
                parent_id = focus_task["parent_id"]
                parent_task = get_task(conn, parent_id)
                if parent_task:
                    done, total = get_subtask_progress(conn, parent_id)
                    percent = (done / total * 100) if total > 0 else 0
                    data["umbrella_progress"] = {
                        "parent_id": parent_id,
                        "parent_title": parent_task["title"],
                        "completed": done,
                        "total": total,
                        "percent": percent,
                    }
            else:
                # Check if focus itself has subtasks
                done, total = get_subtask_progress(conn, focus_id)
                if total > 0:
                    percent = (done / total * 100) if total > 0 else 0
                    data["umbrella_progress"] = {
                        "parent_id": focus_id,
                        "parent_title": focus_task["title"],
                        "completed": done,
                        "total": total,
                        "percent": percent,
                    }

            # Add time spent on focus
            total_seconds = get_total_session_time(conn, focus_id)
            if total_seconds:
                data["focus_task"]["time_spent"] = format_duration(total_seconds)

    # Work queue - scope to current worktree only when viewing the cwd project
    from bloon.config import get_worktree_from_cwd

    detected_project = get_project_from_cwd()
    worktree_id = get_worktree_from_cwd() if project and project == detected_project else None
    queue_items = queue_list(conn, project=project, worktree_id=worktree_id)
    data["queue"]["count"] = len(queue_items)
    data["queue"]["items"] = [
        {
            "position": item["position"],
            "task_id": item["task_id"],
            "title": item["title"],
            "priority": item["priority"],
        }
        for item in queue_items[:5]  # Top 5 items
    ]

    # "next" is the first actionable queue task under the shared selection rule
    # (`queue next`, `suggest`), not merely the first queue row.
    next_task = queue_next(
        conn,
        project=project,
        worktree_id=worktree_id,
        exclude=get_tasks_focused_elsewhere(conn),
    )
    if next_task:
        data["queue"]["next"] = {
            "id": next_task["id"],
            "title": next_task["title"],
            "priority": next_task["priority"],
            "parent_id": next_task.get("parent_id"),
        }

    # Priority tasks (P0 and P1) - filtered by project if specified
    p0_tasks = list_tasks(conn, priority=0, status="open", project=project)
    p1_tasks = list_tasks(conn, priority=1, status="open", project=project)

    # Filter to top-level tasks only
    data["priority_tasks"]["p0"] = [
        {"id": t["id"], "title": t["title"], "project": t["project"]}
        for t in p0_tasks
        if not t.get("parent_id")
    ]
    data["priority_tasks"]["p1"] = [
        {"id": t["id"], "title": t["title"], "project": t["project"]}
        for t in p1_tasks
        if not t.get("parent_id")
    ]

    # Recent activity (last N hours) - filtered by project if specified
    activity = get_recent_activity(conn, limit=50)  # Fetch more to allow filtering
    cutoff = datetime.now() - timedelta(hours=hours)
    recent = []
    for a in activity:
        # Filter by project if specified
        if project and a.get("task_project") != project:
            continue

        try:
            ts = a["created_at"].replace("Z", "+00:00").replace(" ", "T")
            if "+" not in ts and "-" not in ts[10:]:
                dt = datetime.fromisoformat(ts)
            else:
                dt = datetime.fromisoformat(ts)
                if dt.tzinfo:
                    cutoff = datetime.now(dt.tzinfo) - timedelta(hours=hours)

            if dt >= cutoff:
                recent.append(
                    {
                        "task_id": a["task_id"],
                        "task_title": a.get("task_title", ""),
                        "project": a.get("task_project", ""),
                        "event_type": a["event_type"],
                        "note": a.get("note"),
                        "time_ago": _format_time_ago(a["created_at"]),
                        "created_at": a["created_at"],
                    }
                )
        except Exception:
            continue

    data["recent_activity"] = recent[:10]  # Limit to 10

    # Interrupted sessions from this worktree (every worktree with --global),
    # filtered by project if specified. They are suggestions and never change focus.
    interrupted = get_interrupted_sessions(
        conn, worktree_root=None if all_roots else str(focus_root())
    )
    filtered_sessions = []
    for s in interrupted:
        task_id = s.get("task_id")
        # Filter by project if specified
        if project and task_id:
            task = get_task(conn, task_id)
            if task and task.get("project") != project:
                continue
        filtered_sessions.append(
            {
                "session_id": s["id"],
                "task_id": task_id,
                "started_at": s["started_at"],
                "time_ago": _format_time_ago(s["started_at"]),
            }
        )
        if len(filtered_sessions) >= 5:
            break
    data["interrupted_sessions"] = filtered_sessions

    # Projects summary
    projects = list_projects(conn)
    data["projects"] = [{"name": p["name"], "prefix": p["prefix"]} for p in projects]

    return data


def _render_status(data: dict) -> None:
    """Render status dashboard to console."""
    console.print()

    # Show project scope indicator
    filtered_project = data.get("filtered_project")
    if filtered_project:
        console.print(f"[dim]Showing: {filtered_project} (use --global for all projects)[/dim]")
    else:
        console.print("[dim]Showing: all projects[/dim]")
    console.print()

    # Section 1: Current Focus
    if data["current_focus"]:
        focus = data["focus_task"]
        if focus:
            priority_str = f"P{focus['priority']}"
            console.print(
                f"[bold cyan]📍 Current Focus:[/bold cyan] "
                f"{focus['id']} - {escape(focus['title'])} ({priority_str})"
            )
            if claim := format_claim(focus):
                console.print(f"   Claim: {claim}", markup=False, no_wrap=True, overflow="ellipsis")
            if focus.get("time_spent"):
                console.print(f"   [dim]Linked session time: {focus['time_spent']}[/dim]")
        else:
            console.print(
                f"[bold cyan]📍 Current Focus:[/bold cyan] "
                f"{data['current_focus']} [red](not found)[/red]"
            )
    else:
        console.print("[dim]No current focus set[/dim]")

    claims = [t for t in data["claimed_tasks"] if t["id"] != data["current_focus"]]
    if claims:
        console.print("\n[bold]Claimed tasks:[/bold]")
        for task in claims:
            console.print(
                f"   {task['id']}: {format_claim(task)}",
                markup=False,
                no_wrap=True,
                overflow="ellipsis",
            )
        console.print(
            "   [dim]Claims are advisory and sync with the task; unfocus does not release "
            "them. Done or reopen clears a claim.[/dim]"
        )

    # Section 2: Umbrella Progress (if applicable)
    if data["umbrella_progress"]:
        prog = data["umbrella_progress"]
        bar_filled = int(prog["percent"] / 10)
        bar_empty = 10 - bar_filled
        bar = "█" * bar_filled + "░" * bar_empty
        console.print(
            f"\n[bold]📊 Progress:[/bold] {prog['parent_id']} - {escape(prog['parent_title'])}"
        )
        console.print(f"   [{bar}] {prog['completed']}/{prog['total']} ({prog['percent']:.0f}%)")

    # Section 3: Interrupted Sessions (show first if any)
    if data["interrupted_sessions"]:
        count = len(data["interrupted_sessions"])
        console.print(f"\n[bold yellow]⚠️  Interrupted Sessions ({count}):[/bold yellow]")
        for s in data["interrupted_sessions"][:3]:
            task_info = f" on {s['task_id']}" if s.get("task_id") else ""
            console.print(f"   • {s['session_id'][:8]}...{task_info} ({s['time_ago']})")

    # Section 4: Priority Tasks (P0s are critical)
    p0_tasks = data["priority_tasks"]["p0"]
    p1_tasks = data["priority_tasks"]["p1"]

    if p0_tasks:
        console.print("\n[bold red]🔴 Critical (P0):[/bold red]")
        for t in p0_tasks[:3]:
            console.print(f"   • {t['id']} - {escape(t['title'])} ({escape(t['project'])})")

    if p1_tasks:
        console.print("\n[bold yellow]🟡 High Priority (P1):[/bold yellow]")
        for t in p1_tasks[:5]:
            console.print(f"   • {t['id']} - {escape(t['title'])} ({escape(t['project'])})")

    # Section 5: Work Queue
    if data["queue"]["count"] > 0:
        console.print(f"\n[bold]📋 Work Queue ({data['queue']['count']} items):[/bold]")
        next_task = data["queue"]["next"]
        if next_task:
            parent_id = next_task.get("parent_id")
            parent_note = f" (subtask of {parent_id})" if parent_id else ""
            console.print(
                f"   [green]Next:[/green] {next_task['id']} - "
                f"{escape(next_task['title'])}{parent_note}"
            )
            # Skip items[0] since we just displayed it as "next"
            remaining_items = data["queue"]["items"][1:4]
        else:
            # No next task (shouldn't happen if count > 0, but be safe)
            remaining_items = data["queue"]["items"][0:3]

        # Show a few more queue items
        for item in remaining_items:
            console.print(f"   • {item['task_id']} - {escape(item['title'])}")
        if data["queue"]["count"] > 4:
            console.print(f"   [dim]... and {data['queue']['count'] - 4} more[/dim]")
    else:
        console.print("\n[dim]Work queue is empty[/dim]")

    # Section 6: Recent Activity
    if data["recent_activity"]:
        console.print("\n[bold]📝 Recent Activity:[/bold]")
        for a in data["recent_activity"][:5]:
            event = a["event_type"]
            note = a.get("note")
            if note and len(note) > 50:
                note_str = f": {note[:50]}..."
            elif note:
                note_str = f": {note}"
            else:
                note_str = ""
            console.print(
                f"   • {a['task_id']} \\[{escape(event)}]{escape(note_str)} ({a['time_ago']})"
            )

    # Section 7: Quick suggestions if no focus
    if not data["current_focus"]:
        console.print("\n[bold]💡 Suggestions:[/bold]")
        if p0_tasks:
            console.print(f"   • Critical P0 needs attention: [bold]{p0_tasks[0]['id']}[/bold]")
        elif data["queue"]["next"]:
            next_id = data["queue"]["next"]["id"]
            console.print(f"   • Continue with queue: [bold]bloon focus {next_id}[/bold]")
        elif p1_tasks:
            console.print(f"   • Start high priority: [bold]bloon focus {p1_tasks[0]['id']}[/bold]")
        else:
            console.print("   • Run [bold]bloon list[/bold] to see all tasks")

    console.print()


@main.command()
@click.argument("project_arg", required=False, default=None)
@click.option("-p", "--project", help="Filter to specific project")
@click.option("-g", "--global", "show_global", is_flag=True, help="Show all projects")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("--hours", default=24, help="Hours of recent activity to show (default: 24)")
def status(project_arg, project, show_global, json_output, hours):
    """Show bird's-eye view of work status.

    Displays a dashboard with:
    - Current focus task
    - Umbrella/roadmap progress (if working on subtasks)
    - P0 and P1 priority tasks
    - Work queue state
    - Recent activity
    - Interrupted sessions needing recovery, from the current worktree

    By default, auto-detects current project from working directory and
    filters to that project. Use --global to see all projects and interrupted
    sessions from every worktree, or --project to specify a different project.

    Shows where you are in the overall flow of work across many tasks.

    \b
    Examples:
        bloon status              # Auto-detect project from cwd
        bloon status --global     # Show all projects
        bloon status -p bloon     # Filter to bloon project
        bloon status bloon        # Same as above (positional)
        bloon status --hours 48   # Show 48h of activity
    """
    from bloon.db import get_project

    conn = get_db()

    # Resolve positional project arg
    if project_arg and not project:
        if get_project(conn, project_arg):
            project = project_arg

    # Determine project filter
    if show_global:
        # Explicit global flag - show everything
        effective_project = None
    elif project:
        # Explicit project specified
        effective_project = project
    else:
        # Try to auto-detect from cwd
        effective_project = get_project_from_cwd()
        # If no project detected, fall back to global view

    data = _build_status_data(conn, hours=hours, project=effective_project, all_roots=show_global)

    if json_output:
        click.echo(json.dumps(data, indent=2))
        return

    _render_status(data)


# =============================================================================
# Worktrees command
# =============================================================================


def _get_project_config() -> tuple[dict | None, str | None]:
    """Load project-config.yaml from current directory.

    Returns:
        Tuple of (config_dict, error_message).
        If successful: (config, None)
        If file missing: (None, "missing")
        If parse error: (None, "parse_error: <details>")
        If schema error: (None, "schema_error: expected dict, got <type>")
    """
    config_path = Path.cwd() / "project-config.yaml"
    if not config_path.exists():
        return None, "missing"
    try:
        with open(config_path) as f:
            config = yaml.safe_load(f)
    except OSError as e:
        return None, f"read_error: {e}"
    except yaml.YAMLError as e:
        return None, f"parse_error: {e}"

    # Validate schema - must be a dict
    if config is None:
        return None, "schema_error: file is empty"
    if not isinstance(config, dict):
        return None, f"schema_error: expected dict, got {type(config).__name__}"

    return config, None


def _get_worktree_focus(worktree_path: str, conn: sqlite3.Connection | None = None) -> str | None:
    """Get a configured worktree's focus from the local database."""
    path = Path(worktree_path).expanduser()
    if not path.is_dir():
        return None
    db = conn if conn is not None else get_db()
    row = get_focus(db, focus_root(path))
    return row["task_id"] if row else None


def get_tasks_focused_elsewhere(
    conn: sqlite3.Connection | None = None, cwd: Path | str | None = None
) -> set[str]:
    """Get task IDs focused in worktrees other than the current one.

    "Current" is the worktree containing ``cwd`` (default: the process cwd),
    so a hook can resolve exclusions relative to its event's worktree.
    Covers every project's focus on this machine, so an explicit ``-p`` for a
    project other than the cwd's still skips work in progress elsewhere. Work
    selection (``ready``, ``suggest``, ``queue next``, status ``next``,
    completion advancement and startup) treats these tasks as not eligible.
    """
    current_root = focus_root(cwd)
    return {
        row["task_id"]
        for row in list_focus(conn if conn is not None else get_db())
        if row["worktree_root"] != str(current_root) and Path(row["worktree_root"]).is_dir()
    }


def get_worktree_focus_info(conn: sqlite3.Connection) -> dict[str, dict]:
    """Get focus info for tasks focused in OTHER worktrees (not current one).

    Returns dict mapping task_id to info about the worktree where it's focused:
    {
        "pd-99": {
            "worktree_name": "wb2",
            "worktree_path": "/path/to/wb2",
            "time_ago": "4h",
            "stale": True
        }
    }

    Only includes tasks focused in worktrees OTHER than the current one.
    """
    config, _err = _get_project_config()
    configured = {}
    for wt in (config or {}).get("worktrees", []):
        path = wt.get("path", "")
        if path and Path(path).expanduser().is_dir():
            configured[str(focus_root(Path(path).expanduser()))] = wt.get("name")

    current_root = str(focus_root())
    result = {}

    for row in list_focus(conn, get_project_from_cwd()):
        root = row["worktree_root"]
        if root == current_root or not Path(root).is_dir():
            continue
        focus_id = row["task_id"]
        last_activity = _get_last_activity_time(conn, focus_id)
        time_str, is_stale = _format_worktree_time_ago(last_activity)
        result[focus_id] = {
            "worktree_name": configured.get(root) or Path(root).name,
            "worktree_path": root,
            "time_ago": time_str,
            "stale": is_stale,
        }

    return result


def _get_last_activity_time(conn, task_id: str) -> datetime | None:
    """Get the timestamp of the most recent activity for a task."""
    activity = get_activity(conn, task_id, limit=1)
    if activity:
        created_at = activity[0].get("created_at")
        if created_at:
            try:
                # Handle both formats: with and without timezone
                if "+" in created_at or created_at.endswith("Z"):
                    return datetime.fromisoformat(created_at.replace("Z", "+00:00"))
                return datetime.fromisoformat(created_at)
            except (ValueError, TypeError):
                pass
    return None


def _format_worktree_time_ago(last_activity: datetime | None) -> tuple[str, bool]:
    """Format time since last activity and determine if stale.

    Returns:
        Tuple of (formatted_string, is_stale)
        Uses centralized worktree staleness threshold (8h workday).
    """
    if last_activity is None:
        return "unknown", False

    from bloon.staleness import is_worktree_stale

    now = datetime.now()
    # Make both naive for comparison if needed
    if last_activity.tzinfo is not None:
        last_activity = last_activity.replace(tzinfo=None)

    delta = now - last_activity
    total_minutes = int(delta.total_seconds() / 60)
    total_hours = total_minutes / 60

    stale = is_worktree_stale(last_activity)

    if total_minutes < 60:
        return f"{total_minutes}m", stale
    elif total_hours < 24:
        hours = int(total_hours)
        return f"{hours}h", stale
    else:
        days = int(total_hours / 24)
        return f"{days}d", stale


@main.command()
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def worktrees(json_output):
    """Show worktree status with focused tasks.

    Reads worktree configuration from project-config.yaml and shows:
    - Worktree name
    - Currently focused task
    - Time since last activity
    - Staleness warning if inactive for a workday (8h)

    \b
    Example output:
        Worktrees:
          feature  pd-17   9h stale
          review   pd-12   active
          primary  -       no focus
    """
    config, config_error = _get_project_config()

    if config is None:
        # Differentiate error types
        if config_error == "missing":
            error_msg = "No project-config.yaml found in current directory"
        elif config_error.startswith("parse_error:"):
            error_msg = f"Invalid YAML in project-config.yaml: {config_error[12:]}"
        elif config_error.startswith("schema_error:"):
            error_msg = f"Invalid project-config.yaml: {config_error[13:]}"
        elif config_error.startswith("read_error:"):
            error_msg = f"Cannot read project-config.yaml: {config_error[11:]}"
        else:
            error_msg = f"Error loading project-config.yaml: {config_error}"

        if json_output:
            error_type = config_error.split(":")[0] if ":" in config_error else config_error
            click.echo(json.dumps({"error": error_msg, "error_type": error_type}), err=True)
        else:
            error_console.print(f"[red]{error_msg}[/red]")
        return

    wt_list = config.get("worktrees", [])
    if not wt_list:
        if json_output:
            click.echo(json.dumps({"error": "No worktrees configured"}), err=True)
        else:
            console.print("[dim]No worktrees configured in project-config.yaml[/dim]")
        return

    conn = get_db()
    results = []

    for wt in wt_list:
        name = wt.get("name", "unknown")
        path = wt.get("path", "")

        # Check if path exists (treat empty/whitespace-only as missing)
        if not path or not str(path).strip():
            path_exists = False
            expanded_path = None
        else:
            expanded_path = Path(path).expanduser()
            path_exists = expanded_path.exists() and expanded_path.is_dir()

        if path_exists:
            focus = _get_worktree_focus(path, conn)
        else:
            focus = None

        if focus:
            last_activity = _get_last_activity_time(conn, focus)
            time_str, is_stale = _format_worktree_time_ago(last_activity)
        else:
            last_activity = None
            time_str = None
            is_stale = False

        results.append(
            {
                "name": name,
                "path": path,
                "path_exists": path_exists,
                "focus": focus,
                "last_activity": last_activity.isoformat() if last_activity else None,
                "time_ago": time_str,
                "stale": is_stale,
            }
        )

    if json_output:
        click.echo(json.dumps({"worktrees": results}, indent=2))
        return

    # Console output
    console.print("[bold]Worktrees:[/bold]")

    # Find max name length for alignment
    max_name = max(len(r["name"]) for r in results)
    max_focus = max((len(r["focus"]) if r["focus"] else 1) for r in results)

    for r in results:
        name = r["name"].ljust(max_name)

        if not r["path_exists"]:
            # Path doesn't exist - show error
            focus = "-".ljust(max_focus)
            console.print(f"  {name}  {focus}  [red]missing path[/red]")
        elif r["focus"]:
            focus = r["focus"].ljust(max_focus)
            if r["stale"]:
                status_str = f"[yellow]{r['time_ago']} stale[/yellow]"
            else:
                status_str = "[green]active[/green]"
            console.print(f"  {name}  {focus}  {status_str}")
        else:
            focus = "-".ljust(max_focus)
            console.print(f"  {name}  {focus}  [dim]no focus[/dim]")
