"""Bloon CLI - Focus and time tracking commands."""

import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

import click
from rich.markup import escape

from bloon.cli.common import (
    TASK_ID,
    clear_focus_for_cwd,
    console,
    error_console,
    fail,
    focus_root,
    focused_task_id,
    format_duration,
    get_db,
    refresh_focus_cache,
    set_focus_for_cwd,
    update_session_state,
)
from bloon.cli.main import main
from bloon.db import (
    add_activity,
    clear_focus,
    get_activity,
    get_session,
    get_subtasks,
    get_task,
    get_total_session_time,
    list_focus,
    list_sessions,
)
from bloon.identity import machine_name


def _active_seconds(sessions: list[dict]) -> int:
    """Elapsed seconds of sessions that have started but not ended."""
    now = datetime.now()
    total = 0
    for s in sessions:
        if s["ended_at"]:
            continue
        try:
            started = datetime.fromisoformat(s["started_at"])
        except (TypeError, ValueError):
            continue
        if started.tzinfo is not None:
            started = started.astimezone().replace(tzinfo=None)
        total += max(0, int((now - started).total_seconds()))
    return total


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def time(task_id, json_output):
    """Show total time spent on a task.

    Total is the elapsed time of all ended sessions. A session still open is
    reported separately as time so far, and is counted once it ends.
    """
    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        if json_output:
            click.echo(json.dumps({"error": f"Task {task_id} not found"}), err=True)
        else:
            error_console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    total_seconds = get_total_session_time(conn, task_id)
    sessions = list_sessions(conn, task_id=task_id, include_ended=True)
    active_seconds = _active_seconds(sessions)

    if json_output:
        output = {
            "task_id": task_id,
            "total_seconds": total_seconds,
            "total_formatted": format_duration(total_seconds),
            "active_seconds": active_seconds,
            "session_count": len(sessions),
            "sessions": sessions,
        }
        click.echo(json.dumps(output, indent=2))
        return

    console.print(f"[bold]Time spent on {task_id}:[/bold] {escape(task['title'])}")
    console.print(f"  Total: [green]{format_duration(total_seconds)}[/green]")
    console.print(f"  Sessions: {len(sessions)}")

    if sessions:
        active = [s for s in sessions if not s["ended_at"]]
        if active:
            console.print(
                f"  [yellow]Active session in progress[/yellow] "
                f"({format_duration(active_seconds)} so far, not in Total)"
            )


@main.command()
@click.argument("task_id", type=TASK_ID, required=False)
@click.option("--clear", is_flag=True, help="Clear current focus (same as unfocus)")
@click.option("--none", "clear_none", is_flag=True, help="Clear current focus (alias for --clear)")
@click.option("--no-takeover", is_flag=True, help="Preserve another machine's claim (for hooks)")
@click.option("--prune", is_flag=True, help="Remove focus for deleted worktree roots")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def focus(task_id, clear, clear_none, no_takeover, prune, json_output):
    """Set current focus task.

    Stores focus for the current worktree in the local database.

    \b
    Use --clear or --none to clear focus (same as 'bloon unfocus').
    """
    if prune:
        if task_id or clear or clear_none:
            raise click.UsageError("--prune cannot be combined with a task or --clear")
        conn = get_db()
        removed = []
        for row in list_focus(conn):
            root = row["worktree_root"]
            if not Path(root).is_dir():
                clear_focus(conn, root)
                removed.append(root)
        conn.commit()
        for root in removed:
            refresh_focus_cache(conn, root)
        if json_output:
            click.echo(json.dumps({"pruned": removed}))
        else:
            console.print(f"Pruned {len(removed)} stale worktree focus row(s)")
        return

    # Handle --clear / --none: delegate to unfocus logic
    if clear or clear_none:
        if task_id:
            fail("Cannot specify both a task ID and --clear/--none")
        ctx = click.get_current_context()
        ctx.invoke(unfocus, json_output=json_output)
        return

    if not task_id:
        fail("Missing task ID. Use 'bloon focus <task-id>' or 'bloon focus --clear'")

    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        if json_output:
            click.echo(json.dumps({"error": f"Task {task_id} not found"}), err=True)
        else:
            error_console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    # Get previous focus for transition logging
    previous_focus = focused_task_id(conn)

    # Log state transition BEFORE updating session state (P0 fix: preserves
    # old started_at for accurate duration calculation)
    try:
        from bloon.focus_inference import log_focus_transition

        log_focus_transition(previous_focus, task_id, source="manual")
    except ImportError:
        pass

    # Log focus event (only use session_id if it exists in DB)
    session_id = os.environ.get("CLAUDE_SESSION_ID")
    if session_id and not get_session(conn, session_id):
        session_id = None  # Session not in DB, don't use it
    # Serialize the displacement notice with the actual claim change.
    conn.execute("BEGIN IMMEDIATE")
    previous_machine = get_task(conn, task_id).get("claimed_machine")
    task = set_focus_for_cwd(
        conn, task_id, commit=False, session_id=session_id, takeover=not no_takeover
    )
    displaced = (
        previous_machine
        if previous_machine
        and previous_machine != task.get("claimed_machine")
        and task.get("claimed_machine") == machine_name()
        else None
    )
    task_id = task["id"]
    add_activity(conn, task_id, "started", session_id=session_id, note="Focus set")
    conn.commit()
    refresh_focus_cache(conn, focus_root())
    if displaced:
        error_console.print(
            f"Took claim from {' '.join(displaced.split())}", markup=False, no_wrap=True
        )

    # Update session state file for status bar (AFTER transition logging)
    update_session_state(
        session_id=session_id,
        focus={
            "issue": task_id,
            "title": task["title"],
            "started_at": datetime.now().isoformat(),
        },
        alignment="unknown",  # Will be updated by pulse/drift detection
        last_focus_change=datetime.now().isoformat(),
    )

    if json_output:
        output = {
            "task_id": task_id,
            "title": task["title"],
            "worktree_root": str(focus_root()),
        }
        click.echo(json.dumps(output, indent=2))
    else:
        console.print(f"[green]Focus set to[/green] {task_id}: {escape(task['title'])}")

        # Show context-aware roadmap
        subtasks = get_subtasks(conn, task_id)
        parent_id = task.get("parent_id")

        from bloon.cli.tasks import display_tree_from

        console.print()

        if parent_id:
            # Focusing a subtask: show parent's subtree for local context
            console.print("[dim]Roadmap (parent context):[/dim]")
            display_tree_from(conn, parent_id, highlight=task_id)
        elif subtasks:
            # Focusing a task with children: show its subtree
            console.print("[dim]Roadmap:[/dim]")
            display_tree_from(conn, task_id, highlight=task_id)
        else:
            # Focusing a leaf task: show project overview (depth=1)
            console.print("[dim]Roadmap (project overview):[/dim]")
            display_tree_from(conn, project=task["project"], max_depth=1, highlight=task_id)


@main.command()
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def unfocus(json_output):
    """Clear current focus task.

    Clears the local database focus for this worktree.
    """
    conn = get_db()
    current = focused_task_id(conn)

    if current:
        # Log state transition BEFORE clearing focus (P0 fix: preserves
        # old started_at for accurate duration calculation)
        try:
            from bloon.focus_inference import log_focus_transition

            log_focus_transition(current, None, source="manual")
        except ImportError:
            pass

        clear_focus_for_cwd(conn)
        # Update session state to clear focus (AFTER transition logging)
        update_session_state(
            focus=None,
            alignment=None,
            last_focus_change=datetime.now().isoformat(),
        )
        if json_output:
            click.echo(json.dumps({"cleared": current}))
        else:
            console.print(f"[green]Cleared focus[/green] (was {current})")
    else:
        refresh_focus_cache(conn, focus_root())
        if json_output:
            click.echo(json.dumps({"cleared": None}))
        else:
            console.print("[dim]No focus was set[/dim]")


@main.command()
@click.argument("task_id", type=TASK_ID, required=False)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("--days", default=1, help="Days of activity to analyze (default: 1)")
def pulse(task_id, json_output, days):
    """Check alignment status for a task.

    Analyzes recent activity to determine if work is on track.

    Optionally augments the analysis with an external conversation-history
    search tool. Set the BLOON_HISTORY_SEARCH_CMD environment variable to the
    name of a tool on PATH that accepts
    ``<cmd> search <query> --project . --days N --json --limit N`` and returns
    ``{"data": [...]}``. When the variable is unset or the tool is not on PATH,
    the history-mention signal is skipped and the rest of the analysis runs
    normally.

    \b
    Examples:
        bloon pulse          # Check current focus
        bloon pulse bl-75    # Check specific task
        bloon pulse --json   # Machine-readable output
    """
    import subprocess

    conn = get_db()

    # Determine task to check
    if not task_id:
        task_id = focused_task_id(conn)
        if not task_id:
            if json_output:
                click.echo(json.dumps({"error": "No task specified and no focus set"}), err=True)
            else:
                error_console.print("[red]No task specified and no focus set[/red]")
                console.print("[dim]Use: bloon pulse <task-id> or bloon focus <task-id>[/dim]")
            sys.exit(1)

    task = get_task(conn, task_id)
    if not task:
        if json_output:
            click.echo(json.dumps({"error": f"Task {task_id} not found"}), err=True)
        else:
            error_console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    # Optional external history-search integration (feature-detected).
    # Configured via BLOON_HISTORY_SEARCH_CMD; absent or not on PATH -> skipped.
    history_search_cmd = os.environ.get("BLOON_HISTORY_SEARCH_CMD")
    history_search_available = bool(history_search_cmd) and (
        shutil.which(history_search_cmd) is not None
    )

    signals = []
    alignment = "unknown"

    # Signal 1: Is this task currently focused?
    current_focus = focused_task_id(conn)
    is_focused = current_focus == task_id
    if is_focused:
        signals.append(("focus", True, "Task is currently focused"))
    else:
        signals.append(("focus", False, f"Not focused (current: {current_focus or 'none'})"))

    # Signal 2: Recent checkpoints/activity
    activity = get_activity(conn, task_id, limit=10)
    if activity:
        last_entry = activity[0]
        last_time = datetime.fromisoformat(last_entry["created_at"].replace("Z", "+00:00"))
        age_minutes = (datetime.now(last_time.tzinfo) - last_time).total_seconds() / 60
        if age_minutes < 30:
            signals.append(("checkpoint", True, f"Last activity: {int(age_minutes)} min ago"))
        elif age_minutes < 120:
            signals.append(("checkpoint", True, f"Last activity: {int(age_minutes)} min ago"))
        else:
            hours = int(age_minutes / 60)
            signals.append(("checkpoint", False, f"Last activity: {hours} hours ago"))
    else:
        signals.append(("checkpoint", False, "No activity recorded"))

    # Signal 3: Task mentions in recent conversation history (optional tool)
    mention_count = 0
    if history_search_available:
        try:
            result = subprocess.run(
                [
                    history_search_cmd,
                    "search",
                    task_id,
                    "--project",
                    ".",
                    "--days",
                    str(days),
                    "--json",
                    "--limit",
                    "50",
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if result.returncode == 0:
                data = json.loads(result.stdout)
                mention_count = len(data.get("data", []))
                if mention_count > 0:
                    signals.append(
                        ("mentions", True, f"Task mentioned {mention_count}x in last {days} day(s)")
                    )
                else:
                    signals.append(("mentions", False, f"No mentions in last {days} day(s)"))
        except (subprocess.TimeoutExpired, json.JSONDecodeError, Exception) as e:
            signals.append(("mentions", None, f"Could not search: {e}"))
    else:
        signals.append(("mentions", None, "History search tool not configured"))

    # Calculate alignment
    positive = sum(1 for _, ok, _ in signals if ok is True)
    negative = sum(1 for _, ok, _ in signals if ok is False)

    if positive >= 2 and negative == 0:
        alignment = "on_track"
        alignment_icon = "🟢"
    elif negative >= 2:
        alignment = "drifting"
        alignment_icon = "🔴"
    else:
        alignment = "uncertain"
        alignment_icon = "🟡"

    # Get total time on task
    total_seconds = get_total_session_time(conn, task_id)
    if total_seconds:
        hours, remainder = divmod(total_seconds, 3600)
        minutes = remainder // 60
        time_str = f"{int(hours)}h {int(minutes)}m" if hours else f"{int(minutes)}m"
    else:
        time_str = "0m"

    # Output
    if json_output:
        output = {
            "task_id": task_id,
            "title": task["title"],
            "alignment": alignment,
            "focus_time": time_str,
            "signals": [{"name": n, "ok": o, "message": m} for n, o, m in signals],
            "history_search_available": history_search_available,
        }
        click.echo(json.dumps(output, indent=2))
    else:
        console.print(f"\n[bold]Task:[/bold] {task_id} - {escape(task['title'])}")
        console.print(f"[bold]Focus time:[/bold] {time_str}")
        console.print(f"[bold]Alignment:[/bold] {alignment_icon} {alignment}\n")

        console.print("[bold]Signals:[/bold]")
        for name, ok, message in signals:
            if ok is True:
                console.print(f"  [green]✓[/green] {escape(message)}")
            elif ok is False:
                console.print(f"  [red]✗[/red] {escape(message)}")
            else:
                console.print(f"  [yellow]?[/yellow] {escape(message)}")

        if not history_search_available:
            console.print(
                "\n[dim]Set BLOON_HISTORY_SEARCH_CMD to a conversation-history "
                "search tool for richer alignment analysis[/dim]"
            )


@main.command()
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("--update", is_flag=True, help="Update session state with drift status")
def drift(json_output, update):
    """Check for drift from the current focused task.

    Uses heuristics to detect if work has drifted away from the focused task:
    - Time since last checkpoint
    - Activity on other tasks
    - Git commits not referencing focused task

    \b
    Examples:
        bloon drift          # Check drift status
        bloon drift --update # Check and update session state
        bloon drift --json   # Machine-readable output
    """
    from bloon.drift import check_drift, format_drift_nudge, update_drift_state

    conn = get_db()

    # Get current focus
    focus_id = focused_task_id(conn)

    if update:
        result = update_drift_state(focus_id, conn)
    else:
        result = check_drift(focus_id, conn)

    if json_output:
        click.echo(json.dumps(result, indent=2))
        return

    alignment = result.get("alignment", "unknown")
    signals = result.get("signals", [])

    # Alignment icon
    icons = {
        "on_track": "🟢",
        "drifting": "🟡",
        "blocked": "🔴",
        "unknown": "⚪",
    }
    icon = icons.get(alignment, "⚪")

    console.print(f"\n[bold]Alignment:[/bold] {icon} {alignment}")

    if focus_id:
        console.print(f"[bold]Focus:[/bold] {focus_id}")
    else:
        console.print("[dim]No task currently focused[/dim]")

    if result.get("reason"):
        console.print(f"[bold]Reason:[/bold] {escape(result['reason'])}")

    if signals:
        console.print("\n[bold]Signals:[/bold]")
        for signal in signals:
            severity = signal.get("severity", "info")
            if severity == "warning":
                console.print(f"  [yellow]⚠[/yellow] {escape(signal['message'])}")
            else:
                console.print(f"  [dim]•[/dim] {escape(signal['message'])}")

    # Show nudge if drifting
    nudge = format_drift_nudge(result)
    if nudge:
        console.print(f"\n{nudge}")

    console.print()


@main.command("focus-history")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def focus_history(json_output):
    """Show focus transition history.

    Displays recent focus changes with duration on each task.
    Used for debugging focus inference and time tracking.

    \b
    Examples:
        bloon focus-history          # Show history
        bloon focus-history --json   # Machine-readable output
    """
    from bloon.cli.common import get_session_state, get_session_state_file
    from bloon.focus_inference import (
        format_focus_summary,
        get_time_on_task,
    )

    state_file = get_session_state_file()
    state = get_session_state()

    if state is None:
        if json_output:
            click.echo(json.dumps({"transitions": [], "focus": None}))
        else:
            console.print(f"[dim]No focus history yet ({state_file})[/dim]")
        return

    if json_output:
        click.echo(json.dumps(state, indent=2))
        return

    # Display formatted summary
    console.print("\n[bold]Focus History[/bold]")
    console.print(format_focus_summary())

    # Show time totals for recent tasks
    transitions = state.get("transitions", [])
    if transitions:
        task_ids = set()
        for t in transitions[-10:]:
            if t.get("from"):
                task_ids.add(t["from"])
            if t.get("to"):
                task_ids.add(t["to"])

        if task_ids:
            console.print("\n[bold]Time on Task:[/bold]")
            for tid in sorted(task_ids):
                seconds = get_time_on_task(tid)
                minutes = seconds // 60
                console.print(f"  {tid}: {minutes}min")

    console.print()
