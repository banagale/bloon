"""Bloon CLI entry point."""

import csv
import importlib.resources
import io
import json
import os
import shutil
import stat
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import click
from rich.console import Console
from rich.table import Table
from rich.tree import Tree

from bloon import __version__
from bloon.config import (
    get_db_path,
    get_default_owner,
    get_default_priority,
    get_project_for_linear_team,
    get_project_settings,
    get_projects,
    init_config,
)
from bloon.db import (
    add_attachment,
    add_attachment_from_bytes,
    add_comment,
    add_event,
    add_link,
    add_ref,
    add_work_log,
    ATTACHMENT_THRESHOLD,
    create_project,
    create_session,
    create_task,
    delete_attachment,
    delete_task,
    detect_mime_type,
    end_session,
    gc_attachments,
    get_active_session_for_task,
    get_all_attachments,
    get_interrupted_sessions,
    get_attachment,
    get_attachment_content,
    get_blocked_tasks,
    get_comments,
    get_connection,
    get_distinct_projects_from_tasks,
    get_events,
    get_files_dir,
    get_links,
    get_next_task_id,
    get_orphaned_attachments,
    get_project,
    get_ready_tasks,
    get_refs,
    get_session,
    get_subtasks,
    get_task,
    get_task_attachments,
    get_total_session_time,
    get_work_log,
    init_db,
    is_blocked_by_task,
    link_attachment,
    list_projects,
    list_sessions,
    list_tasks,
    lookup_attachment_by_prefix,
    move_task,
    prefix_exists,
    remove_link,
    remove_ref,
    search_by_ref,
    search_tasks,
    set_project_next_seq,
    unlink_attachment,
    update_project_path,
    update_session,
    update_task,
    update_task_id,
    VALID_LINK_TYPES,
    verify_attachments,
    WORK_LOG_EVENT_TYPES,
)
from bloon.ids import is_valid_id
import subprocess

console = Console()
error_console = Console(stderr=True)


class PriorityType(click.ParamType):
    """Custom Click type that accepts flexible priority formats.

    Accepts: 0-3, p0-p3, P0-P3, high/medium/low/lowest, urgent/normal
    Normalizes to integer 0-3 (0=highest priority).
    """

    name = "priority"

    PRIORITY_MAP = {
        # Direct integers
        "0": 0,
        "1": 1,
        "2": 2,
        "3": 3,
        # P-prefixed (common AI pattern)
        "p0": 0,
        "p1": 1,
        "p2": 2,
        "p3": 3,
        # Word forms
        "urgent": 0,
        "high": 1,
        "medium": 2,
        "normal": 2,
        "low": 3,
        "lowest": 3,
        "none": 3,
        "backlog": 3,
    }

    def convert(self, value, param, ctx):
        if value is None:
            return None
        if isinstance(value, int):
            if 0 <= value <= 3:
                return value
            self.fail(f"Priority must be 0-3, got {value}", param, ctx)

        normalized = str(value).lower().strip()
        if normalized in self.PRIORITY_MAP:
            return self.PRIORITY_MAP[normalized]

        # Try parsing as int directly
        try:
            int_val = int(normalized)
            if 0 <= int_val <= 3:
                return int_val
            self.fail(f"Priority must be 0-3, got {int_val}", param, ctx)
        except ValueError:
            pass

        valid = "0-3, p0-p3, high, medium, low, urgent"
        self.fail(f"Invalid priority '{value}'. Valid: {valid}", param, ctx)


PRIORITY = PriorityType()


class TaskIdType(click.ParamType):
    """Custom Click type that normalizes task IDs to lowercase.

    Task IDs are stored lowercase (e.g., bl-53) but users may type
    BL-53, Bl-53, etc. This accepts any case.
    """

    name = "task_id"

    def convert(self, value, param, ctx):
        if value is None:
            return None
        return str(value).lower().strip()


TASK_ID = TaskIdType()


def get_git_context() -> Optional[dict]:
    """Get current git commit and branch, or None if not in git repo."""
    try:
        commit = (
            subprocess.check_output(
                ["git", "rev-parse", "--short", "HEAD"], stderr=subprocess.DEVNULL
            )
            .decode()
            .strip()
        )
        branch = (
            subprocess.check_output(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"], stderr=subprocess.DEVNULL
            )
            .decode()
            .strip()
        )
        return {"commit": commit, "branch": branch}
    except Exception:
        return None


def get_db():
    """Get database connection, initializing if needed."""
    db_path = get_db_path()
    conn = get_connection(db_path)
    init_db(conn)
    return conn


def parse_date(date_str: str) -> Optional[str]:
    """Parse date string to ISO format.

    Supports:
    - ISO format: 2026-01-15
    - Relative: +7d, +2w
    - Keywords: today, tomorrow, monday, next monday
    """
    if not date_str:
        return None

    date_str = date_str.lower().strip()

    # Relative dates
    if date_str.startswith("+"):
        num = int(date_str[1:-1])
        unit = date_str[-1]
        if unit == "d":
            delta = timedelta(days=num)
        elif unit == "w":
            delta = timedelta(weeks=num)
        else:
            raise click.BadParameter(f"Unknown time unit: {unit}")
        return (datetime.now() + delta).strftime("%Y-%m-%d")

    # Keywords
    today = datetime.now()
    if date_str == "today":
        return today.strftime("%Y-%m-%d")
    elif date_str == "tomorrow":
        return (today + timedelta(days=1)).strftime("%Y-%m-%d")

    # Try ISO format
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
        return date_str
    except ValueError:
        pass

    raise click.BadParameter(f"Cannot parse date: {date_str}")


def parse_due_within(due_within: str) -> int:
    """Parse due-within string to days."""
    if due_within.endswith("d"):
        return int(due_within[:-1])
    elif due_within.endswith("w"):
        return int(due_within[:-1]) * 7
    else:
        return int(due_within)


def format_date(date_str: Optional[str]) -> str:
    """Format date for display."""
    if not date_str:
        return "-"
    try:
        dt = datetime.strptime(date_str[:10], "%Y-%m-%d")
        return dt.strftime("%b %d")
    except (ValueError, TypeError):
        return date_str[:10] if date_str else "-"


def parse_ref(ref_str: str) -> tuple[str, str]:
    """Parse ref string into (type, value)."""
    if ":" not in ref_str:
        raise click.BadParameter(f"Invalid ref format: {ref_str} (expected type:value)")
    ref_type, ref_value = ref_str.split(":", 1)
    return ref_type, ref_value


def get_all_descendants(conn, parent_id: str, all_tasks: list[dict]) -> list[dict]:
    """Get all descendant tasks of a parent (recursive).

    Uses the all_tasks list to find descendants efficiently.
    """
    # Build a lookup by parent_id
    children_by_parent = {}
    for task in all_tasks:
        pid = task.get("parent_id")
        if pid:
            if pid not in children_by_parent:
                children_by_parent[pid] = []
            children_by_parent[pid].append(task)

    # Recursively collect all descendants
    result = []
    to_process = [parent_id]

    while to_process:
        current_parent = to_process.pop()
        children = children_by_parent.get(current_parent, [])
        for child in children:
            result.append(child)
            to_process.append(child["id"])

    return result


def task_to_dict(
    task: dict,
    refs: Optional[list] = None,
    attachments: Optional[list] = None,
    comments: Optional[list] = None,
) -> dict:
    """Convert task to JSON-serializable dict."""
    result = {
        "id": task["id"],
        "title": task["title"],
        "project": task["project"],
        "status": task["status"],
        "priority": task["priority"],
        "due": task["due"],
        "defer": task["defer"],
        "owner": task["owner"],
        "tags": task["tags"].split(",") if task["tags"] else [],
        "blocked_by": task["blocked_by"].split(",") if task["blocked_by"] else [],
        "parent_id": task["parent_id"],
        "notes": task["notes"],
        "done_when": task.get("done_when"),
        "created_in_session": task.get("created_in_session"),
        "created_at": task["created_at"],
        "updated_at": task["updated_at"],
        "completed_at": task["completed_at"],
    }
    if refs is not None:
        result["refs"] = [
            {"type": r["ref_type"], "value": r["ref_value"], "label": r["label"], "description": r.get("description")} for r in refs
        ]
    if attachments is not None:
        result["attachments"] = [
            {
                "hash": a["hash"],
                "original_name": a.get("original_name"),
                "label": a.get("label"),
                "size": a["size"],
                "mime_type": a.get("mime_type"),
                "storage": a.get("storage", "unknown"),
                "status": a.get("status", "unknown"),
                "added_at": a.get("added_at"),
            }
            for a in attachments
        ]
    if comments is not None:
        result["comments"] = [
            {
                "id": c["id"],
                "body": c["body"],
                "created_at": c["created_at"],
            }
            for c in comments
        ]
    return result


def format_size(size_bytes: int) -> str:
    """Format file size in human-readable format."""
    if size_bytes < 1024:
        return f"{size_bytes}B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f}KB"
    elif size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f}MB"
    else:
        return f"{size_bytes / (1024 * 1024 * 1024):.1f}GB"


def format_tasks_markdown(tasks: list[dict], project: Optional[str] = None) -> str:
    """Format tasks as GitHub-flavored markdown with checkboxes.

    Groups tasks by status (Open, In Progress, Done, Archived).
    """
    if not tasks:
        if project:
            return f"# Tasks: {project}\n\nNo tasks found.\n"
        return "# Tasks\n\nNo tasks found.\n"

    lines = []

    # Header
    if project:
        lines.append(f"# Tasks: {project}")
    else:
        lines.append("# Tasks")
    lines.append("")

    # Group tasks by status
    status_order = ["open", "in_progress", "done", "archived"]
    status_labels = {
        "open": "Open",
        "in_progress": "In Progress",
        "done": "Done",
        "archived": "Archived",
    }

    tasks_by_status = {}
    for task in tasks:
        status = task.get("status", "open")
        if status not in tasks_by_status:
            tasks_by_status[status] = []
        tasks_by_status[status].append(task)

    for status in status_order:
        if status not in tasks_by_status:
            continue

        status_tasks = tasks_by_status[status]
        label = status_labels.get(status, status.title())
        lines.append(f"## {label} ({len(status_tasks)})")
        lines.append("")

        for task in status_tasks:
            # Checkbox based on status
            checkbox = "[x]" if status in ("done", "archived") else "[ ]"

            # Build metadata inline
            meta_parts = []
            if task.get("priority") is not None:
                meta_parts.append(f"P{task['priority']}")
            if task.get("due"):
                meta_parts.append(f"due: {task['due'][:10]}")
            if task.get("completed_at"):
                meta_parts.append(f"completed: {task['completed_at'][:10]}")

            meta_str = f" ({', '.join(meta_parts)})" if meta_parts else ""

            # Title (use as-is, titles shouldn't break markdown)
            title = task.get("title", "")

            lines.append(f"- {checkbox} **{task['id']}** {title}{meta_str}")

            # Add tags as sub-item
            tags = task.get("tags")
            if tags:
                lines.append(f"  - Tags: {tags}")

            # Add blocked_by as sub-item
            blocked_by = task.get("blocked_by")
            if blocked_by:
                lines.append(f"  - Blocked by: {blocked_by}")

            # Add refs as sub-item (if present in task dict)
            refs = task.get("refs", [])
            if refs:
                ref_strs = [f"[{r['type']}] {r['value']}" for r in refs]
                lines.append(f"  - Refs: {', '.join(ref_strs)}")

            # Add notes as sub-item (truncated)
            notes = task.get("notes")
            if notes:
                # Truncate multi-line notes to first 100 chars
                notes_preview = notes.replace("\n", " ")
                if len(notes_preview) > 100:
                    notes_preview = notes_preview[:100] + "..."
                lines.append(f"  - Notes: {notes_preview}")

        lines.append("")

    return "\n".join(lines)


def format_tasks_csv(tasks: list[dict]) -> str:
    """Format tasks as CSV with header row.

    Uses csv.DictWriter with QUOTE_MINIMAL for proper escaping.
    """
    fieldnames = [
        "id",
        "title",
        "project",
        "status",
        "priority",
        "due",
        "defer",
        "owner",
        "tags",
        "blocked_by",
        "parent_id",
        "notes",
        "created_at",
        "updated_at",
        "completed_at",
    ]

    output = io.StringIO()
    writer = csv.DictWriter(
        output,
        fieldnames=fieldnames,
        quoting=csv.QUOTE_MINIMAL,
        extrasaction="ignore",
    )
    writer.writeheader()

    for task in tasks:
        # Convert task dict to row, handling list fields
        row = {
            "id": task.get("id", ""),
            "title": task.get("title", ""),
            "project": task.get("project", ""),
            "status": task.get("status", ""),
            "priority": task.get("priority", ""),
            "due": task.get("due") or "",
            "defer": task.get("defer") or "",
            "owner": task.get("owner") or "",
            "tags": task.get("tags") or "",
            "blocked_by": task.get("blocked_by") or "",
            "parent_id": task.get("parent_id") or "",
            "notes": task.get("notes") or "",
            "created_at": task.get("created_at") or "",
            "updated_at": task.get("updated_at") or "",
            "completed_at": task.get("completed_at") or "",
        }
        writer.writerow(row)

    return output.getvalue()


class AliasedGroup(click.Group):
    """Click group that supports command aliases for AI-friendly usage."""

    ALIASES = {
        "projects": "project list",
        "tasks": "list",
        "ls": "list",
    }

    def get_command(self, ctx, cmd_name):
        # Check for direct command first
        cmd = click.Group.get_command(self, ctx, cmd_name)
        if cmd is not None:
            return cmd

        # Check aliases
        if cmd_name in self.ALIASES:
            alias_target = self.ALIASES[cmd_name]
            # Handle multi-word aliases like "project list"
            if " " in alias_target:
                # Return a command that invokes the subcommand
                parts = alias_target.split()
                subcmd = click.Group.get_command(self, ctx, parts[0])
                if subcmd and hasattr(subcmd, "get_command"):
                    return subcmd.get_command(ctx, parts[1])
            return click.Group.get_command(self, ctx, alias_target)

        return None


@click.group(cls=AliasedGroup)
@click.version_option(version=__version__)
def main():
    """Bloon - Cross-project task management CLI."""
    pass


def ensure_project_exists(conn, project_name: str, prefix: str = None) -> None:
    """Ensure a project exists, prompting for prefix if needed."""
    existing = get_project(conn, project_name)
    if existing:
        return  # Already exists

    # Generate default prefix (first 2 chars)
    default_prefix = project_name[:2].lower()

    # Check if default is available, find alternative if not
    if prefix_exists(conn, default_prefix):
        for i in range(1, 100):
            alt = f"{default_prefix[0]}{i}"
            if not prefix_exists(conn, alt):
                default_prefix = alt
                break

    # Use provided prefix or prompt
    if prefix:
        use_prefix = prefix.lower()
    else:
        use_prefix = click.prompt(
            f"New project '{project_name}'. Choose prefix", default=default_prefix
        )
        use_prefix = use_prefix.lower()

    # Validate prefix not in use
    if prefix_exists(conn, use_prefix):
        existing_proj = None
        for p in list_projects(conn):
            if p["prefix"] == use_prefix:
                existing_proj = p["name"]
                break
        console.print(
            f"[red]Error: Prefix '{use_prefix}' already used by project '{existing_proj}'[/red]"
        )
        sys.exit(1)

    # Create project
    create_project(conn, project_name, use_prefix)
    console.print(f"[dim]Registered project '{project_name}' with prefix '{use_prefix}-'[/dim]")


def detect_session_info() -> tuple[Optional[str], Optional[str]]:
    """Detect session ID and source from environment variables.

    Returns (session_id, session_source) tuple.
    Checks for: CLAUDE_SESSION_ID, CODEX_SESSION_ID, GEMINI_SESSION_ID, etc.
    """
    # Map of env var to source name
    session_env_vars = {
        "CLAUDE_SESSION_ID": "claude",
        "CODEX_SESSION_ID": "codex",
        "GEMINI_SESSION_ID": "gemini",
        "CURSOR_SESSION_ID": "cursor",
        "COPILOT_SESSION_ID": "copilot",
    }

    for env_var, source in session_env_vars.items():
        session_id = os.environ.get(env_var)
        if session_id:
            return session_id, source

    return None, None


@main.command()
@click.argument("title")
@click.option("-p", "--project", required=True, help="Project name")
@click.option("--prefix", help="Project prefix (only used if project is new)")
@click.option("--due", help="Due date (YYYY-MM-DD, +7d, tomorrow)")
@click.option("--defer", help="Defer until date")
@click.option("--priority", type=PRIORITY, help="Priority (0-3, p1, high, urgent)")
@click.option("--owner", help="Task owner")
@click.option("--tags", "--tag", help="Comma-separated tags")
@click.option("--ref", "refs", multiple=True, help="Reference (type:value)")
@click.option("--parent", type=TASK_ID, help="Parent task ID for subtasks")
@click.option("--note", help="Task notes")
@click.option("--done-when", help="Completion criteria (definition of done)")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def add(
    title,
    project,
    prefix,
    due,
    defer,
    priority,
    owner,
    tags,
    refs,
    parent,
    note,
    done_when,
    json_output,
):
    """Add a new task."""
    conn = get_db()

    # Ensure project is registered (prompts for prefix if new)
    ensure_project_exists(conn, project, prefix)

    # Defaults
    if priority is None:
        priority = get_default_priority()
    if owner is None:
        owner = get_default_owner()

    # Parse dates
    due = parse_date(due) if due else None
    defer = parse_date(defer) if defer else None

    # Validate parent exists
    if parent:
        parent_task = get_task(conn, parent)
        if not parent_task:
            console.print(f"[red]Error: Parent task {parent} not found[/red]")
            sys.exit(1)
        # Inherit project from parent if not specified differently
        if project == parent_task["project"]:
            pass  # Same project, fine

    # Auto-capture session info from environment
    session_id, session_source = detect_session_info()

    # Capture which session created this task (for Total Recall provenance)
    created_in_session = os.environ.get("CLAUDE_SESSION_ID")

    # Generate sequential ID for project
    task_id = get_next_task_id(conn, project)
    task = create_task(
        conn,
        id=task_id,
        title=title,
        project=project,
        priority=priority,
        due=due,
        defer=defer,
        owner=owner,
        tags=tags,
        parent_id=parent,
        notes=note,
        done_when=done_when,
        session_id=session_id,
        session_source=session_source,
        created_in_session=created_in_session,
    )

    # Add refs
    for ref_str in refs:
        ref_type, ref_value = parse_ref(ref_str)
        add_ref(conn, task_id, ref_type, ref_value)

    if json_output:
        task_refs = get_refs(conn, task_id)
        click.echo(json.dumps(task_to_dict(task, task_refs), indent=2))
    else:
        console.print(f"Created [green]{task_id}[/green]: {title} [dim][{project}][/dim]")


@main.command("bulk-add")
@click.option("-p", "--project", required=True, help="Project name")
@click.option("--prefix", help="Project prefix (only used if project is new)")
@click.option("--json", "json_output", is_flag=True, help="Output created task IDs as JSON")
def bulk_add(project, prefix, json_output):
    """Add multiple tasks from stdin (JSON array).

    Reads JSON from stdin with format:
    [{"title": "Task 1", "priority": 1}, {"title": "Task 2"}]

    Supported fields: title (required), priority, due, defer, owner, tags,
    parent, note, done_when
    """
    import yaml  # Support YAML as well

    conn = get_db()

    # Ensure project is registered (prompts for prefix if new)
    ensure_project_exists(conn, project, prefix)

    # Read from stdin
    stdin_data = sys.stdin.read().strip()
    if not stdin_data:
        console.print("[red]Error: No input provided on stdin[/red]")
        sys.exit(1)

    # Try to parse as JSON first, then YAML
    try:
        tasks_data = json.loads(stdin_data)
    except json.JSONDecodeError:
        try:
            tasks_data = yaml.safe_load(stdin_data)
        except Exception as e:
            console.print(f"[red]Error: Failed to parse input as JSON or YAML: {e}[/red]")
            sys.exit(1)

    if not isinstance(tasks_data, list):
        console.print("[red]Error: Input must be a JSON/YAML array of task objects[/red]")
        sys.exit(1)

    created_ids = []
    failed = []

    for i, task_data in enumerate(tasks_data):
        if not isinstance(task_data, dict):
            failed.append((i, "not a valid object"))
            continue

        title = task_data.get("title")
        if not title:
            failed.append((i, "missing title"))
            continue

        try:
            # Get fields with defaults
            priority = task_data.get("priority", get_default_priority())
            owner = task_data.get("owner", get_default_owner())
            due = parse_date(task_data.get("due")) if task_data.get("due") else None
            defer = parse_date(task_data.get("defer")) if task_data.get("defer") else None
            tags = task_data.get("tags")
            parent = task_data.get("parent")
            note = task_data.get("note")
            done_when = task_data.get("done_when")

            # Validate parent exists
            if parent:
                parent_task = get_task(conn, parent)
                if not parent_task:
                    failed.append((i, f"parent {parent} not found"))
                    continue

            # Auto-capture session info from environment
            session_id, session_source = detect_session_info()

            # Capture which session created this task (for Total Recall provenance)
            created_in_session = os.environ.get("CLAUDE_SESSION_ID")

            # Create task with sequential ID
            task_id = get_next_task_id(conn, project)
            create_task(
                conn,
                id=task_id,
                title=title,
                project=project,
                priority=priority,
                due=due,
                defer=defer,
                owner=owner,
                tags=tags,
                parent_id=parent,
                notes=note,
                done_when=done_when,
                session_id=session_id,
                session_source=session_source,
                created_in_session=created_in_session,
            )
            created_ids.append(task_id)

        except Exception as e:
            failed.append((i, str(e)))

    if json_output:
        output = {
            "created": created_ids,
            "failed": [{"index": i, "reason": r} for i, r in failed],
            "total_created": len(created_ids),
            "total_failed": len(failed),
        }
        click.echo(json.dumps(output, indent=2))
    else:
        if created_ids:
            console.print(f"[green]Created {len(created_ids)} tasks:[/green]")
            for task_id in created_ids:
                console.print(f"  {task_id}")

        if failed:
            console.print(f"[red]Failed {len(failed)} tasks:[/red]")
            for i, reason in failed:
                console.print(f"  index {i}: {reason}")

    if failed:
        sys.exit(1)


@main.command("list")
@click.option("-p", "--project", help="Filter by project")
@click.option("--status", help="Filter by status")
@click.option("--owner", help="Filter by owner")
@click.option("--priority", type=PRIORITY, help="Filter by priority (0-3, p1, high)")
@click.option("--parent", "parent_filter", type=TASK_ID, help="Filter by parent task ID (direct children only)")
@click.option("--recursive", is_flag=True, help="Include all descendants (requires --parent)")
@click.option("--all", "show_all", is_flag=True, help="Include done/archived")
@click.option("--include-parents", is_flag=True, help="Show parent tasks")
@click.option("--session", help="Filter by session ID")
@click.option("--source", help="Filter by session source (claude, codex, gemini, etc.)")
@click.option("--has-attachments", is_flag=True, help="Only show tasks with attachments")
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["table", "markdown", "md", "csv", "json"]),
    default=None,
    help="Output format (default: table)",
)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON (shorthand for --format json)")
@click.option("-q", "--quiet", "--ids-only", is_flag=True, help="Only show IDs")
@click.option("--count", is_flag=True, help="Only show count")
@click.option("--limit", type=int, default=0, help="Limit number of results (0=no limit)")
@click.option(
    "--sort",
    "sort_spec",
    help="Sort by field[:direction]. Fields: priority, created, updated, due, title, id, status. "
    "Aliases: newest, oldest, recent. Direction: asc (default), desc. "
    "Example: --sort created:desc or --sort newest",
)
def list_cmd(
    project,
    status,
    owner,
    priority,
    parent_filter,
    recursive,
    show_all,
    include_parents,
    session,
    source,
    has_attachments,
    output_format,
    json_output,
    quiet,
    count,
    limit,
    sort_spec,
):
    """List all tasks.

    Use --has-attachments to show only tasks with attached files.

    Output formats:
      table     Human-readable table (default)
      markdown  GitHub-flavored markdown with checkboxes
      md        Alias for markdown
      csv       Comma-separated values
      json      JSON array

    Sort options:
      --sort priority      By priority (P0 first)
      --sort created:desc  Newest first
      --sort newest        Alias for created:desc
      --sort due           By due date (soonest first)
      --sort status        By workflow state (open -> in_progress -> done)
    """
    conn = get_db()

    # Validate --format and --json are mutually exclusive
    if output_format and json_output:
        console.print("[red]Error: --format and --json are mutually exclusive[/red]")
        sys.exit(1)

    # Handle --json as shorthand for --format json
    if json_output:
        output_format = "json"

    # Normalize format aliases
    if output_format == "md":
        output_format = "markdown"

    # Validate --recursive requires --parent
    if recursive and not parent_filter:
        console.print("[red]Error: --recursive requires --parent[/red]")
        sys.exit(1)

    # Validate parent exists if specified
    if parent_filter:
        parent_task = get_task(conn, parent_filter)
        if not parent_task:
            console.print(f"[red]Error: Parent task {parent_filter} not found[/red]")
            sys.exit(1)

    # Parse --sort option
    sort_field = None
    sort_direction = "asc"
    if sort_spec:
        from bloon.db import SORT_ALIASES, SORT_FIELDS

        # Check for aliases first
        if sort_spec.lower() in SORT_ALIASES:
            sort_field, sort_direction = SORT_ALIASES[sort_spec.lower()]
        elif ":" in sort_spec:
            sort_field, sort_direction = sort_spec.split(":", 1)
            sort_field = sort_field.lower()
            sort_direction = sort_direction.lower()
        else:
            sort_field = sort_spec.lower()

        # Validate sort field
        if sort_field not in SORT_FIELDS:
            valid = ", ".join(sorted(SORT_FIELDS.keys()))
            console.print(f"[red]Error: Invalid sort field '{sort_field}'. Valid: {valid}[/red]")
            sys.exit(1)

        # Validate sort direction
        if sort_direction not in ("asc", "desc"):
            console.print(f"[red]Error: Invalid sort direction '{sort_direction}'. Use 'asc' or 'desc'[/red]")
            sys.exit(1)

    tasks = list_tasks(
        conn,
        project=project,
        status=status,
        owner=owner,
        priority=priority,
        parent_id=parent_filter if parent_filter and not recursive else None,
        include_done=show_all,
        include_archived=show_all,
        session_id=session,
        session_source=source,
        has_attachments=has_attachments,
        sort_field=sort_field,
        sort_direction=sort_direction,
    )

    # If recursive, get all descendants
    if parent_filter and recursive:
        tasks = get_all_descendants(conn, parent_filter, tasks)

    # Filter out parents with children unless requested
    if not include_parents:
        parent_ids = {t["parent_id"] for t in tasks if t["parent_id"]}
        tasks = [t for t in tasks if t["id"] not in parent_ids]

    # Apply limit if specified
    if limit > 0:
        tasks = tasks[:limit]

    if count:
        click.echo(len(tasks))
        return

    if quiet:
        for task in tasks:
            click.echo(task["id"])
        return

    # Handle different output formats
    if output_format == "json":
        output = [task_to_dict(t) for t in tasks]
        click.echo(json.dumps(output, indent=2))
        return

    if output_format == "markdown":
        click.echo(format_tasks_markdown(tasks, project))
        return

    if output_format == "csv":
        click.echo(format_tasks_csv(tasks), nl=False)
        return

    # Default: table format
    if not tasks:
        console.print("[dim]No tasks found[/dim]")
        return

    table = Table(show_header=True)
    table.add_column("Project", style="cyan")
    table.add_column("ID", style="green")
    table.add_column("Title")
    table.add_column("Due")
    table.add_column("Pri")
    table.add_column("Tags", style="dim")

    for task in tasks:
        table.add_row(
            task["project"],
            task["id"],
            task["title"],
            format_date(task["due"]),
            f"P{task['priority']}",
            task["tags"] or "-",
        )

    console.print(table)


@main.command()
@click.option("-p", "--project", help="Filter by project")
@click.option("--owner", help="Filter by owner")
@click.option("--tags", help="Filter by tags (comma-separated, matches any)")
@click.option("--due-within", help="Filter by due date (e.g., 7d, 2w)")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("-q", "--quiet", "--ids-only", is_flag=True, help="Only show IDs")
@click.option("--count", is_flag=True, help="Only show count")
@click.option("--limit", type=int, default=0, help="Limit number of results (0=no limit)")
def ready(project, owner, tags, due_within, json_output, quiet, count, limit):
    """Show tasks ready to work on (unblocked, not deferred)."""
    conn = get_db()

    tag_list = tags.split(",") if tags else None
    due_days = parse_due_within(due_within) if due_within else None

    tasks = get_ready_tasks(
        conn,
        project=project,
        owner=owner,
        tags=tag_list,
        due_within_days=due_days,
    )

    # Apply limit if specified
    if limit > 0:
        tasks = tasks[:limit]

    if count:
        click.echo(len(tasks))
        return

    if quiet:
        for task in tasks:
            click.echo(task["id"])
        return

    if json_output:
        output = [task_to_dict(t) for t in tasks]
        click.echo(json.dumps(output, indent=2))
        return

    if not tasks:
        console.print("[dim]No ready tasks[/dim]")
        return

    table = Table(show_header=True)
    table.add_column("Project", style="cyan")
    table.add_column("ID", style="green")
    table.add_column("Title")
    table.add_column("Due")
    table.add_column("Tags", style="dim")

    for task in tasks:
        table.add_row(
            task["project"],
            task["id"],
            task["title"],
            format_date(task["due"]),
            task["tags"] or "-",
        )

    console.print(table)


@main.command()
@click.option("-p", "--project", help="Filter by project")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("-q", "--quiet", "--ids-only", is_flag=True, help="Only show IDs")
@click.option("--limit", type=int, default=0, help="Limit number of results (0=no limit)")
def blocked(project, json_output, quiet, limit):
    """Show blocked tasks."""
    conn = get_db()

    tasks = get_blocked_tasks(conn, project=project)

    # Apply limit if specified
    if limit > 0:
        tasks = tasks[:limit]

    if quiet:
        for task in tasks:
            click.echo(task["id"])
        return

    if json_output:
        output = [task_to_dict(t) for t in tasks]
        click.echo(json.dumps(output, indent=2))
        return

    if not tasks:
        console.print("[dim]No blocked tasks[/dim]")
        return

    table = Table(show_header=True)
    table.add_column("Project", style="cyan")
    table.add_column("ID", style="green")
    table.add_column("Title")
    table.add_column("Blocked By", style="yellow")

    for task in tasks:
        # Resolve blocker names if they're task IDs
        blockers = task["blocked_by"].split(",") if task["blocked_by"] else []
        blocker_strs = []
        for b in blockers:
            b = b.strip()
            if is_valid_id(b):
                blocker_task = get_task(conn, b)
                if blocker_task:
                    blocker_strs.append(f"{b} ({blocker_task['title'][:20]})")
                else:
                    blocker_strs.append(b)
            else:
                blocker_strs.append(b)

        table.add_row(
            task["project"],
            task["id"],
            task["title"],
            ", ".join(blocker_strs),
        )

    console.print(table)


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("--full", is_flag=True, help="Show full comment bodies (not truncated)")
def show(task_id, json_output, full):
    """Show task details."""
    conn = get_db()
    db_path = get_db_path()

    task = get_task(conn, task_id)
    if not task:
        console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    refs = get_refs(conn, task_id)
    subtasks = get_subtasks(conn, task_id)
    links = get_links(conn, task_id)
    attachments = get_task_attachments(conn, task_id, db_path)
    comments = get_comments(conn, task_id)

    if json_output:
        output = task_to_dict(task, refs, attachments, comments)
        output["subtasks"] = [task_to_dict(s) for s in subtasks]
        output["links"] = links
        click.echo(json.dumps(output, indent=2))
        return

    console.print(f"[bold]ID:[/bold]       {task['id']}")
    console.print(f"[bold]Title:[/bold]    {task['title']}")
    console.print(f"[bold]Project:[/bold]  {task['project']}")
    console.print(f"[bold]Status:[/bold]   {task['status']}")
    console.print(f"[bold]Priority:[/bold] P{task['priority']}")

    if task["due"]:
        console.print(f"[bold]Due:[/bold]      {format_date(task['due'])}")
    if task["defer"]:
        console.print(f"[bold]Defer:[/bold]    {format_date(task['defer'])}")
    if task["owner"]:
        console.print(f"[bold]Owner:[/bold]    {task['owner']}")
    if task["tags"]:
        console.print(f"[bold]Tags:[/bold]     {task['tags']}")
    if task["blocked_by"]:
        console.print(f"[bold]Blocked:[/bold]  {task['blocked_by']}")
    if task["parent_id"]:
        parent = get_task(conn, task["parent_id"])
        parent_name = parent["title"] if parent else task["parent_id"]
        console.print(f"[bold]Parent:[/bold]   {task['parent_id']} ({parent_name})")
    if task.get("done_when"):
        console.print(f"[bold]Done when:[/bold] {task['done_when']}")

    # Session provenance
    if task.get("session_id"):
        source = task.get("session_source", "unknown")
        console.print(f"[bold]Session:[/bold]  {task['session_id']} [dim]({source})[/dim]")

    # Created in session (Total Recall provenance)
    if task.get("created_in_session"):
        console.print(f"[bold]Created in:[/bold] {task['created_in_session']}")

    # Display links grouped by type and direction
    if links:
        console.print("\n[bold]Links:[/bold]")

        # Group links by type and direction
        blocks = []
        blocked_by = []
        duplicates = []
        duplicated_by = []
        relates_to = []
        spawned_from = []
        spawned = []

        for link in links:
            lt = link["link_type"]
            source = link["source_task_id"]
            target = link["target_task_id"]

            if lt == "blocks":
                if source == task_id:
                    blocks.append(target)
                else:
                    blocked_by.append(source)
            elif lt == "duplicates":
                if source == task_id:
                    duplicates.append(target)
                else:
                    duplicated_by.append(source)
            elif lt == "relates_to":
                other = target if source == task_id else source
                relates_to.append(other)
            elif lt == "spawned_from":
                if source == task_id:
                    spawned_from.append(target)
                else:
                    spawned.append(source)

        if blocks:
            console.print(f"  blocks: {', '.join(blocks)}")
        if blocked_by:
            console.print(f"  blocked by: {', '.join(blocked_by)}")
        if duplicates:
            console.print(f"  duplicates: {', '.join(duplicates)}")
        if duplicated_by:
            console.print(f"  duplicated by: {', '.join(duplicated_by)}")
        if relates_to:
            console.print(f"  relates to: {', '.join(relates_to)}")
        if spawned_from:
            console.print(f"  spawned from: {', '.join(spawned_from)}")
        if spawned:
            console.print(f"  spawned: {', '.join(spawned)}")

    if attachments:
        console.print(f"\n[bold]Attachments ({len(attachments)}):[/bold]")
        for att in attachments:
            hash_prefix = att["hash"][:8]
            name = att.get("original_name") or "(unnamed)"
            label = f' "{att["label"]}"' if att.get("label") else ""
            size = format_size(att["size"])
            storage = att.get("storage", "unknown")
            status = att.get("status", "unknown")
            status_str = " [red](missing)[/red]" if status == "missing" else ""
            console.print(f"  [{hash_prefix}] {name}{label} ({size}, {storage}){status_str}")

    if refs:
        console.print("\n[bold]References:[/bold]")
        for ref in refs:
            label = f" ({ref['label']})" if ref["label"] else ""
            description = f" ({ref['description']})" if ref.get("description") else ""
            console.print(f"  [{ref['ref_type']}] {ref['ref_value']}{label}{description}")

    if subtasks:
        open_count = sum(1 for s in subtasks if s["status"] == "open")
        done_count = sum(1 for s in subtasks if s["status"] == "done")
        console.print(
            f"\n[bold]Subtasks ({len(subtasks)}):[/bold] {done_count} done, {open_count} open"
        )
        for s in subtasks:
            marker = "[x]" if s["status"] == "done" else "[ ]"
            console.print(f"  {marker} {s['id']}  {s['title']}")

    if task["notes"]:
        console.print(f"\n[bold]Notes:[/bold]\n{task['notes']}")

    # Display comments
    if comments:
        comment_count = len(comments)
        display_comments = comments if full else comments[:3]

        console.print(f"\n[bold]Comments ({comment_count}):[/bold]")
        for c in display_comments:
            created = c["created_at"][:16].replace("T", " ") if c["created_at"] else ""
            if full:
                # Show full comment body
                body = c["body"]
            else:
                # Truncate long comments in console view
                body = c["body"][:100] + "..." if len(c["body"]) > 100 else c["body"]
            console.print(f"  [dim][{created}][/dim] {body}")

        if not full and comment_count > 3:
            hidden = comment_count - 3
            console.print(f"  [dim]... and {hidden} more (use --full to see all)[/dim]")


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option("--title", help="New title")
@click.option("--status", help="New status (open, in_progress, done, archived)")
@click.option("--due", help="New due date")
@click.option("--defer", help="New defer date")
@click.option("--priority", type=PRIORITY, help="New priority (0-3, p1, high)")
@click.option("--owner", help="New owner")
@click.option("--tags", "--tag", help="Replace all tags")
@click.option("--add-tag", help="Add a tag")
@click.option("--rm-tag", help="Remove a tag")
@click.option("--note", help="Replace notes")
@click.option("--done-when", help="Completion criteria (definition of done)")
@click.option("--parent", type=TASK_ID, help="Set parent task (use empty string to remove)")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def edit(
    task_id,
    title,
    status,
    due,
    defer,
    priority,
    owner,
    tags,
    add_tag,
    rm_tag,
    note,
    done_when,
    parent,
    json_output,
):
    """Edit a task."""
    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    updates = {}

    if title:
        updates["title"] = title
    if status:
        updates["status"] = status
    if due:
        updates["due"] = parse_date(due)
    if defer:
        updates["defer"] = parse_date(defer)
    if priority is not None:
        updates["priority"] = priority
    if owner:
        updates["owner"] = owner
    if note:
        updates["notes"] = note
    if done_when:
        updates["done_when"] = done_when

    # Handle parent (reparenting)
    if parent is not None:
        if parent == "":
            # Remove parent (make top-level)
            updates["parent_id"] = None
        else:
            # Validate parent exists
            parent_task = get_task(conn, parent)
            if not parent_task:
                console.print(f"[red]Parent task {parent} not found[/red]")
                sys.exit(1)
            # Prevent self-parenting
            if parent == task_id:
                console.print("[red]Task cannot be its own parent[/red]")
                sys.exit(1)
            updates["parent_id"] = parent

    # Handle tags
    if tags:
        updates["tags"] = tags
    elif add_tag:
        current_tags = task["tags"].split(",") if task["tags"] else []
        if add_tag not in current_tags:
            current_tags.append(add_tag)
        updates["tags"] = ",".join(current_tags)
    elif rm_tag:
        current_tags = task["tags"].split(",") if task["tags"] else []
        current_tags = [t for t in current_tags if t != rm_tag]
        updates["tags"] = ",".join(current_tags) if current_tags else None

    if not updates:
        console.print("[yellow]No changes specified[/yellow]")
        return

    updated = update_task(conn, task_id, **updates)

    if json_output:
        click.echo(json.dumps(task_to_dict(updated), indent=2))
    else:
        console.print(f"Updated [green]{task_id}[/green]")


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.argument("target_project")
@click.option("--json", "json_output", is_flag=True, help="Output result as JSON")
def move(task_id, target_project, json_output):
    """Move a task to a different project.

    Usage: bloon move TASK_ID PROJECT

    The task ID will change to match the target project's prefix.
    All subtasks are moved recursively along with their parent.
    """
    conn = get_db()

    # Verify source task exists
    task = get_task(conn, task_id)
    if not task:
        console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    # Verify target project exists
    target = get_project(conn, target_project)
    if not target:
        console.print(f"[red]Project '{target_project}' not found[/red]")
        console.print("[dim]Use 'bloon project list' to see available projects[/dim]")
        sys.exit(1)

    # Get target project prefix
    target_prefix = target["prefix"]

    # Perform the move
    moved = move_task(conn, task_id, target_project, target_prefix)

    if json_output:
        output = {
            "moved": [{"old_id": old, "new_id": new} for old, new in moved],
            "project": target_project,
        }
        click.echo(json.dumps(output, indent=2))
    else:
        # First item is always the parent task
        old_id, new_id = moved[0]
        console.print(f"Moved [green]{old_id}[/green] to [green]{new_id}[/green]")

        # Report subtasks if any
        if len(moved) > 1:
            console.print("Moved subtasks:")
            for old, new in moved[1:]:
                console.print(f"  {old} -> {new}")


@main.command()
@click.argument("task_ids", nargs=-1, required=True, type=TASK_ID)
@click.option("--note", help="Completion note (creates a comment)")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("--dry-run", is_flag=True, help="Show what would happen without doing it")
@click.option("--no-git", is_flag=True, help="Disable git context capture")
@click.option("--wontfix", is_flag=True, help="Mark as closed (won't fix)")
@click.option("--duplicate-of", help="Mark as duplicate of another task")
def done(task_ids, note, json_output, dry_run, no_git, wontfix, duplicate_of):
    """Mark one or more tasks as done."""
    conn = get_db()

    # Capture git context once for all tasks
    git_context = None if no_git else get_git_context()

    succeeded = []
    failed = []

    for task_id in task_ids:
        task = get_task(conn, task_id)
        if not task:
            failed.append((task_id, "not found"))
            continue

        if dry_run:
            console.print(f"Would mark [green]{task_id}[/green] as done: {task['title']}")
            succeeded.append(task_id)
            continue

        updates = {"status": "done"}

        # Determine state_reason
        if wontfix:
            updates["state_reason"] = "not_planned"
        elif duplicate_of:
            updates["state_reason"] = "duplicate"
        else:
            updates["state_reason"] = "completed"

        # Handle duplicate link
        if duplicate_of:
            dup_task = get_task(conn, duplicate_of)
            if not dup_task:
                failed.append((task_id, f"duplicate target {duplicate_of} not found"))
                continue
            try:
                add_link(conn, task_id, "duplicates", duplicate_of)
            except Exception:
                pass  # Link may already exist

        # Add completion note as a comment
        if note:
            add_comment(conn, task_id, note)

        updated = update_task(conn, task_id, **updates)

        # Emit closed event with metadata
        event_metadata = {"reason": updates["state_reason"]}
        if git_context:
            event_metadata["commit"] = git_context["commit"]
            event_metadata["branch"] = git_context["branch"]
        if duplicate_of:
            event_metadata["duplicate_of"] = duplicate_of

        add_event(conn, task_id, "closed", event_metadata)

        # Log to work_log for pulse tracking
        session_id = os.environ.get("CLAUDE_SESSION_ID")
        add_work_log(conn, task_id, "completed", session_id, note or "Task completed")
        conn.commit()

        # Clear focus if this task was the current focus
        current_focus = get_current_task()
        if current_focus == task_id:
            clear_current_task()
            if not json_output:
                console.print(f"  Cleared focus (was current task)")

        if json_output:
            output = task_to_dict(updated)
            if git_context:
                output["git_context"] = git_context
            click.echo(json.dumps(output, indent=2))
        else:
            console.print(f"Completed [green]{task_id}[/green]: {task['title']}")
            if git_context:
                console.print(f"  Commit: {git_context['commit']} ({git_context['branch']})")
            if note:
                console.print(f'  Added comment: "{note}"')
            if duplicate_of:
                console.print(f"  Duplicate of: {duplicate_of}")

        succeeded.append(task_id)

    # Report failures
    for task_id, reason in failed:
        console.print(f"[red]Failed {task_id}: {reason}[/red]")

    # Exit with error if any failed
    if failed:
        sys.exit(1)


@main.command()
@click.argument("task_id", type=TASK_ID)
def reopen(task_id):
    """Reopen a completed task."""
    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    update_task(conn, task_id, status="open", completed_at=None)
    console.print(f"Reopened [green]{task_id}[/green]")


@main.command()
@click.argument("task_id", type=TASK_ID)
def archive(task_id):
    """Archive a task (hide from normal queries)."""
    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    update_task(conn, task_id, status="archived")
    console.print(f"Archived [green]{task_id}[/green]")


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option("--force", is_flag=True, help="Skip confirmation")
@click.option("--dry-run", is_flag=True, help="Show what would happen without doing it")
def delete(task_id, force, dry_run):
    """Delete a task permanently."""
    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    if dry_run:
        console.print(f"Would delete [red]{task_id}[/red]: {task['title']}")
        return

    if not force:
        if not click.confirm(f"Delete task {task_id}: {task['title']}?"):
            return

    delete_task(conn, task_id)
    console.print(f"Deleted [red]{task_id}[/red]")


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option("--by", required=True, help="Blocker (task ID or string)")
def block(task_id, by):
    """Block a task by another task or external dependency."""
    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    # Add to blocked_by
    current = task["blocked_by"].split(",") if task["blocked_by"] else []
    if by not in current:
        current.append(by)

    update_task(conn, task_id, blocked_by=",".join(current))
    console.print(f"[green]{task_id}[/green] blocked by [yellow]{by}[/yellow]")


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option("--from", "from_blocker", required=True, help="Blocker to remove")
def unblock(task_id, from_blocker):
    """Remove a blocker from a task."""
    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    current = task["blocked_by"].split(",") if task["blocked_by"] else []
    current = [b for b in current if b != from_blocker]

    update_task(conn, task_id, blocked_by=",".join(current) if current else None)
    console.print(f"[green]{task_id}[/green] unblocked from [yellow]{from_blocker}[/yellow]")


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option("--add", "add_ref_str", help="Add reference (type:value or type:value|description)")
@click.option("--rm", "rm_ref_str", help="Remove reference (type:value)")
def ref(task_id, add_ref_str, rm_ref_str):
    """Manage task references."""
    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    if add_ref_str:
        # Parse: split on FIRST pipe only (description can contain pipes)
        if "|" in add_ref_str:
            ref_part, description = add_ref_str.split("|", 1)
        else:
            ref_part, description = add_ref_str, None
        ref_type, ref_value = parse_ref(ref_part)
        add_ref(conn, task_id, ref_type, ref_value, description=description)
        desc_display = f" ({description})" if description else ""
        console.print(f"Added [{ref_type}] {ref_value}{desc_display} to [green]{task_id}[/green]")

    elif rm_ref_str:
        ref_type, ref_value = parse_ref(rm_ref_str)
        if remove_ref(conn, task_id, ref_type, ref_value):
            console.print(f"Removed [{ref_type}] {ref_value} from [green]{task_id}[/green]")
        else:
            console.print(f"[yellow]Reference not found[/yellow]")

    else:
        # List refs
        refs = get_refs(conn, task_id)
        if not refs:
            console.print(f"[dim]No references for {task_id}[/dim]")
            return

        console.print(f"[bold]References for {task_id}:[/bold]")
        for r in refs:
            label = f" ({r['label']})" if r["label"] else ""
            description = f" ({r['description']})" if r.get("description") else ""
            console.print(f"  [{r['ref_type']}] {r['ref_value']}{label}{description}")


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.argument("message", required=False)
@click.option("--list", "list_comments", is_flag=True, help="List comments for task")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def comment(task_id, message, list_comments, json_output):
    """Add or list comments on a task."""
    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    if list_comments or not message:
        # List comments (default when no message provided)
        comments = get_comments(conn, task_id)

        if json_output:
            output = [
                {
                    "id": c["id"],
                    "body": c["body"],
                    "created_at": c["created_at"],
                }
                for c in comments
            ]
            click.echo(json.dumps(output, indent=2))
            return

        if not comments:
            console.print(f"[dim]No comments for {task_id}[/dim]")
            return

        console.print(f"[bold]# Comments for {task_id}[/bold]")
        for c in comments:
            # Format date nicely
            created = c["created_at"][:16].replace("T", " ") if c["created_at"] else ""
            console.print(f"[dim][{created}][/dim] {c['body']}")
    else:
        # Add comment

        comment_id = add_comment(conn, task_id, message)

        if json_output:
            click.echo(json.dumps({"id": comment_id, "task_id": task_id, "body": message}))
        else:
            console.print(f"Added comment to [green]{task_id}[/green]")


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option("--limit", type=int, default=50, help="Number of items (default: 50)")
@click.option("--all", "show_all", is_flag=True, help="Show all items (no limit)")
@click.option("--since", help="Filter by date (YYYY-MM-DD)")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def log(task_id, limit, show_all, since, json_output):
    """Show activity history for a task (comments + events)."""
    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    # Get comments and events
    if show_all:
        limit = 10000  # Effectively unlimited

    comments = get_comments(conn, task_id)
    events = get_events(conn, task_id, limit=limit)

    # Combine and sort by created_at
    activity = []

    for c in comments:
        activity.append(
            {
                "type": "comment",
                "created_at": c["created_at"],
                "body": c["body"],
            }
        )

    for e in events:
        activity.append(
            {
                "type": "event",
                "event_type": e["event_type"],
                "created_at": e["created_at"],
                "metadata": e.get("metadata", {}),
            }
        )

    # Sort by created_at descending
    activity.sort(key=lambda x: x.get("created_at", ""), reverse=True)

    # Filter by since date if provided
    if since:
        activity = [a for a in activity if a.get("created_at", "")[:10] >= since]

    # Apply limit
    activity = activity[:limit]

    if json_output:
        click.echo(json.dumps(activity, indent=2))
        return

    if not activity:
        console.print(f"[dim]No activity for {task_id}[/dim]")
        return

    console.print(f"[bold]# {task_id}: Activity (last {len(activity)})[/bold]")
    console.print()

    for a in activity:
        created = a.get("created_at", "")[:16].replace("T", " ") if a.get("created_at") else ""

        if a["type"] == "comment":
            body = a["body"][:50] + "..." if len(a["body"]) > 50 else a["body"]
            console.print(f'{created}  [cyan]comment[/cyan]    "{body}"')
        else:
            event_type = a.get("event_type", "unknown")
            metadata = a.get("metadata", {})

            # Format based on event type
            if event_type == "link_added":
                detail = f"{metadata.get('link_type', '')} {metadata.get('target_id', '')}"
            elif event_type == "link_removed":
                detail = f"{metadata.get('link_type', '')} {metadata.get('target_id', '')}"
            elif event_type == "comment_added":
                detail = f"comment #{metadata.get('comment_id', '')}"
            elif event_type == "closed":
                reason = metadata.get("reason", "")
                commit = metadata.get("commit", "")
                branch = metadata.get("branch", "")
                if commit:
                    detail = f"{reason} ({commit} on {branch})"
                else:
                    detail = reason
            else:
                detail = json.dumps(metadata) if metadata else ""

            console.print(f"{created}  [yellow]{event_type}[/yellow]  {detail}")


@main.command()
@click.argument("source_id", type=TASK_ID)
@click.argument("link_type")
@click.argument("target_id", type=TASK_ID)
def link(source_id, link_type, target_id):
    """Create a link between two tasks.

    Link types: blocks, duplicates, relates-to, spawned-from
    """
    conn = get_db()

    # Validate source task exists
    source_task = get_task(conn, source_id)
    if not source_task:
        console.print(f"[red]Task {source_id} not found[/red]")
        sys.exit(1)

    # Validate target task exists
    target_task = get_task(conn, target_id)
    if not target_task:
        console.print(f"[red]Task {target_id} not found[/red]")
        sys.exit(1)

    # Normalize link type (relates-to -> relates_to)
    normalized_type = link_type.replace("-", "_")

    if normalized_type not in VALID_LINK_TYPES:
        valid = ", ".join(sorted(VALID_LINK_TYPES))
        console.print(f"[red]Invalid link type: {link_type}. Valid types: {valid}[/red]")
        sys.exit(1)

    try:
        add_link(conn, source_id, normalized_type, target_id)
        # Display with original format
        display_type = link_type.replace("_", " ").replace("-", " ")
        console.print(
            f"Linked: [green]{source_id}[/green] {display_type} [green]{target_id}[/green]"
        )
    except Exception as e:
        if "UNIQUE constraint failed" in str(e):
            console.print(f"[yellow]Link already exists[/yellow]")
        else:
            console.print(f"[red]Error: {e}[/red]")
            sys.exit(1)


@main.command()
@click.argument("source_id", type=TASK_ID)
@click.argument("link_type")
@click.argument("target_id", type=TASK_ID)
def unlink(source_id, link_type, target_id):
    """Remove a link between two tasks."""
    conn = get_db()

    # Normalize link type (relates-to -> relates_to)
    normalized_type = link_type.replace("-", "_")

    if normalized_type not in VALID_LINK_TYPES:
        valid = ", ".join(sorted(VALID_LINK_TYPES))
        console.print(f"[red]Invalid link type: {link_type}. Valid types: {valid}[/red]")
        sys.exit(1)

    removed = remove_link(conn, source_id, normalized_type, target_id)

    if removed:
        display_type = link_type.replace("_", " ").replace("-", " ")
        console.print(
            f"Unlinked: [green]{source_id}[/green] no longer {display_type} [green]{target_id}[/green]"
        )
    else:
        console.print(f"[yellow]Link not found[/yellow]")


@main.command()
@click.argument("query", required=False)
@click.option("-p", "--project", help="Filter by project")
@click.option(
    "--ref",
    "ref_pattern",
    help="Search by ref pattern (e.g., 'linear:PROJ-9008' or 'linear:PROJ')",
)
@click.option("--has-attachments", is_flag=True, help="Only show tasks with attachments")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("-q", "--quiet", "--ids-only", is_flag=True, help="Only show IDs")
@click.option("--limit", type=int, default=0, help="Limit number of results (0=no limit)")
def search(query, project, ref_pattern, has_attachments, json_output, quiet, limit):
    """Search tasks by title and notes, or by ref pattern.

    Use --ref to find tasks by their external references (e.g., 'linear:PROJ-9008').
    Partial matching is supported (e.g., 'linear:PROJ' matches 'linear:PROJ-9008').

    Use --has-attachments alone to list all tasks with attached files, or combine
    with QUERY/--ref to filter results to only tasks with attachments.
    """
    conn = get_db()

    # Validate that either query or --ref is provided, but not both
    if ref_pattern and query:
        console.print("[red]Error: Cannot use both QUERY and --ref at the same time[/red]")
        sys.exit(1)

    if not ref_pattern and not query and not has_attachments:
        console.print("[red]Error: Must provide QUERY, --ref, or --has-attachments[/red]")
        sys.exit(1)

    # Search by ref or by title/notes
    if ref_pattern:
        tasks = search_by_ref(conn, ref_pattern, project=project)
        search_desc = f"ref '{ref_pattern}'"
    elif query:
        tasks = search_tasks(conn, query, project=project, has_attachments=has_attachments)
        search_desc = f"'{query}'"
    else:
        # has_attachments only
        tasks = list_tasks(conn, project=project, has_attachments=True)
        search_desc = "tasks with attachments"

    # Filter by attachments for ref search (not handled in search_by_ref)
    if ref_pattern and has_attachments:
        task_ids_with_attachments = {
            row[0] for row in conn.execute("SELECT task_id FROM task_attachments")
        }
        tasks = [t for t in tasks if t["id"] in task_ids_with_attachments]

    # Apply limit if specified
    if limit > 0:
        tasks = tasks[:limit]

    if quiet:
        for task in tasks:
            click.echo(task["id"])
        return

    if json_output:
        output = [task_to_dict(t) for t in tasks]
        click.echo(json.dumps(output, indent=2))
        return

    if not tasks:
        console.print(f"[dim]No tasks matching {search_desc}[/dim]")
        return

    table = Table(show_header=True)
    table.add_column("Project", style="cyan")
    table.add_column("ID", style="green")
    table.add_column("Title")
    table.add_column("Status")

    for task in tasks:
        table.add_row(
            task["project"],
            task["id"],
            task["title"],
            task["status"],
        )

    console.print(table)


@main.command()
@click.option("-p", "--project", required=True, help="Project to audit")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON (for CI integration)")
def audit(project, json_output):
    """Audit tasks for quality issues.

    Checks for:
    - Tasks missing done_when criteria
    - Tasks with empty notes
    - Stale tasks (no update in 30+ days)

    Exit code 0 if clean, 1 if issues found.
    """
    conn = get_db()

    # Get all open tasks for project
    tasks = list_tasks(
        conn,
        project=project,
        include_done=False,
        include_archived=False,
    )

    issues = []
    now = datetime.now()
    stale_threshold = timedelta(days=30)

    for task in tasks:
        task_issues = []

        # Check for missing done_when
        if not task.get("done_when"):
            task_issues.append("missing_done_when")

        # Check for empty notes
        if not task.get("notes"):
            task_issues.append("empty_notes")

        # Check for stale tasks (no update in 30+ days)
        if task.get("updated_at"):
            try:
                updated = datetime.fromisoformat(task["updated_at"].replace("Z", "+00:00"))
                if now - updated > stale_threshold:
                    task_issues.append("stale")
            except (ValueError, TypeError):
                pass

        if task_issues:
            issues.append(
                {
                    "id": task["id"],
                    "title": task["title"],
                    "issues": task_issues,
                }
            )

    if json_output:
        output = {
            "project": project,
            "total_tasks": len(tasks),
            "tasks_with_issues": len(issues),
            "issues": issues,
            "clean": len(issues) == 0,
        }
        click.echo(json.dumps(output, indent=2))
    else:
        if not issues:
            console.print(f"[green]Audit passed for {project}[/green] ({len(tasks)} tasks checked)")
        else:
            console.print(
                f"[yellow]Audit found issues in {project}[/yellow] ({len(issues)}/{len(tasks)} tasks)"
            )
            console.print()

            # Group by issue type for summary
            missing_done_when = [i for i in issues if "missing_done_when" in i["issues"]]
            empty_notes = [i for i in issues if "empty_notes" in i["issues"]]
            stale = [i for i in issues if "stale" in i["issues"]]

            if missing_done_when:
                console.print(f"[bold]Missing done_when ({len(missing_done_when)}):[/bold]")
                for i in missing_done_when[:5]:
                    console.print(f"  {i['id']}: {i['title'][:50]}")
                if len(missing_done_when) > 5:
                    console.print(f"  ... and {len(missing_done_when) - 5} more")
                console.print()

            if empty_notes:
                console.print(f"[bold]Empty notes ({len(empty_notes)}):[/bold]")
                for i in empty_notes[:5]:
                    console.print(f"  {i['id']}: {i['title'][:50]}")
                if len(empty_notes) > 5:
                    console.print(f"  ... and {len(empty_notes) - 5} more")
                console.print()

            if stale:
                console.print(f"[bold]Stale tasks - no update in 30+ days ({len(stale)}):[/bold]")
                for i in stale[:5]:
                    console.print(f"  {i['id']}: {i['title'][:50]}")
                if len(stale) > 5:
                    console.print(f"  ... and {len(stale) - 5} more")

    # Exit 1 if issues found
    if issues:
        sys.exit(1)


@main.group()
def project():
    """Manage projects."""
    pass


@project.command("add")
@click.argument("name")
@click.option("--prefix", help="Project prefix for task IDs (default: first 2 chars)")
def project_add(name, prefix):
    """Register a new project with a prefix for task IDs.

    The prefix is used to generate memorable task IDs like pd-1, bl-2.
    Each project must have a unique prefix.
    """
    conn = get_db()
    cwd = str(Path.cwd())

    # Check if current directory is already registered as a project
    for p in list_projects(conn):
        if p.get("path") and str(Path(p["path"]).resolve()) == str(Path(cwd).resolve()):
            console.print(
                f"[yellow]This directory is already registered as project "
                f"'{p['name']}' with prefix '{p['prefix']}'.[/yellow]"
            )
            # Only suggest hooks install if not already installed
            hooks_dir = Path(cwd) / ".claude" / "hooks"
            if not hooks_dir.exists() or not any(hooks_dir.iterdir()):
                console.print(f"Run [cyan]bloon hooks install[/cyan] to set up hooks.")
            return

    # Check if project already exists
    existing = get_project(conn, name)
    if existing:
        console.print(
            f"[yellow]Project '{name}' already exists with prefix '{existing['prefix']}'[/yellow]"
        )
        return

    # Generate default prefix (first 2 chars)
    default_prefix = name[:2].lower()

    # If prefix not provided, prompt for it
    if not prefix:
        # Check if default is available
        if prefix_exists(conn, default_prefix):
            # Find an available alternative
            for i in range(1, 100):
                alt = f"{default_prefix[0]}{i}"
                if not prefix_exists(conn, alt):
                    default_prefix = alt
                    break

        prefix = click.prompt(f"Project prefix", default=default_prefix)

    prefix = prefix.lower()

    # Validate prefix not in use
    if prefix_exists(conn, prefix):
        existing_proj = None
        existing_path = None
        for p in list_projects(conn):
            if p["prefix"] == prefix:
                existing_proj = p["name"]
                existing_path = p.get("path")
                break

        # Check if the existing project might be the same as current directory
        if existing_path and str(Path(existing_path).resolve()) == str(Path(cwd).resolve()):
            console.print(
                f"[yellow]This directory is already registered as project "
                f"'{existing_proj}' with prefix '{prefix}'.[/yellow]"
            )
            # Only suggest hooks install if not already installed
            hooks_dir = Path(cwd) / ".claude" / "hooks"
            if not hooks_dir.exists() or not any(hooks_dir.iterdir()):
                console.print(f"Run [cyan]bloon hooks install[/cyan] to set up hooks.")
            return

        # Show helpful error with path context
        console.print(
            f"[red]Error: Prefix '{prefix}' already used by project '{existing_proj}'[/red]"
        )
        if existing_path:
            console.print(f"  Path: {existing_path}")
        else:
            console.print(f"  [dim](no path set - use 'bloon project set-path {existing_proj} <path>')[/dim]")
        sys.exit(1)

    # Create project
    create_project(conn, name, prefix)
    console.print(f"Created project [green]{name}[/green] with prefix [cyan]{prefix}-[/cyan]")


@project.command("list")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def project_list(json_output):
    """List all registered projects."""
    conn = get_db()

    projects = list_projects(conn)

    if json_output:
        # Enhance with project settings including linear config
        enhanced_projects = []
        for proj in projects:
            proj_data = dict(proj)
            settings = get_project_settings(proj["name"])
            # Include external config (e.g., linear team mapping) if present
            if settings.get("task", {}).get("external"):
                proj_data["external"] = settings["task"]["external"]
            enhanced_projects.append(proj_data)
        click.echo(json.dumps(enhanced_projects, indent=2))
        return

    if not projects:
        console.print("[dim]No projects registered[/dim]")
        console.print("Use 'bloon project add <name>' to register a project")
        return

    # Check if any projects have paths set
    any_paths = any(proj.get("path") for proj in projects)

    # Get task counts per project
    table = Table(show_header=True)
    table.add_column("Project", style="cyan")
    table.add_column("Prefix", style="green")
    table.add_column("Next ID")
    table.add_column("Tasks", justify="right")
    if any_paths:
        table.add_column("Path", style="dim")

    for proj in projects:
        # Count tasks for this project
        tasks = list_tasks(conn, project=proj["name"], include_done=True, include_archived=True)
        task_count = len(tasks)

        row = [
            proj["name"],
            f"{proj['prefix']}-",
            f"{proj['prefix']}-{proj['next_seq']}",
            str(task_count),
        ]
        if any_paths:
            path = proj.get("path") or ""
            # Shorten home directory for display
            if path.startswith(str(Path.home())):
                path = "~" + path[len(str(Path.home())):]
            row.append(path)

        table.add_row(*row)

    console.print(table)


@project.command("set-path")
@click.argument("name")
@click.argument("path", type=click.Path(exists=True, file_okay=False, resolve_path=True))
def project_set_path(name, path):
    """Set the filesystem path for a project.

    PATH must be an existing directory. The command will also check for
    project-config.yaml in the directory.
    """
    conn = get_db()

    project = get_project(conn, name)
    if not project:
        console.print(f"[red]Project '{name}' not found[/red]")
        sys.exit(1)

    # Check for project-config.yaml
    config_path = Path(path) / "project-config.yaml"
    has_config = config_path.exists()

    update_project_path(conn, name, path, has_config)

    console.print(f"Set path for [cyan]{name}[/cyan]: {path}")
    if has_config:
        console.print("[dim]Found project-config.yaml[/dim]")


@project.command("detect-path")
@click.argument("name")
@click.option("--set", "do_set", is_flag=True, help="Automatically set the path if found")
def project_detect_path(name, do_set):
    """Detect the filesystem path for a project.

    Searches common locations for a directory matching the project name:
    - ~/code/projects/
    - ~/code/consulting/
    - ~/code/
    - ~/projects/
    """
    conn = get_db()

    project = get_project(conn, name)
    if not project:
        console.print(f"[red]Project '{name}' not found[/red]")
        sys.exit(1)

    # Search locations
    search_paths = [
        Path.home() / "code" / "projects",
        Path.home() / "code" / "consulting",
        Path.home() / "code",
        Path.home() / "projects",
    ]

    found_path = None
    for base in search_paths:
        candidate = base / name
        if candidate.is_dir():
            found_path = candidate
            break

    if not found_path:
        console.print(f"[yellow]Could not find directory for '{name}'[/yellow]")
        console.print("[dim]Searched: " + ", ".join(str(p) for p in search_paths) + "[/dim]")
        console.print(f"Use 'bloon project set-path {name} /path/to/project' to set manually")
        sys.exit(1)

    # Check for project-config.yaml
    config_path = found_path / "project-config.yaml"
    has_config = config_path.exists()

    console.print(f"Found: [green]{found_path}[/green]")
    if has_config:
        console.print("[dim]Has project-config.yaml[/dim]")

    if do_set:
        update_project_path(conn, name, str(found_path), has_config)
        console.print(f"[green]Path set for {name}[/green]")
    else:
        console.print(f"[dim]Run with --set to save, or:[/dim]")
        console.print(f"  bloon project set-path {name} {found_path}")


@project.command("migrate")
@click.option("--dry-run", is_flag=True, help="Show what would happen without making changes")
def project_migrate(dry_run):
    """Migrate existing tasks to use new sequential IDs.

    This command:
    1. Finds all projects with tasks that aren't registered
    2. Prompts for a prefix for each unregistered project
    3. Reassigns task IDs from bl-xxxx to {prefix}-N format
    4. Updates all parent_id and blocked_by references
    """
    conn = get_db()

    # Find all projects with tasks
    task_projects = get_distinct_projects_from_tasks(conn)
    registered_projects = {p["name"] for p in list_projects(conn)}

    # Find unregistered projects
    unregistered = [p for p in task_projects if p not in registered_projects]

    if not unregistered and not registered_projects:
        console.print("[dim]No tasks to migrate[/dim]")
        return

    # Step 1: Register any unregistered projects
    if unregistered:
        console.print(f"[bold]Found {len(unregistered)} unregistered project(s):[/bold]")
        for proj_name in unregistered:
            tasks = list_tasks(conn, project=proj_name, include_done=True, include_archived=True)
            console.print(f"  {proj_name}: {len(tasks)} tasks")

        console.print()

        if not dry_run:
            for proj_name in unregistered:
                default_prefix = proj_name[:2].lower()
                # Find available prefix
                if prefix_exists(conn, default_prefix):
                    for i in range(1, 100):
                        alt = f"{default_prefix[0]}{i}"
                        if not prefix_exists(conn, alt):
                            default_prefix = alt
                            break

                prefix = click.prompt(f"Prefix for '{proj_name}'", default=default_prefix)
                prefix = prefix.lower()

                if prefix_exists(conn, prefix):
                    console.print(
                        f"[red]Prefix '{prefix}' already in use, skipping {proj_name}[/red]"
                    )
                    continue

                create_project(conn, proj_name, prefix)
                console.print(
                    f"  Registered [green]{proj_name}[/green] with prefix [cyan]{prefix}-[/cyan]"
                )
        else:
            console.print("[dim]Dry run: would prompt for prefixes[/dim]")

    # Step 2: Migrate task IDs for all registered projects
    console.print()
    console.print("[bold]Migrating task IDs...[/bold]")

    # Refresh project list after registration
    all_projects = list_projects(conn)

    total_migrated = 0
    for proj in all_projects:
        proj_name = proj["name"]
        prefix = proj["prefix"]

        # Get all tasks for this project, sorted by created_at for stable ordering
        tasks = list_tasks(conn, project=proj_name, include_done=True, include_archived=True)

        # Sort by created_at to maintain chronological order
        tasks.sort(key=lambda t: t["created_at"] or "")

        # Find tasks that need migration (don't already have the new format)
        tasks_to_migrate = []
        for task in tasks:
            task_id = task["id"]
            # Check if already in new format: {prefix}-{number}
            if task_id.startswith(f"{prefix}-"):
                try:
                    int(task_id[len(prefix) + 1 :])
                    continue  # Already migrated
                except ValueError:
                    pass
            tasks_to_migrate.append(task)

        if not tasks_to_migrate:
            continue

        console.print(f"  {proj_name}: {len(tasks_to_migrate)} tasks to migrate")

        if dry_run:
            for i, task in enumerate(tasks_to_migrate[:5], 1):
                new_id = f"{prefix}-{i}"
                console.print(f"    {task['id']} -> {new_id}")
            if len(tasks_to_migrate) > 5:
                console.print(f"    ... and {len(tasks_to_migrate) - 5} more")
            continue

        # Perform migration
        # First pass: rename to temporary IDs to avoid conflicts
        temp_ids = {}
        for task in tasks_to_migrate:
            temp_id = f"__temp__{task['id']}"
            update_task_id(conn, task["id"], temp_id)
            temp_ids[temp_id] = task

        # Second pass: assign sequential IDs
        seq = 1
        for temp_id, task in temp_ids.items():
            new_id = f"{prefix}-{seq}"
            update_task_id(conn, temp_id, new_id)
            seq += 1
            total_migrated += 1

        # Update project's next_seq
        set_project_next_seq(conn, proj_name, seq)

    if dry_run:
        console.print()
        console.print("[yellow]Dry run complete. Run without --dry-run to apply changes.[/yellow]")
    else:
        console.print()
        console.print(f"[green]Migration complete. {total_migrated} tasks updated.[/green]")


@main.command()
@click.option("-p", "--project", help="Filter by project")
@click.option("--all", "show_all", is_flag=True, help="Include done/archived tasks")
def tree(project, show_all):
    """Display tasks in a tree hierarchy."""
    conn = get_db()

    # Get all tasks (we need to build the tree ourselves)
    tasks = list_tasks(
        conn,
        project=project,
        include_done=show_all,
        include_archived=show_all,
    )

    if not tasks:
        console.print("[dim]No tasks found[/dim]")
        return

    # Build task lookup and find roots
    task_map = {t["id"]: t for t in tasks}
    children_map = {}  # parent_id -> list of children
    roots = []

    for task in tasks:
        parent_id = task.get("parent_id")
        if parent_id and parent_id in task_map:
            if parent_id not in children_map:
                children_map[parent_id] = []
            children_map[parent_id].append(task)
        else:
            roots.append(task)

    # Sort roots and children by priority, then by id
    def sort_key(t):
        return (t["priority"], t["id"])

    roots.sort(key=sort_key)
    for children in children_map.values():
        children.sort(key=sort_key)

    # Build tree for each project
    projects = {}
    for task in roots:
        proj = task["project"]
        if proj not in projects:
            projects[proj] = []
        projects[proj].append(task)

    def add_task_to_tree(tree_node, task, depth=0):
        """Recursively add task and its children to tree."""
        status_icon = "[green]✓[/green]" if task["status"] == "done" else "[dim]○[/dim]"
        priority_color = {0: "red", 1: "yellow", 2: "white", 3: "dim"}.get(
            task["priority"], "white"
        )

        label = f"{status_icon} [{priority_color}]{task['id']}[/{priority_color}] {task['title']}"
        if task["tags"]:
            label += f" [dim][{task['tags']}][/dim]"

        child_node = tree_node.add(label)

        # Add children
        if task["id"] in children_map:
            for child in children_map[task["id"]]:
                add_task_to_tree(child_node, child, depth + 1)

    # Create tree for each project
    for proj_name in sorted(projects.keys()):
        proj_tree = Tree(f"[bold blue]{proj_name}[/bold blue]")
        for task in projects[proj_name]:
            add_task_to_tree(proj_tree, task)
        console.print(proj_tree)
        console.print()


@main.command()
@click.option("-p", "--project", help="Filter by project (default: all projects)")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def stats(project, json_output):
    """Show project health metrics and statistics."""
    conn = get_db()

    # Get all tasks for analysis
    all_tasks = list_tasks(
        conn,
        project=project,
        include_done=True,
        include_archived=True,
    )

    if not all_tasks:
        console.print("[dim]No tasks found[/dim]")
        return

    # Calculate metrics
    total = len(all_tasks)
    by_status = {"open": 0, "in_progress": 0, "done": 0, "archived": 0}
    by_priority = {0: 0, 1: 0, 2: 0, 3: 0}
    blocked = 0
    overdue = 0
    with_session = 0

    today = datetime.now().strftime("%Y-%m-%d")

    for task in all_tasks:
        status = task.get("status", "open")
        by_status[status] = by_status.get(status, 0) + 1

        priority = task.get("priority", 2)
        by_priority[priority] = by_priority.get(priority, 0) + 1

        if task.get("blocked_by"):
            blocked += 1

        if task.get("due") and task["due"] < today and status not in ("done", "archived"):
            overdue += 1

        if task.get("session_id"):
            with_session += 1

    # Calculate completion rate (done / (total - archived))
    active_total = total - by_status.get("archived", 0)
    completion_rate = (by_status.get("done", 0) / active_total * 100) if active_total > 0 else 0

    if json_output:
        output = {
            "total": total,
            "by_status": by_status,
            "by_priority": {f"P{k}": v for k, v in by_priority.items()},
            "blocked": blocked,
            "overdue": overdue,
            "with_session": with_session,
            "completion_rate": round(completion_rate, 1),
        }
        if project:
            output["project"] = project
        click.echo(json.dumps(output, indent=2))
        return

    # Pretty print
    title = f"Stats for [bold]{project}[/bold]" if project else "[bold]All Projects Stats[/bold]"
    console.print(title)
    console.print()

    # Status breakdown
    console.print("[bold]By Status:[/bold]")
    console.print(f"  Open:        {by_status.get('open', 0):4d}")
    console.print(f"  In Progress: {by_status.get('in_progress', 0):4d}")
    console.print(f"  Done:        {by_status.get('done', 0):4d}")
    console.print(f"  Archived:    {by_status.get('archived', 0):4d}")
    console.print(f"  [dim]Total:       {total:4d}[/dim]")
    console.print()

    # Priority breakdown
    console.print("[bold]By Priority:[/bold]")
    console.print(f"  [red]P0 (Critical):[/red] {by_priority.get(0, 0):4d}")
    console.print(f"  [yellow]P1 (High):[/yellow]     {by_priority.get(1, 0):4d}")
    console.print(f"  P2 (Normal):   {by_priority.get(2, 0):4d}")
    console.print(f"  [dim]P3 (Low):[/dim]      {by_priority.get(3, 0):4d}")
    console.print()

    # Health indicators
    console.print("[bold]Health:[/bold]")
    console.print(f"  Completion:  {completion_rate:.1f}%")

    if overdue > 0:
        console.print(f"  [red]Overdue:     {overdue:4d}[/red]")
    else:
        console.print(f"  Overdue:     {overdue:4d}")

    if blocked > 0:
        console.print(f"  [yellow]Blocked:     {blocked:4d}[/yellow]")
    else:
        console.print(f"  Blocked:     {blocked:4d}")

    console.print(f"  [dim]With Session:{with_session:4d}[/dim]")


@main.command()
def init():
    """Initialize bloon configuration."""
    config_path = init_config()
    console.print(f"Config initialized at [green]{config_path}[/green]")

    # Also ensure DB is created
    conn = get_db()
    console.print(f"Database ready at [green]{get_db_path()}[/green]")


# =============================================================================
# Attachment Commands
# =============================================================================


@main.group()
def attachment():
    """Manage task attachments."""
    pass


@attachment.command("add")
@click.argument("task_id", type=TASK_ID)
@click.argument("file", required=False, type=click.Path(exists=True))
@click.option("--label", help="Label for the attachment")
@click.option("--move", is_flag=True, help="Delete source file after attaching")
@click.option("--stdin", "from_stdin", is_flag=True, help="Read content from stdin")
@click.option("--name", help="Filename (required with --stdin)")
@click.option("--type", "mime_type", help="Override MIME type detection")
def attachment_add(task_id, file, label, move, from_stdin, name, mime_type):
    """Attach a file to a task.

    The file is stored in the database (for small files < 512KB) or in a
    managed files directory (for larger files). Duplicate files are
    automatically deduplicated.
    """
    conn = get_db()
    db_path = get_db_path()

    # Validate task exists
    task = get_task(conn, task_id)
    if not task:
        console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    # Validate input
    if from_stdin and file:
        console.print("[red]Error: Cannot use both FILE and --stdin[/red]")
        sys.exit(1)

    if not from_stdin and not file:
        console.print("[red]Error: Must provide FILE or --stdin[/red]")
        sys.exit(1)

    if from_stdin and not name:
        console.print("[red]Error: --name is required with --stdin[/red]")
        sys.exit(1)

    try:
        if from_stdin:
            # Read from stdin
            data = sys.stdin.buffer.read()
            file_hash, file_size, is_new = add_attachment_from_bytes(conn, data, db_path)
            original_name = name
            if not mime_type:
                # Try to detect from name
                from pathlib import Path

                mime_type = detect_mime_type(Path(name))
        else:
            # Read from file
            from pathlib import Path

            file_path = Path(file)
            file_hash, file_size, is_new = add_attachment(conn, file_path, db_path)
            original_name = name or file_path.name
            if not mime_type:
                mime_type = detect_mime_type(file_path)

        # Link to task
        link_attachment(conn, task_id, file_hash, label, original_name, mime_type)

        # Delete source if --move was used
        if move and file:
            from pathlib import Path

            Path(file).unlink()

        # Output feedback
        if is_new:
            # Determine storage location
            if file_size < ATTACHMENT_THRESHOLD:
                storage_msg = f"stored in database, {format_size(file_size)}"
            else:
                files_dir = get_files_dir(db_path)
                storage_msg = f"stored in {files_dir}/, {format_size(file_size)}"
        else:
            storage_msg = "deduplicated, already stored"

        console.print(
            f"Attached [green]{original_name}[/green] to [green]{task_id}[/green] ({storage_msg})"
        )

    except Exception as e:
        console.print(f"[red]Error attaching file: {e}[/red]")
        sys.exit(1)


@attachment.command("list")
@click.argument("task_id", required=False, type=TASK_ID)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("--all", "show_all", is_flag=True, help="List all attachments across tasks")
@click.option("--short", is_flag=True, help="Show hash prefix, name, and size only")
def attachment_list(task_id, json_output, show_all, short):
    """List attachments for a task or all tasks.

    Use --all to list all attachments across all tasks.
    """
    conn = get_db()
    db_path = get_db_path()

    if show_all:
        atts = get_all_attachments(conn, db_path)
    else:
        if not task_id:
            console.print("[red]Error: Must provide TASK_ID or --all[/red]")
            sys.exit(1)

        # Validate task exists
        task = get_task(conn, task_id)
        if not task:
            console.print(f"[red]Task {task_id} not found[/red]")
            sys.exit(1)

        atts = get_task_attachments(conn, task_id, db_path)

    if json_output:
        output = [
            {
                "hash": a["hash"],
                "original_name": a.get("original_name"),
                "label": a.get("label"),
                "size": a["size"],
                "mime_type": a.get("mime_type"),
                "storage": a.get("storage", "unknown"),
                "status": a.get("status", "unknown"),
                "added_at": a.get("added_at"),
                "task_id": a.get("task_id"),
            }
            for a in atts
        ]
        click.echo(json.dumps(output, indent=2))
        return

    if not atts:
        if show_all:
            console.print("[dim]No attachments found[/dim]")
        else:
            console.print(f"[dim]No attachments for {task_id}[/dim]")
        return

    if short:
        for att in atts:
            name = att.get("original_name") or "(unnamed)"
            size = format_size(att["size"])
            console.print(f"{att['hash'][:8]} {name} {size}")
        return

    table = Table(show_header=True)
    table.add_column("Hash", style="cyan")
    if show_all:
        table.add_column("Task", style="green")
    table.add_column("Name")
    table.add_column("Label")
    table.add_column("Size", justify="right")
    table.add_column("Type")
    table.add_column("Storage")
    table.add_column("Status")

    for att in atts:
        status_style = "red" if att.get("status") == "missing" else ""
        row = [
            att["hash"][:8],
        ]
        if show_all:
            row.append(att.get("task_id") or "-")
        row.extend(
            [
                att.get("original_name") or "-",
                att.get("label") or "-",
                format_size(att["size"]),
                att.get("mime_type") or "-",
                att.get("storage", "unknown"),
                f"[{status_style}]{att.get('status', 'unknown')}[/{status_style}]"
                if status_style
                else att.get("status", "unknown"),
            ]
        )
        table.add_row(*row)

    console.print(table)


@attachment.command("remove")
@click.argument("task_id", type=TASK_ID)
@click.argument("hash_prefix")
def attachment_remove(task_id, hash_prefix):
    """Unlink an attachment from a task.

    The attachment content is retained until garbage collected with
    'bloon gc --attachments'. Provide at least 4 characters of the hash.
    """
    conn = get_db()

    # Validate task exists
    task = get_task(conn, task_id)
    if not task:
        console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    # Look up hash by prefix
    full_hash, error = lookup_attachment_by_prefix(conn, hash_prefix)
    if error:
        console.print(f"[red]Error: {error}[/red]")
        sys.exit(1)

    # Unlink
    if unlink_attachment(conn, task_id, full_hash):
        console.print(f"Detached [yellow]{hash_prefix}[/yellow] from [green]{task_id}[/green]")
    else:
        console.print(f"[yellow]Attachment {hash_prefix} not linked to {task_id}[/yellow]")


@attachment.command("export")
@click.argument("hash_prefix")
@click.argument("dest", type=click.Path())
@click.option("--task", "task_id", type=TASK_ID, help="Task ID for original_name lookup when dest is directory")
@click.option("--force", is_flag=True, help="Overwrite existing file")
def attachment_export(hash_prefix, dest, task_id, force):
    """Export an attachment to a file.

    DEST can be a filename or a directory. If DEST is a directory, the original
    filename is used (requires --task to determine which task's name to use if
    the attachment is linked to multiple tasks with different names).
    """
    conn = get_db()
    db_path = get_db_path()

    # Look up hash by prefix
    full_hash, error = lookup_attachment_by_prefix(conn, hash_prefix)
    if error:
        console.print(f"[red]Error: {error}[/red]")
        sys.exit(1)

    # Get attachment content
    content = get_attachment_content(conn, full_hash, db_path)
    if content is None:
        # Check if attachment exists but file is missing
        att = get_attachment(conn, full_hash)
        if att is None:
            console.print(f"[red]Attachment {hash_prefix} not found[/red]")
        else:
            files_dir = get_files_dir(db_path)
            expected_path = files_dir / att["external_path"]
            console.print(
                f"[red]Attachment file missing from disk; expected: {expected_path}[/red]"
            )
        sys.exit(1)

    # Determine destination path
    from pathlib import Path

    dest_path = Path(dest)

    if dest_path.is_dir():
        # Need to determine filename
        if task_id:
            # Get original_name from specific task
            cursor = conn.execute(
                "SELECT original_name FROM task_attachments WHERE task_id = ? AND hash = ?",
                (task_id, full_hash),
            )
            row = cursor.fetchone()
            if row is None:
                console.print(f"[red]Attachment {hash_prefix} not linked to task {task_id}[/red]")
                sys.exit(1)
            original_name = row["original_name"]
        else:
            # Check how many different names this attachment has
            cursor = conn.execute(
                "SELECT DISTINCT original_name FROM task_attachments WHERE hash = ? AND original_name IS NOT NULL",
                (full_hash,),
            )
            names = [r["original_name"] for r in cursor.fetchall()]

            if len(names) == 0:
                console.print(
                    "[red]No original name recorded for this attachment; provide explicit filename[/red]"
                )
                sys.exit(1)
            elif len(names) == 1:
                original_name = names[0]
            else:
                console.print(
                    f"[red]Attachment has multiple names: {', '.join(names)}; use --task or explicit filename[/red]"
                )
                sys.exit(1)

        dest_path = dest_path / original_name

    # Check if destination exists
    if dest_path.exists() and not force:
        console.print(f"[red]Destination exists: {dest_path}. Use --force to overwrite.[/red]")
        sys.exit(1)

    # Write content
    dest_path.write_bytes(content)
    console.print(f"Exported to [green]{dest_path}[/green] ({format_size(len(content))})")


@attachment.command("show")
@click.argument("hash_prefix")
def attachment_show(hash_prefix):
    """Output attachment content to stdout.

    Useful for piping to other commands or inspecting text-based attachments.
    Binary content is written directly to stdout.
    """
    conn = get_db()
    db_path = get_db_path()

    # Look up hash by prefix
    full_hash, error = lookup_attachment_by_prefix(conn, hash_prefix)
    if error:
        error_console.print(f"[red]Error: {error}[/red]")
        sys.exit(1)

    # Get content
    content = get_attachment_content(conn, full_hash, db_path)
    if content is None:
        error_console.print(f"[red]Attachment content not found[/red]")
        sys.exit(1)

    # Write to stdout (binary mode)
    sys.stdout.buffer.write(content)


@main.command()
@click.option(
    "--attachments",
    "gc_attachments_flag",
    is_flag=True,
    help="Garbage collect orphaned attachments",
)
@click.option("--dry-run", is_flag=True, help="Show what would be deleted without deleting")
def gc(gc_attachments_flag, dry_run):
    """Garbage collect orphaned data.

    Use --attachments to remove attachments with no task references.
    """
    if not gc_attachments_flag:
        console.print(
            "[yellow]No action specified. Use --attachments to garbage collect attachments.[/yellow]"
        )
        return

    conn = get_db()
    db_path = get_db_path()

    deleted = gc_attachments(conn, db_path, dry_run=dry_run)

    if not deleted:
        console.print("[dim]No orphaned attachments found[/dim]")
        return

    if dry_run:
        console.print(f"[yellow]Would delete {len(deleted)} orphaned attachment(s):[/yellow]")
    else:
        console.print(f"[green]Deleted {len(deleted)} orphaned attachment(s):[/green]")

    for att in deleted:
        storage = "external" if att.get("external_path") else "database"
        error = att.get("error", "")
        error_str = f" [red]({error})[/red]" if error else ""
        console.print(f"  {att['hash'][:8]} ({format_size(att['size'])}, {storage}){error_str}")


@main.command()
@click.option(
    "--attachments",
    "verify_attachments_flag",
    is_flag=True,
    help="Verify external attachment files exist",
)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def verify(verify_attachments_flag, json_output):
    """Verify data integrity.

    Use --attachments to check that all external attachment files exist on disk.
    """
    if not verify_attachments_flag:
        console.print(
            "[yellow]No action specified. Use --attachments to verify attachment files.[/yellow]"
        )
        return

    conn = get_db()
    db_path = get_db_path()

    missing = verify_attachments(conn, db_path)

    if json_output:
        output = {
            "status": "ok" if not missing else "missing_files",
            "missing_count": len(missing),
            "missing": [
                {
                    "hash": a["hash"],
                    "size": a["size"],
                    "expected_path": str(get_files_dir(db_path) / a["external_path"]),
                }
                for a in missing
            ],
        }
        click.echo(json.dumps(output, indent=2))
        return

    if not missing:
        console.print("[green]All external attachment files verified OK[/green]")
        return

    console.print(f"[red]Missing {len(missing)} external attachment file(s):[/red]")
    files_dir = get_files_dir(db_path)
    for att in missing:
        expected = files_dir / att["external_path"]
        console.print(f"  {att['hash'][:8]} - expected: {expected}")

    sys.exit(1)


def fetch_linear_issue(identifier: str) -> dict:
    """Fetch a Linear issue using the linearis CLI.

    Returns a dict with issue data or error information.
    """
    try:
        result = subprocess.run(
            ["linearis", "issues", "read", identifier],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode == 0:
            return json.loads(result.stdout)
        else:
            return {
                "error": result.stderr.strip() or f"linearis exited with code {result.returncode}"
            }
    except subprocess.TimeoutExpired:
        return {"error": "linearis command timed out"}
    except FileNotFoundError:
        return {"error": "linearis CLI not found"}
    except json.JSONDecodeError as e:
        return {"error": f"Failed to parse linearis output: {e}"}
    except Exception as e:
        return {"error": str(e)}


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option("--json", "json_output", is_flag=True, default=True, help="Output as JSON (default)")
@click.option(
    "--markdown", "markdown_output", is_flag=True, help="Output as Markdown for AI consumption"
)
def context(task_id, json_output, markdown_output):
    """Aggregate all context for a task including external issues.

    Fetches task details, comments, refs, and linked external issues (Linear).
    Useful for AI agents that need full context before working on a task.
    """
    conn = get_db()

    # Get task
    task = get_task(conn, task_id)
    if not task:
        console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    # Get comments and refs
    comments = get_comments(conn, task_id)
    refs = get_refs(conn, task_id)

    # Fetch external issues for linear refs
    external = {}
    for ref in refs:
        if ref["ref_type"] == "linear":
            linear_id = ref["ref_value"]
            key = f"linear:{linear_id}"
            external[key] = fetch_linear_issue(linear_id)

    if markdown_output:
        # Output as markdown
        output_lines = []

        # Task section
        output_lines.append(f"# Task: {task['id']}")
        output_lines.append("")
        output_lines.append(f"**Title:** {task['title']}")
        output_lines.append(f"**Project:** {task['project']}")
        output_lines.append(f"**Status:** {task['status']}")
        output_lines.append(f"**Priority:** P{task['priority']}")

        if task["due"]:
            output_lines.append(f"**Due:** {task['due']}")
        if task["defer"]:
            output_lines.append(f"**Defer until:** {task['defer']}")
        if task["owner"]:
            output_lines.append(f"**Owner:** {task['owner']}")
        if task["tags"]:
            output_lines.append(f"**Tags:** {task['tags']}")
        if task["blocked_by"]:
            output_lines.append(f"**Blocked by:** {task['blocked_by']}")
        if task["parent_id"]:
            output_lines.append(f"**Parent:** {task['parent_id']}")
        if task.get("done_when"):
            output_lines.append(f"**Done when:** {task['done_when']}")

        # Notes section
        if task["notes"]:
            output_lines.append("")
            output_lines.append("## Notes")
            output_lines.append("")
            output_lines.append(task["notes"])

        # References section
        if refs:
            output_lines.append("")
            output_lines.append("## References")
            output_lines.append("")
            for ref in refs:
                label = f" ({ref['label']})" if ref["label"] else ""
                output_lines.append(f"- [{ref['ref_type']}] {ref['ref_value']}{label}")

        # Comments section
        if comments:
            output_lines.append("")
            output_lines.append("## Comments")
            output_lines.append("")
            for c in comments:
                created = c["created_at"][:16].replace("T", " ") if c["created_at"] else ""
                output_lines.append(f"**[{created}]**")
                output_lines.append(c["body"])
                output_lines.append("")

        # External issues section
        if external:
            output_lines.append("")
            output_lines.append("## External Issues")

            for key, issue_data in external.items():
                output_lines.append("")
                output_lines.append(f"### {key}")
                output_lines.append("")

                if "error" in issue_data:
                    output_lines.append(f"*Error fetching issue: {issue_data['error']}*")
                else:
                    if issue_data.get("identifier"):
                        output_lines.append(f"**Identifier:** {issue_data['identifier']}")
                    if issue_data.get("title"):
                        output_lines.append(f"**Title:** {issue_data['title']}")
                    if issue_data.get("state"):
                        state = issue_data["state"]
                        if isinstance(state, dict):
                            output_lines.append(f"**State:** {state.get('name', state)}")
                        else:
                            output_lines.append(f"**State:** {state}")
                    if issue_data.get("priority"):
                        output_lines.append(f"**Priority:** {issue_data['priority']}")

                    if issue_data.get("description"):
                        output_lines.append("")
                        output_lines.append("**Description:**")
                        output_lines.append("")
                        output_lines.append(issue_data["description"])

                    if issue_data.get("comments"):
                        output_lines.append("")
                        output_lines.append("**Comments:**")
                        output_lines.append("")
                        for comment in issue_data["comments"]:
                            if isinstance(comment, dict):
                                body = comment.get("body", str(comment))
                                created = (
                                    comment.get("createdAt", "")[:16].replace("T", " ")
                                    if comment.get("createdAt")
                                    else ""
                                )
                                if created:
                                    output_lines.append(f"- [{created}] {body}")
                                else:
                                    output_lines.append(f"- {body}")
                            else:
                                output_lines.append(f"- {comment}")

        click.echo("\n".join(output_lines))
    else:
        # Output as JSON (default)
        output = {
            "task": task_to_dict(task, refs),
            "comments": [
                {
                    "id": c["id"],
                    "body": c["body"],
                    "created_at": c["created_at"],
                }
                for c in comments
            ],
            "refs": [
                {
                    "type": r["ref_type"],
                    "value": r["ref_value"],
                    "label": r["label"],
                }
                for r in refs
            ],
            "external": external,
        }
        click.echo(json.dumps(output, indent=2))


@main.command()
@click.argument("linear_id")  # e.g., PROJ-9008
@click.option(
    "-p", "--project", help="Project name (auto-detected from Linear team if not provided)"
)
@click.option("--prefix", help="Project prefix (only used if project is new)")
@click.option("-t", "--title", help="Override title (default: fetched from Linear)")
@click.option("--note", help="Initial notes")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def shadow(linear_id, project, prefix, title, note, json_output):
    """Create a shadow task linked to a Linear issue.

    Convenience command to create tasks that track Linear issues.
    If no title is provided, it will be fetched from Linear via linearis.
    If no project is specified, it will be auto-detected from the Linear team
    prefix (e.g., PROJ from PROJ-9008) using project-config.yaml mappings.

    Example:
        bloon shadow PROJ-9008 -p product "Optional notes"
        bloon shadow PROJ-9008  # auto-detect project from PROJ team mapping
    """
    conn = get_db()

    # Auto-detect project from Linear team if not provided
    if not project:
        # Extract team prefix from linear_id (e.g., "PROJ" from "PROJ-9008")
        if "-" not in linear_id:
            console.print(
                f"[red]Error: Invalid Linear ID format '{linear_id}'. Expected format: TEAM-123[/red]"
            )
            sys.exit(1)

        team_prefix = linear_id.split("-")[0].upper()
        project = get_project_for_linear_team(team_prefix)

        if not project:
            console.print(f"[red]Error: No project found with Linear team '{team_prefix}'[/red]")
            console.print(
                f"[dim]To configure a project for this team, add to project-config.yaml:[/dim]"
            )
            console.print(f"[dim]  task:[/dim]")
            console.print(f"[dim]    external:[/dim]")
            console.print(f"[dim]      linear:[/dim]")
            console.print(f"[dim]        team: {team_prefix}[/dim]")
            sys.exit(1)

    # Ensure project is registered (prompts for prefix if new)
    ensure_project_exists(conn, project, prefix)

    # Fetch title from Linear if not provided
    if not title:
        try:
            result = subprocess.run(
                ["linearis", "issues", "read", linear_id],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if result.returncode != 0:
                console.print(f"[red]Error fetching Linear issue: {result.stderr.strip()}[/red]")
                sys.exit(1)

            import json as json_module

            issue_data = json_module.loads(result.stdout)
            linear_title = issue_data.get("title", "")
            if not linear_title:
                console.print(
                    f"[red]Error: Could not get title from Linear issue {linear_id}[/red]"
                )
                sys.exit(1)
            title = f"Shadow: {linear_title}"
        except subprocess.TimeoutExpired:
            console.print(f"[red]Error: Timeout fetching Linear issue {linear_id}[/red]")
            sys.exit(1)
        except FileNotFoundError:
            console.print(
                f"[red]Error: linearis CLI not found. Install it or provide --title[/red]"
            )
            sys.exit(1)
        except json.JSONDecodeError:
            console.print(f"[red]Error: Could not parse Linear response for {linear_id}[/red]")
            sys.exit(1)

    # Get defaults
    priority = get_default_priority()
    owner = get_default_owner()

    # Auto-capture session info from environment
    session_id, session_source = detect_session_info()

    # Capture which session created this task (for Total Recall provenance)
    created_in_session = os.environ.get("CLAUDE_SESSION_ID")

    # Generate sequential ID for project
    task_id = get_next_task_id(conn, project)
    task = create_task(
        conn,
        id=task_id,
        title=title,
        project=project,
        priority=priority,
        owner=owner,
        notes=note,
        session_id=session_id,
        session_source=session_source,
        created_in_session=created_in_session,
    )

    # Add linear ref
    add_ref(conn, task_id, "linear", linear_id)

    if json_output:
        task_refs = get_refs(conn, task_id)
        click.echo(json.dumps(task_to_dict(task, task_refs), indent=2))
    else:
        console.print(f"Created [green]{task_id}[/green]: {title} [dim][{project}][/dim]")
        console.print(f"  Linked to [cyan]linear:{linear_id}[/cyan]")


# =============================================================================
# Session tracking commands
# =============================================================================


def get_current_task_file() -> Path:
    """Get path to .claude/current-task file."""
    claude_dir = Path.cwd() / ".claude"
    return claude_dir / "current-task"


def get_current_task() -> Optional[str]:
    """Read current task from .claude/current-task file."""
    task_file = get_current_task_file()
    if task_file.exists():
        content = task_file.read_text().strip()
        return content if content else None
    return None


def set_current_task(task_id: str) -> None:
    """Write current task to .claude/current-task file."""
    task_file = get_current_task_file()
    task_file.parent.mkdir(parents=True, exist_ok=True)
    task_file.write_text(task_id + "\n")


def clear_current_task() -> None:
    """Clear .claude/current-task file."""
    task_file = get_current_task_file()
    if task_file.exists():
        task_file.unlink()


def format_duration(seconds: int) -> str:
    """Format seconds into human-readable duration."""
    if seconds < 60:
        return f"{seconds}s"
    elif seconds < 3600:
        minutes = seconds // 60
        return f"{minutes}m"
    else:
        hours = seconds // 3600
        minutes = (seconds % 3600) // 60
        if minutes:
            return f"{hours}h {minutes}m"
        return f"{hours}h"


@main.group()
def session():
    """Track work sessions on tasks.

    Sessions link Claude Code conversations to bloon tasks, enabling
    time tracking, crash recovery, and work continuity.
    """
    pass


@session.command("start")
@click.argument("task_id", type=TASK_ID, required=False)
@click.option("--session-id", required=True, help="Claude Code session UUID")
@click.option("--transcript", help="Path to transcript file")
@click.option("--model", help="Model name (e.g., claude-sonnet-4)")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def session_start(task_id, session_id, transcript, model, json_output):
    """Start tracking a session.

    Called by Claude Code hooks at session start. If TASK_ID is not provided,
    reads from .claude/current-task.

    The session is created with ended_at=NULL. If the session crashes (context
    exhaustion), ended_at remains NULL and can be detected on next start.
    """
    conn = get_db()

    # If no task_id provided, try to read from current-task file
    if not task_id:
        task_id = get_current_task()

    # Validate task exists if provided
    if task_id:
        task = get_task(conn, task_id)
        if not task:
            if json_output:
                click.echo(json.dumps({"error": f"Task {task_id} not found"}))
            else:
                error_console.print(f"[red]Task {task_id} not found[/red]")
            sys.exit(1)

    # Create session
    sess = create_session(
        conn,
        session_id=session_id,
        task_id=task_id,
        transcript_path=transcript,
        model=model,
    )

    # Log work event if task is linked
    if task_id:
        add_work_log(conn, task_id, "started", session_id, f"Session started")

    if json_output:
        click.echo(json.dumps(sess, indent=2))
    else:
        if task_id:
            console.print(f"[green]Started session[/green] {session_id[:8]}... on task {task_id}")
        else:
            console.print(f"[green]Started session[/green] {session_id[:8]}... (no task linked)")


@session.command("end")
@click.argument("session_id", required=True)
@click.option("--context-pct", type=float, help="Final context usage percentage")
@click.option("--cost", type=float, help="Total session cost in USD")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def session_end(session_id, context_pct, cost, json_output):
    """End a session.

    Called by Claude Code hooks at session end. Sets ended_at timestamp
    and optionally records final context usage and cost.
    """
    conn = get_db()

    sess = get_session(conn, session_id)
    if not sess:
        if json_output:
            click.echo(json.dumps({"error": f"Session {session_id} not found"}))
        else:
            error_console.print(f"[red]Session {session_id} not found[/red]")
        sys.exit(1)

    # End the session
    sess = end_session(
        conn,
        session_id=session_id,
        context_used_pct=context_pct,
        total_cost_usd=cost,
    )

    # Log work event if task was linked
    if sess["task_id"]:
        note = f"Session ended"
        if context_pct:
            note += f" at {context_pct:.1f}% context"
        add_work_log(conn, sess["task_id"], "paused", session_id, note)

    if json_output:
        click.echo(json.dumps(sess, indent=2))
    else:
        console.print(f"[green]Ended session[/green] {session_id[:8]}...")
        if sess["task_id"]:
            # Calculate session duration
            started = datetime.fromisoformat(sess["started_at"])
            ended = datetime.fromisoformat(sess["ended_at"])
            duration = int((ended - started).total_seconds())
            console.print(f"  Task: {sess['task_id']}")
            console.print(f"  Duration: {format_duration(duration)}")


@session.command("update")
@click.argument("session_id", required=True)
@click.option("--task", "task_id", type=TASK_ID, help="Link session to task")
@click.option("--context-pct", type=float, help="Current context usage percentage")
@click.option("--cost", type=float, help="Current session cost in USD")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def session_update(session_id, task_id, context_pct, cost, json_output):
    """Update session fields.

    Can be called periodically to update context usage and cost,
    or to link a session to a task after the fact.
    """
    conn = get_db()

    sess = get_session(conn, session_id)
    if not sess:
        if json_output:
            click.echo(json.dumps({"error": f"Session {session_id} not found"}))
        else:
            error_console.print(f"[red]Session {session_id} not found[/red]")
        sys.exit(1)

    # Build update fields
    fields = {}
    if task_id:
        # Validate task exists
        task = get_task(conn, task_id)
        if not task:
            if json_output:
                click.echo(json.dumps({"error": f"Task {task_id} not found"}))
            else:
                error_console.print(f"[red]Task {task_id} not found[/red]")
            sys.exit(1)
        fields["task_id"] = task_id
    if context_pct is not None:
        fields["context_used_pct"] = context_pct
    if cost is not None:
        fields["total_cost_usd"] = cost

    if not fields:
        if json_output:
            click.echo(json.dumps(sess, indent=2))
        else:
            console.print("[yellow]No updates specified[/yellow]")
        return

    sess = update_session(conn, session_id, **fields)

    if json_output:
        click.echo(json.dumps(sess, indent=2))
    else:
        console.print(f"[green]Updated session[/green] {session_id[:8]}...")


@session.command("list")
@click.argument("task_id", type=TASK_ID, required=False)
@click.option("--all", "show_all", is_flag=True, help="Include ended sessions")
@click.option("--limit", type=int, default=20, help="Maximum sessions to show")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def session_list(task_id, show_all, limit, json_output):
    """List sessions for a task or all sessions.

    By default shows only active (not ended) sessions. Use --all to
    include ended sessions.
    """
    conn = get_db()

    sessions = list_sessions(
        conn,
        task_id=task_id,
        include_ended=show_all,
        limit=limit,
    )

    if json_output:
        click.echo(json.dumps(sessions, indent=2))
        return

    if not sessions:
        if task_id:
            console.print(f"[dim]No sessions found for task {task_id}[/dim]")
        else:
            console.print("[dim]No sessions found[/dim]")
        return

    table = Table()
    table.add_column("Session ID", style="cyan", no_wrap=True)
    table.add_column("Task", style="green")
    table.add_column("Started")
    table.add_column("Duration")
    table.add_column("Context")
    table.add_column("Cost")
    table.add_column("Status")

    for sess in sessions:
        started = datetime.fromisoformat(sess["started_at"])
        started_str = started.strftime("%Y-%m-%d %H:%M")

        if sess["ended_at"]:
            ended = datetime.fromisoformat(sess["ended_at"])
            duration = int((ended - started).total_seconds())
            duration_str = format_duration(duration)
            status = "[dim]ended[/dim]"
        else:
            duration_str = "-"
            status = "[green]active[/green]"

        context_str = f"{sess['context_used_pct']:.0f}%" if sess["context_used_pct"] else "-"
        cost_str = f"${sess['total_cost_usd']:.2f}" if sess["total_cost_usd"] else "-"
        task_str = sess["task_id"] or "-"

        table.add_row(
            sess["id"][:8] + "...",
            task_str,
            started_str,
            duration_str,
            context_str,
            cost_str,
            status,
        )

    console.print(table)


@session.command("check")
@click.option("--task", "task_id", type=TASK_ID, help="Check for interrupted sessions for this task")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def session_check(task_id, json_output):
    """Check for interrupted (crashed) sessions.

    Detects sessions where ended_at is NULL and started_at is over 1 hour ago.
    This indicates a session that crashed (likely due to context exhaustion).

    If --task is provided, only checks that task. Otherwise checks
    .claude/current-task if it exists, or shows all interrupted sessions.

    Output includes task context and recent work log for resumption.
    """
    conn = get_db()

    # If no task specified, try to get from current-task file
    if not task_id:
        task_id = get_current_task()

    # Get interrupted sessions
    interrupted = get_interrupted_sessions(conn)

    # Filter by task if specified
    if task_id:
        interrupted = [s for s in interrupted if s.get("task_id") == task_id]

    if not interrupted:
        if json_output:
            click.echo(json.dumps({"interrupted": False, "sessions": []}))
        else:
            if task_id:
                console.print(f"[green]No interrupted sessions[/green] for task {task_id}")
            else:
                console.print("[green]No interrupted sessions detected[/green]")
        return

    # Build resumption context for each interrupted session
    resumption_data = []
    for sess in interrupted:
        session_info = {
            "session_id": sess["id"],
            "task_id": sess.get("task_id"),
            "started_at": sess["started_at"],
            "transcript_path": sess.get("transcript_path"),
            "model": sess.get("model"),
            "context_used_pct": sess.get("context_used_pct"),
        }

        # Get task context if linked
        if sess.get("task_id"):
            task = get_task(conn, sess["task_id"])
            if task:
                session_info["task"] = {
                    "id": task["id"],
                    "title": task["title"],
                    "notes": task.get("notes"),
                    "done_when": task.get("done_when"),
                    "status": task["status"],
                }

                # Get recent comments (checkpoints)
                comments = get_comments(conn, sess["task_id"])
                session_info["recent_comments"] = comments[-5:] if len(comments) > 5 else comments

                # Get work log for this session
                work_log = get_work_log(conn, sess["task_id"], limit=10)
                session_info["work_log"] = [
                    w for w in work_log if w.get("session_id") == sess["id"]
                ]

        resumption_data.append(session_info)

    if json_output:
        click.echo(json.dumps({
            "interrupted": True,
            "sessions": resumption_data,
        }, indent=2))
        return

    # Human-readable output
    console.print(f"[yellow]Found {len(interrupted)} interrupted session(s)[/yellow]")
    console.print()

    for data in resumption_data:
        console.print(f"[bold red]Interrupted Session: {data['session_id'][:8]}...[/bold red]")
        started = datetime.fromisoformat(data["started_at"])
        console.print(f"  Started: {started.strftime('%Y-%m-%d %H:%M')}")

        if data.get("context_used_pct"):
            console.print(f"  Last known context: {data['context_used_pct']:.0f}%")

        if data.get("task"):
            task = data["task"]
            console.print(f"  Task: [green]{task['id']}[/green] - {task['title']}")
            if task.get("done_when"):
                console.print(f"  Done when: {task['done_when']}")

            if data.get("recent_comments"):
                console.print("  Recent checkpoints:")
                for comment in data["recent_comments"][-3:]:
                    created = datetime.fromisoformat(comment["created_at"])
                    console.print(f"    [{created.strftime('%H:%M')}] {comment['body'][:60]}...")

        console.print()

    console.print("[dim]Previous session may have crashed due to context exhaustion.[/dim]")
    console.print("[dim]Check transcript for last actions and consider resuming work.[/dim]")


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def time(task_id, json_output):
    """Show total time spent on a task.

    Aggregates time across all completed sessions for the task.
    """
    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        if json_output:
            click.echo(json.dumps({"error": f"Task {task_id} not found"}))
        else:
            error_console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    total_seconds = get_total_session_time(conn, task_id)
    sessions = list_sessions(conn, task_id=task_id, include_ended=True)

    if json_output:
        output = {
            "task_id": task_id,
            "total_seconds": total_seconds,
            "total_formatted": format_duration(total_seconds),
            "session_count": len(sessions),
            "sessions": sessions,
        }
        click.echo(json.dumps(output, indent=2))
        return

    console.print(f"[bold]Time spent on {task_id}:[/bold] {task['title']}")
    console.print(f"  Total: [green]{format_duration(total_seconds)}[/green]")
    console.print(f"  Sessions: {len(sessions)}")

    if sessions:
        active = [s for s in sessions if not s["ended_at"]]
        if active:
            console.print(f"  [yellow]Active session in progress[/yellow]")


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def focus(task_id, json_output):
    """Set current focus task.

    Writes task ID to .claude/current-task. This file is read by
    session start hooks to automatically link sessions to tasks.
    """
    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        if json_output:
            click.echo(json.dumps({"error": f"Task {task_id} not found"}))
        else:
            error_console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    set_current_task(task_id)

    # Log focus event
    session_id = os.environ.get("CLAUDE_SESSION_ID")
    add_work_log(conn, task_id, "started", session_id, "Focus set")
    conn.commit()

    if json_output:
        output = {
            "task_id": task_id,
            "title": task["title"],
            "file": str(get_current_task_file()),
        }
        click.echo(json.dumps(output, indent=2))
    else:
        console.print(f"[green]Focus set to[/green] {task_id}: {task['title']}")
        console.print(f"  [dim]Wrote to {get_current_task_file()}[/dim]")


@main.command()
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def unfocus(json_output):
    """Clear current focus task.

    Removes .claude/current-task file. New sessions will not be
    automatically linked to a task.
    """
    task_file = get_current_task_file()
    current = get_current_task()

    if current:
        clear_current_task()
        if json_output:
            click.echo(json.dumps({"cleared": current}))
        else:
            console.print(f"[green]Cleared focus[/green] (was {current})")
    else:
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
    Uses Contextify to search conversation history.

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
        task_id = get_current_task()
        if not task_id:
            if json_output:
                click.echo(json.dumps({"error": "No task specified and no focus set"}))
            else:
                error_console.print("[red]No task specified and no focus set[/red]")
                console.print("[dim]Use: bloon pulse <task-id> or bloon focus <task-id>[/dim]")
            sys.exit(1)

    task = get_task(conn, task_id)
    if not task:
        if json_output:
            click.echo(json.dumps({"error": f"Task {task_id} not found"}))
        else:
            error_console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    # Check if contextify is available
    contextify_available = shutil.which("contextify") is not None

    signals = []
    alignment = "unknown"

    # Signal 1: Is this task currently focused?
    current_focus = get_current_task()
    is_focused = current_focus == task_id
    if is_focused:
        signals.append(("focus", True, "Task is currently focused"))
    else:
        signals.append(("focus", False, f"Not focused (current: {current_focus or 'none'})"))

    # Signal 2: Recent checkpoints/work log
    work_log = get_work_log(conn, task_id, limit=10)
    if work_log:
        last_entry = work_log[0]
        last_time = datetime.fromisoformat(last_entry["timestamp"].replace("Z", "+00:00"))
        age_minutes = (datetime.now(last_time.tzinfo) - last_time).total_seconds() / 60
        if age_minutes < 30:
            signals.append(("checkpoint", True, f"Last checkpoint: {int(age_minutes)} min ago"))
        elif age_minutes < 120:
            signals.append(("checkpoint", True, f"Last checkpoint: {int(age_minutes)} min ago"))
        else:
            hours = int(age_minutes / 60)
            signals.append(("checkpoint", False, f"Last checkpoint: {hours} hours ago"))
    else:
        signals.append(("checkpoint", False, "No checkpoints recorded"))

    # Signal 3: Task mentions in recent activity (via Contextify)
    mention_count = 0
    if contextify_available:
        try:
            result = subprocess.run(
                ["contextify", "search", task_id, "--project", ".", "--days", str(days), "--json", "--limit", "50"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if result.returncode == 0:
                data = json.loads(result.stdout)
                mention_count = len(data.get("data", []))
                if mention_count > 0:
                    signals.append(("mentions", True, f"Task mentioned {mention_count}x in last {days} day(s)"))
                else:
                    signals.append(("mentions", False, f"No mentions in last {days} day(s)"))
        except (subprocess.TimeoutExpired, json.JSONDecodeError, Exception) as e:
            signals.append(("mentions", None, f"Could not search: {e}"))
    else:
        signals.append(("mentions", None, "Contextify not installed"))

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
            "contextify_available": contextify_available,
        }
        click.echo(json.dumps(output, indent=2))
    else:
        console.print(f"\n[bold]Task:[/bold] {task_id} - {task['title']}")
        console.print(f"[bold]Focus time:[/bold] {time_str}")
        console.print(f"[bold]Alignment:[/bold] {alignment_icon} {alignment}\n")

        console.print("[bold]Signals:[/bold]")
        for name, ok, message in signals:
            if ok is True:
                console.print(f"  [green]✓[/green] {message}")
            elif ok is False:
                console.print(f"  [red]✗[/red] {message}")
            else:
                console.print(f"  [yellow]?[/yellow] {message}")

        if not contextify_available:
            console.print("\n[dim]Install Contextify for richer alignment analysis[/dim]")


@main.group()
def hooks():
    """Manage bloon hooks for Claude Code integration."""
    pass


def get_hooks_source_dir() -> Path:
    """Get the source directory for bundled hook files."""
    # Use importlib.resources to find bundled hooks
    try:
        if sys.version_info >= (3, 11):
            files = importlib.resources.files("bloon") / "hooks"
            return Path(str(files))
        else:
            # Fallback for older Python
            import pkg_resources
            return Path(pkg_resources.resource_filename("bloon", "hooks"))
    except Exception:
        # Development fallback - look relative to this file
        cli_path = Path(__file__).parent
        hooks_path = cli_path / "hooks"
        if hooks_path.exists():
            return hooks_path
        # Try repo root
        repo_hooks = cli_path.parent.parent.parent / "hooks"
        if repo_hooks.exists():
            return repo_hooks
        raise click.ClickException("Could not find bundled hooks directory")


def merge_settings(target: dict, source: dict) -> dict:
    """Deep merge source into target, appending to hook arrays."""
    result = target.copy()

    # Merge statusLine (source wins if present)
    if "statusLine" in source:
        result["statusLine"] = source["statusLine"]

    # Merge hooks by appending to arrays
    if "hooks" in source:
        if "hooks" not in result:
            result["hooks"] = {}
        for hook_type, hook_list in source["hooks"].items():
            if hook_type not in result["hooks"]:
                result["hooks"][hook_type] = []
            # Append new hooks, avoiding duplicates by command
            existing_commands = set()
            for h in result["hooks"][hook_type]:
                for hh in h.get("hooks", []):
                    existing_commands.add(hh.get("command", ""))
            for hook_entry in hook_list:
                new_hooks = []
                for hh in hook_entry.get("hooks", []):
                    if hh.get("command", "") not in existing_commands:
                        new_hooks.append(hh)
                if new_hooks:
                    result["hooks"][hook_type].append({
                        **hook_entry,
                        "hooks": new_hooks,
                    })

    return result


HOOK_FILES = [
    "bloon-session-start.sh",
    "bloon-session-end.sh",
    "bloon-checkpoint.sh",
    "bloon-statusline.sh",
    "bloon-prompt-detect.sh",
    "bloon-artifact-watch.sh",
    "bloon-frontmatter-inject.sh",
]

LAUNCHD_PLIST = "com.bloon.artifact-watcher.plist"


def install_artifact_daemon(source_dir: Path, hooks_dir: Path, force: bool = False) -> dict:
    """Install the artifact watcher launchd daemon.

    Returns dict with installation status.
    """
    result = {
        "installed": False,
        "skipped": False,
        "loaded": False,
        "error": None,
    }

    launch_agents_dir = Path.home() / "Library" / "LaunchAgents"
    plist_source = source_dir / LAUNCHD_PLIST
    plist_dest = launch_agents_dir / LAUNCHD_PLIST

    # Check if source exists
    if not plist_source.exists():
        result["error"] = f"Plist template not found: {plist_source}"
        return result

    # Check if already installed
    if plist_dest.exists() and not force:
        result["skipped"] = True
        return result

    # Ensure LaunchAgents directory exists
    launch_agents_dir.mkdir(parents=True, exist_ok=True)

    # Ensure ~/.bloon directory exists for logs
    bloon_dir = Path.home() / ".bloon"
    bloon_dir.mkdir(parents=True, exist_ok=True)

    try:
        # Read and customize plist template
        with open(plist_source) as f:
            plist_content = f.read()

        # Replace placeholders
        home_dir = str(Path.home())
        plist_content = plist_content.replace("__HOME__", home_dir)
        plist_content = plist_content.replace("__HOOKS_DIR__", str(hooks_dir))

        # Unload existing daemon if running
        import subprocess
        subprocess.run(
            ["launchctl", "unload", str(plist_dest)],
            capture_output=True,
        )

        # Write customized plist
        with open(plist_dest, "w") as f:
            f.write(plist_content)

        result["installed"] = True

        # Load the daemon
        load_result = subprocess.run(
            ["launchctl", "load", str(plist_dest)],
            capture_output=True,
            text=True,
        )

        if load_result.returncode == 0:
            result["loaded"] = True
        else:
            result["error"] = f"Failed to load daemon: {load_result.stderr}"

    except Exception as e:
        result["error"] = str(e)

    return result


@hooks.command("install")
@click.option("--global", "use_global", is_flag=True, help="Install to ~/.claude/ instead of project")
@click.option("--force", is_flag=True, help="Overwrite existing hooks")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def hooks_install(use_global, force, json_output):
    """Install bloon hooks into a project.

    Copies hook scripts to .claude/hooks/ and merges settings.json
    with the necessary hook configuration.

    By default, installs to the current project. Use --global to
    install to ~/.claude/ for all projects.

    \b
    Examples:
        bloon hooks install          # Install to current project
        bloon hooks install --global # Install globally
        bloon hooks install --force  # Overwrite existing hooks
    """
    # Determine target directory
    if use_global:
        target_dir = Path.home() / ".claude"
    else:
        target_dir = Path.cwd() / ".claude"

    hooks_dir = target_dir / "hooks"
    settings_file = target_dir / "settings.json"

    # Get source hooks
    source_dir = get_hooks_source_dir()

    installed = []
    skipped = []
    errors = []

    # Create hooks directory
    hooks_dir.mkdir(parents=True, exist_ok=True)

    # Copy hook files
    for hook_file in HOOK_FILES:
        source_path = source_dir / hook_file
        target_path = hooks_dir / hook_file

        if not source_path.exists():
            errors.append(f"Source hook not found: {hook_file}")
            continue

        if target_path.exists() and not force:
            skipped.append(hook_file)
            continue

        try:
            shutil.copy2(source_path, target_path)
            # Make executable
            target_path.chmod(target_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            installed.append(hook_file)
        except Exception as e:
            errors.append(f"Failed to copy {hook_file}: {e}")

    # Load and merge settings
    settings_source = source_dir / "settings-template.json"
    settings_merged = False
    settings_created = False

    if settings_source.exists():
        try:
            with open(settings_source) as f:
                new_settings = json.load(f)

            if settings_file.exists():
                with open(settings_file) as f:
                    existing_settings = json.load(f)
                merged = merge_settings(existing_settings, new_settings)
                with open(settings_file, "w") as f:
                    json.dump(merged, f, indent=2)
                    f.write("\n")
                settings_merged = True
            else:
                with open(settings_file, "w") as f:
                    json.dump(new_settings, f, indent=2)
                    f.write("\n")
                settings_created = True
        except Exception as e:
            errors.append(f"Failed to update settings.json: {e}")

    # Install artifact watcher daemon (global install only, macOS only)
    daemon_result = None
    if use_global and sys.platform == "darwin":
        daemon_result = install_artifact_daemon(source_dir, hooks_dir, force)
        if daemon_result.get("error"):
            errors.append(f"Artifact daemon: {daemon_result['error']}")

    result = {
        "target_dir": str(target_dir),
        "hooks_installed": installed,
        "hooks_skipped": skipped,
        "settings_merged": settings_merged,
        "settings_created": settings_created,
        "daemon_installed": daemon_result.get("installed") if daemon_result else False,
        "daemon_loaded": daemon_result.get("loaded") if daemon_result else False,
        "errors": errors,
    }

    if json_output:
        click.echo(json.dumps(result, indent=2))
        return

    # Human-readable output
    if installed:
        console.print(f"[green]Installed {len(installed)} hook(s)[/green] to {hooks_dir}")
        for h in installed:
            console.print(f"  [dim]+ {h}[/dim]")

    if skipped:
        console.print(f"[yellow]Skipped {len(skipped)} existing hook(s)[/yellow] (use --force to overwrite)")
        for h in skipped:
            console.print(f"  [dim]~ {h}[/dim]")

    if settings_created:
        console.print(f"[green]Created[/green] {settings_file}")
    elif settings_merged:
        console.print(f"[green]Updated[/green] {settings_file}")

    # Report daemon status
    if daemon_result:
        if daemon_result.get("installed") and daemon_result.get("loaded"):
            console.print(f"[green]Installed artifact watcher daemon[/green]")
        elif daemon_result.get("skipped"):
            console.print(f"[yellow]Artifact watcher daemon already installed[/yellow] (use --force to reinstall)")
        elif daemon_result.get("installed"):
            console.print(f"[yellow]Installed artifact watcher daemon[/yellow] (failed to load)")

    if errors:
        for err in errors:
            error_console.print(f"[red]Error:[/red] {err}")
        sys.exit(1)

    if not installed and not skipped:
        console.print("[dim]No hooks to install[/dim]")
    else:
        console.print()
        console.print("[green]Done![/green] Restart Claude Code for hooks to take effect.")


@hooks.command("list")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def hooks_list(json_output):
    """List available hooks.

    Shows all hook scripts that can be installed.
    """
    source_dir = get_hooks_source_dir()

    hooks_info = []
    for hook_file in HOOK_FILES:
        source_path = source_dir / hook_file
        info = {
            "name": hook_file,
            "exists": source_path.exists(),
        }
        if source_path.exists():
            # Read first comment line for description
            with open(source_path) as f:
                lines = f.readlines()
                for line in lines[1:5]:  # Skip shebang, check next few lines
                    if line.startswith("# ") and not line.startswith("# Bloon"):
                        info["description"] = line[2:].strip()
                        break
        hooks_info.append(info)

    if json_output:
        click.echo(json.dumps(hooks_info, indent=2))
        return

    console.print("[bold]Available bloon hooks:[/bold]")
    for hook in hooks_info:
        status = "[green]✓[/green]" if hook["exists"] else "[red]✗[/red]"
        desc = hook.get("description", "")
        console.print(f"  {status} {hook['name']}")
        if desc:
            console.print(f"      [dim]{desc}[/dim]")


@hooks.command("status")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def hooks_status(json_output):
    """Check hook installation status.

    Shows which hooks are installed in the current project.
    """
    project_dir = Path.cwd() / ".claude"
    global_dir = Path.home() / ".claude"

    def check_dir(dir_path: Path) -> dict:
        hooks_dir = dir_path / "hooks"
        settings_file = dir_path / "settings.json"

        result = {
            "path": str(dir_path),
            "exists": dir_path.exists(),
            "hooks_dir_exists": hooks_dir.exists(),
            "settings_exists": settings_file.exists(),
            "installed_hooks": [],
        }

        if hooks_dir.exists():
            for hook_file in HOOK_FILES:
                hook_path = hooks_dir / hook_file
                if hook_path.exists():
                    result["installed_hooks"].append(hook_file)

        return result

    project_status = check_dir(project_dir)
    global_status = check_dir(global_dir)

    if json_output:
        click.echo(json.dumps({
            "project": project_status,
            "global": global_status,
        }, indent=2))
        return

    def print_status(label: str, status: dict):
        console.print(f"[bold]{label}:[/bold] {status['path']}")
        if not status["exists"]:
            console.print("  [dim]Not configured[/dim]")
            return

        if status["installed_hooks"]:
            console.print(f"  [green]Hooks installed:[/green] {len(status['installed_hooks'])}/{len(HOOK_FILES)}")
            for h in status["installed_hooks"]:
                console.print(f"    [dim]+ {h}[/dim]")
            missing = set(HOOK_FILES) - set(status["installed_hooks"])
            for h in missing:
                console.print(f"    [yellow]- {h}[/yellow]")
        else:
            console.print("  [yellow]No hooks installed[/yellow]")

        if status["settings_exists"]:
            console.print("  [green]settings.json:[/green] configured")
        else:
            console.print("  [yellow]settings.json:[/yellow] missing")

    print_status("Project", project_status)
    console.print()
    print_status("Global", global_status)


if __name__ == "__main__":
    main()
