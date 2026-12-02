"""Bloon CLI task commands."""

import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
from datetime import datetime

import click
from rich.markup import escape
from rich.table import Table
from rich.text import Text
from rich.tree import Tree

from bloon.cli.common import (
    PRIORITY,
    PROJECT_PREFIX,
    TASK_ID,
    clear_focus_for_cwd,
    confirm_or_fail,
    console,
    detect_session_info,
    ensure_project_exists,
    error_console,
    fail,
    fetch_linear_issue,
    file_reference_callback,
    focus_root,
    focused_task_id,
    format_date,
    format_size,
    format_tasks_csv,
    format_tasks_markdown,
    get_all_descendants,
    get_db,
    get_git_context,
    infer_phase,
    normalize_datetime,
    parse_date,
    parse_due_within,
    parse_ref,
    refresh_focus_cache,
    requested_task_id,
    resolve_file_reference,
    set_focus_for_cwd,
    task_to_dict,
    update_session_state,
)
from bloon.cli.history import (
    compute_changes,
    edit_history_meta,
    field_value,
    format_change,
    format_tags,
    join_tags,
    parent_error,
    parse_tag_values,
    print_changes,
    short_text,
    split_tags,
    tag_guard_hint,
)
from bloon.cli.main import main
from bloon.config import (
    get_closing_subtasks,
    get_db_path,
    get_default_owner,
    get_default_priority,
    get_project_for_linear_team,
)
from bloon.db import (
    SORT_ALIASES,
    SORT_FIELDS,
    VALID_LINK_TYPES,
    add_activity,
    add_comment,
    add_link,
    add_ref,
    alias_reason,
    blocks_path_exists,
    create_task_with_next_id,
    delete_task,
    find_next_focus_task,
    get_activity,
    get_blocked_tasks,
    get_comments,
    get_expectations,
    get_links,
    get_project,
    get_ready_tasks,
    get_refs,
    get_session,
    get_subtask_progress,
    get_subtasks,
    get_task,
    get_task_aliases,
    get_task_attachments,
    get_task_depth,
    get_tasks_with_children,
    is_blocked_by_task,
    list_descendants,
    list_projects,
    list_tasks,
    move_task,
    queue_list,
    queue_remove,
    remove_link,
    remove_ref,
    search_by_ref,
    search_tasks,
    update_task,
)
from bloon.db import (
    queue_next as db_queue_next,
)
from bloon.identity import CLAIM_FIELDS, format_claim, format_claim_time
from bloon.ids import is_valid_id


def _task_citation(conn: sqlite3.Connection, task_id: str) -> str:
    """Pair a related task ID with its title, if it can be resolved."""
    task = get_task(conn, task_id)
    if task is None:
        return task_id
    return f"{task_id} ({' '.join(task['title'].split())})"


def _blocker_citations(conn: sqlite3.Connection, blocked_by: str) -> str:
    """Resolve known IDs while preserving free-form legacy blockers."""
    return ", ".join(_task_citation(conn, part.strip()) for part in blocked_by.split(","))


@main.command()
@click.argument("task_ids", nargs=-1, required=True, type=TASK_ID)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def label(task_ids, json_output):
    """Print IDs with their titles for citing tasks to people.

    Accepts multiple IDs and resolves aliases. Titles are kept whole so that
    truncation cannot silently remove the detail that distinguishes tasks.
    """
    conn = get_db()
    labels = []
    for task_id in task_ids:
        task = get_task(conn, task_id)
        if task is None:
            fail(f"Task {task_id} not found", json_output=json_output)
        labels.append({"id": task["id"], "title": " ".join(task["title"].split())})

    if json_output:
        click.echo(json.dumps(labels, indent=2))
    else:
        for item in labels:
            click.echo(f"{item['id']} ({item['title']})")


# =============================================================================
# Removed option guard
# =============================================================================


def _find_advance_candidate(
    conn: sqlite3.Connection,
    task: dict,
    worktree_id: str | None,
) -> dict | None:
    """Find the next focus candidate without setting focus.

    Checks queue first (authoritative), then same-parent sibling.

    Returns dict with keys: id, title, source ("queue" or "sibling"), or None.
    """
    from bloon.config import get_project_from_cwd, get_worktree_from_cwd

    task_project = task.get("project")
    detected_project = get_project_from_cwd()
    wt_id = get_worktree_from_cwd() if task_project and task_project == detected_project else None
    if worktree_id is not None:
        wt_id = worktree_id

    next_queued = db_queue_next(conn, project=task_project, worktree_id=wt_id)
    if next_queued:
        return {
            "id": next_queued["id"],
            "title": next_queued["title"],
            "source": "queue",
        }

    # Try sibling logic (leaf subtask with same parent)
    task_id = task["id"]
    subtasks = get_subtasks(conn, task_id)
    is_leaf = len(subtasks) == 0

    if is_leaf and task["parent_id"] is not None:
        next_task_id = find_next_focus_task(conn, task_id)
        if next_task_id:
            next_data = get_task(conn, next_task_id)
            if next_data and next_data["parent_id"] == task["parent_id"]:
                return {
                    "id": next_task_id,
                    "title": next_data["title"],
                    "source": "sibling",
                }

    return None


def _clear_focus_interactive(
    conn: sqlite3.Connection,
    completed_task_id: str,
) -> None:
    """Clear focus inside the completion transaction."""
    clear_focus_for_cwd(conn, commit=False)


def _note_not_an_option(ctx, param, value):
    """Guide users away from --note on commands that don't support it."""
    if value:
        raise click.UsageError(
            "--note is not supported on this command. "
            "Use 'bloon comment <task> \"text\"' to add a note, "
            "or --note on 'bloon add' or 'bloon done'."
        )


# =============================================================================
# Positional project resolution
# =============================================================================


def _resolve_positional_project(conn, positional_arg, flag_project):
    """Resolve an optional positional arg that might be a project name.

    Used by commands that accept `-p PROJECT` but also want to allow
    `bloon <cmd> PROJECT` as a shorthand. If the positional arg matches
    a known project, returns it. Otherwise returns None (treat it as
    something else or error).

    Returns:
        project name if positional_arg is a known project (and flag_project
        was not set), else None.
    """
    if positional_arg and not flag_project:
        if get_project(conn, positional_arg):
            return positional_arg
    return None


# =============================================================================
# Helper functions for tree display
# =============================================================================


def format_refs_compact(refs: list[dict], expectations: dict | None) -> str:
    """Format refs in compact display format.

    Args:
        refs: List of ref dicts from get_refs()
        expectations: Dict like {"needs_linear": True, "needs_pr": True}

    Returns:
        Formatted string like "(PROJ-9011/#123)" or "(NEEDED)" or ""
    """
    parts = []
    has_linear = False
    has_pr = False

    for ref in refs:
        if ref["ref_type"] == "linear":
            parts.append(ref["ref_value"])  # e.g., "PROJ-9011"
            has_linear = True
        elif ref["ref_type"] == "pr":
            parts.append(f"#{ref['ref_value']}")  # e.g., "#123"
            has_pr = True
        elif ref["ref_type"] == "github":
            parts.append(f"gh:{ref['ref_value']}")
            has_linear = True  # github counts as external tracker

    # Check expectations
    if expectations:
        if expectations.get("needs_linear") and not has_linear:
            parts.append("NEEDED")
        elif expectations.get("needs_pr") and not has_pr:
            # Only show PR NEEDED if we have the external tracker
            if has_linear:
                parts.append("NEEDED")

    if not parts:
        return ""

    return f"({'/'.join(parts)})"


def get_task_status_icon(task: dict, conn) -> str:
    """Get status icon for task, checking blocked status."""
    if task["status"] in ("done", "closed"):
        return "[green]V[/green]"

    if task["status"] == "archived":
        return "[dim]A[/dim]"

    # Check if blocked via blocked_by field
    if task.get("blocked_by"):
        return "[red]x[/red]"

    # Check if blocked via task_links
    if is_blocked_by_task(conn, task["id"]):
        return "[red]x[/red]"

    if task["status"] == "in_progress":
        return "[cyan]>[/cyan]"

    return "[dim]o[/dim]"


# =============================================================================
# Task commands
# =============================================================================


@main.command()
@click.argument("title_or_project", required=False, default=None)
@click.argument("title_extra", required=False, default=None)
@click.option("-p", "--project", help="Project name (default: auto-detect from cwd)")
@click.option("--title", "title_opt", default=None, help="Task title (alternative to positional)")
@click.option("--prefix", type=PROJECT_PREFIX, help="Project prefix (only used if project is new)")
@click.option("--due", help="Due date (YYYY-MM-DD, +7d, tomorrow)")
@click.option("--defer", help="Defer until date")
@click.option("--priority", type=PRIORITY, help="Priority (0-3, p1, high, urgent)")
@click.option("--owner", help="Task owner")
@click.option("--tags", "--tag", help="Comma-separated tags")
@click.option(
    "--ref",
    "--link",
    "refs",
    multiple=True,
    help="Reference (type:value or just PROJ-123 for auto-detect)",
)
@click.option("--parent", type=TASK_ID, help="Parent task ID for subtasks")
@click.option(
    "--description",
    "--desc",
    callback=file_reference_callback,
    is_eager=False,
    help="Task description (use @path to read from file)",
)
@click.option(
    "--note",
    default=None,
    callback=file_reference_callback,
    is_eager=False,
    help="Add a note/comment to the task after creation (use @path to read from file)",
)
@click.option(
    "--done-when",
    callback=file_reference_callback,
    is_eager=False,
    help="Completion criteria (use @path to read from file)",
)
@click.option("--needs-linear", is_flag=True, help="Task expects Linear issue ref")
@click.option("--needs-pr", is_flag=True, help="Task expects PR ref")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def add(
    project,
    title_or_project,
    title_extra,
    title_opt,
    prefix,
    due,
    defer,
    priority,
    owner,
    tags,
    refs,
    parent,
    description,
    note,
    done_when,
    needs_linear,
    needs_pr,
    json_output,
):
    """Add a new task.

    \b
    Usage:
      bloon add "Fix the bug"                      # auto-detect project from cwd
      bloon add -p myproject "Fix the bug"          # explicit project via flag
      bloon add myproject "Fix the bug"             # project as first positional arg
      bloon add --title "Fix the bug" -p myproject  # fully explicit

    Project is auto-detected from cwd if not specified.
    """
    from bloon.config import get_project_from_cwd

    conn = get_db()

    # Resolve title from --title flag or positional args
    title = title_opt  # --title takes precedence if provided

    if title is not None:
        # --title was given; positional arg is project only
        if title_or_project and not project:
            if get_project(conn, title_or_project):
                project = title_or_project
            else:
                fail(
                    f"Error: '{title_or_project}' is not a known project.",
                    json_output=json_output,
                    hint='Use: bloon add -p PROJECT --title "TITLE"',
                )
    elif title_extra is not None:
        # Two positional args: first is project, second is title
        if get_project(conn, title_or_project):
            if not project:
                project = title_or_project
            title = title_extra
        else:
            fail(
                f"Error: '{title_or_project}' is not a known project.",
                json_output=json_output,
                hint='Use: bloon add -p PROJECT "TITLE" or bloon add "TITLE" -p PROJECT',
            )
    elif title_or_project is not None:
        title = title_or_project
    else:
        fail(
            "Error: No title provided.",
            json_output=json_output,
            hint='Use: bloon add "TITLE" or bloon add --title "TITLE"',
        )

    if not title or not title.strip():
        raise click.UsageError("Title cannot be empty or whitespace-only.")

    # Auto-detect project from cwd if not provided
    if not project:
        project = get_project_from_cwd()
        if not project:
            fail(
                "Error: No project specified and none detected from cwd.",
                json_output=json_output,
                hint="Use -p/--project to specify, or run from a "
                "directory with project-config.yaml.",
            )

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

    # Validate parent exists (resolve aliases from moved tasks)
    if parent:
        parent_task = get_task(conn, parent)
        if not parent_task:
            fail(f"Error: Parent task {parent} not found", json_output=json_output)
        if parent_task["id"] != parent:
            console.print(f"[yellow]Note:[/yellow] {parent} was moved to {parent_task['id']}")
            parent = parent_task["id"]
        # Auto-correct project to match parent
        if project != parent_task["project"]:
            console.print(
                f"[yellow]Note:[/yellow] Parent {parent_task['id']} is in "
                f"[green]{parent_task['project']}[/green], "
                f"creating task there instead of {project}"
            )
            project = parent_task["project"]
            ensure_project_exists(conn, project, prefix)

    # Reject whitespace-only done_when so the phase is not falsely advanced to
    # "defined" on empty completion criteria.
    if done_when is not None:
        done_when = normalize_done_when(done_when)
        if not done_when.strip():
            raise click.UsageError("--done-when cannot be empty/whitespace")

    # Auto-capture session info from environment
    session_id, session_source = detect_session_info()

    # Capture which session created this task (for history provenance)
    created_in_session = os.environ.get("CLAUDE_SESSION_ID")

    # Build expectations dict
    expectations = None
    if needs_linear or needs_pr:
        expectations = {}
        if needs_linear:
            expectations["needs_linear"] = True
        if needs_pr:
            expectations["needs_pr"] = True

    task = create_task_with_next_id(
        conn,
        title=title,
        project=project,
        priority=priority,
        due=due,
        defer=defer,
        owner=owner,
        tags=join_tags(parse_tag_values([tags])) if tags else None,
        parent_id=parent,
        description=description,
        done_when=done_when,
        session_id=session_id,
        session_source=session_source,
        created_in_session=created_in_session,
        expectations=expectations,
    )
    task_id = task["id"]

    # Add refs
    for ref_str in refs:
        ref_type, ref_value = parse_ref(ref_str)
        add_ref(conn, task_id, ref_type, ref_value)

    # Add note as a comment if provided
    if note:
        add_comment(conn, task_id, note)

    nudge = None
    if done_when or description:
        from bloon.cli.decompose_units import definition_nudge

        nudge = definition_nudge(
            conn,
            task_id,
            before=None,
            after={"done_when": done_when, "description": description},
        )

    if json_output:
        task_refs = get_refs(conn, task_id)
        task_dict = task_to_dict(task, task_refs)
        if note:
            task_dict["note"] = note
        if nudge:
            task_dict["decompose_nudge"] = nudge
        click.echo(json.dumps(task_dict, indent=2))
    else:
        console.print(
            f"Created [green]{task_id}[/green]: {escape(title)} [dim]\\[{escape(project)}][/dim]"
        )
        if nudge:
            console.print(
                f"[yellow]{escape(nudge['message'])}[/yellow]", highlight=False, soft_wrap=True
            )
        if parent:
            console.print(
                f"[dim]Tip: 'bloon decompose {parent}' coaches a work-unit plan"
                " for the parent's done_when.[/dim]"
            )


def _prepare_bulk_row(task_data, priority_type) -> dict:
    """Validate and normalise one bulk-add row. Raises ValueError on a bad row."""
    if not isinstance(task_data, dict):
        raise ValueError("not a valid object")
    title = task_data.get("title")
    if not title or not isinstance(title, str):
        raise ValueError("missing title")

    tags = task_data.get("tags")
    if isinstance(tags, (list, tuple)):
        if not all(isinstance(t, str) for t in tags):
            raise ValueError("tags must be strings")
        tags = join_tags(parse_tag_values(tags))
    elif tags is not None and not isinstance(tags, str):
        raise ValueError("tags must be a list of strings or a comma-separated string")
    elif isinstance(tags, str):
        tags = join_tags(parse_tag_values([tags]))

    priority = task_data.get("priority")
    if priority is not None:
        try:
            priority = priority_type.convert(priority, None, None)
        except click.ClickException as e:
            raise ValueError(e.format_message()) from e

    try:
        due = parse_date(task_data["due"]) if task_data.get("due") else None
        defer = parse_date(task_data["defer"]) if task_data.get("defer") else None
    except Exception as e:
        raise ValueError(f"invalid date: {e}") from e

    return {
        **task_data,
        "title": title,
        "tags": tags or None,
        "priority": priority,
        "due": due,
        "defer": defer,
    }


@main.command("bulk-add")
@click.option("-p", "--project", help="Project name (default: auto-detect from cwd)")
@click.option("--prefix", type=PROJECT_PREFIX, help="Project prefix (only used if project is new)")
@click.option("--json", "json_output", is_flag=True, help="Output created task IDs as JSON")
def bulk_add(project, prefix, json_output):
    """Add multiple tasks from stdin (JSON array).

    Project is auto-detected from cwd if not specified via -p/--project.

    Reads JSON from stdin with format:
    [{"title": "Task 1", "priority": 1}, {"title": "Task 2"}]

    Supported fields: title (required), priority, due, defer, owner, tags
    (array or comma string), parent, description, done_when

    Every row is validated first; if any row is invalid nothing is created
    and the command exits 1. A parent must be an existing task or one
    created earlier in the same array.
    """
    import yaml  # Support YAML as well

    from bloon.config import get_project_from_cwd

    conn = get_db()

    # Auto-detect project from cwd if not provided
    if not project:
        project = get_project_from_cwd()
        if not project:
            fail(
                "Error: No project specified and none detected from cwd.",
                hint="Use -p/--project to specify, or run from a directory "
                "with project-config.yaml.",
            )

    # Read from stdin
    stdin_data = sys.stdin.read().strip()
    if not stdin_data:
        fail("Error: No input provided on stdin")

    # Try to parse as JSON first, then YAML
    try:
        tasks_data = json.loads(stdin_data)
    except json.JSONDecodeError:
        try:
            tasks_data = yaml.safe_load(stdin_data)
        except Exception as e:
            fail(f"Error: Failed to parse input as JSON or YAML: {e}")

    if not isinstance(tasks_data, list):
        fail("Error: Input must be a JSON/YAML array of task objects")

    # Never let registration consume task data, even on a terminal.
    ensure_project_exists(conn, project, prefix, allow_prompt=False)

    # Validate every row before inserting anything, so a bad row cannot leave
    # earlier rows committed.
    from bloon.cli.common import PRIORITY

    prepared = []
    invalid = []
    for i, task_data in enumerate(tasks_data):
        try:
            prepared.append((i, _prepare_bulk_row(task_data, PRIORITY)))
        except ValueError as e:
            invalid.append((i, str(e)))

    if invalid:
        if json_output:
            output = {
                "created": [],
                "failed": [{"index": i, "reason": r} for i, r in invalid],
                "total_created": 0,
                "total_failed": len(invalid),
                "note": "no tasks were created",
            }
            click.echo(json.dumps(output, indent=2))
        else:
            console.print(f"[red]Invalid input, no tasks were created ({len(invalid)} bad):[/red]")
            for i, reason in invalid:
                console.print(f"  index {i}: {escape(reason)}")
        sys.exit(1)

    created_ids = []
    failed = []

    # One transaction for the whole batch: a parent that cannot be resolved
    # (it may be a task created earlier in this batch) rolls everything back.
    conn.execute("BEGIN IMMEDIATE")

    for i, task_data in prepared:
        title = task_data["title"]
        try:
            # Get fields with defaults
            priority = task_data["priority"]
            if priority is None:
                priority = get_default_priority()
            owner = task_data.get("owner", get_default_owner())
            due = task_data["due"]
            defer = task_data["defer"]
            tags = task_data["tags"]
            parent = task_data.get("parent")
            description = task_data.get("description")
            done_when = task_data.get("done_when")

            # Validate parent exists
            if parent:
                parent_task = get_task(conn, parent)
                if not parent_task:
                    failed.append((i, f"parent {parent} not found"))
                    continue

            # Auto-capture session info from environment
            session_id, session_source = detect_session_info()

            # Capture which session created this task (for history provenance)
            created_in_session = os.environ.get("CLAUDE_SESSION_ID")

            task = create_task_with_next_id(
                conn,
                title=title,
                project=project,
                priority=priority,
                due=due,
                defer=defer,
                owner=owner,
                tags=tags,
                parent_id=parent,
                description=description,
                done_when=done_when,
                session_id=session_id,
                session_source=session_source,
                created_in_session=created_in_session,
            )
            created_ids.append(task["id"])

        except Exception as e:
            failed.append((i, str(e)))

    if failed:
        conn.rollback()
        created_ids = []
    else:
        conn.commit()

    if json_output:
        output = {
            "created": created_ids,
            "failed": [{"index": i, "reason": r} for i, r in failed],
            "total_created": len(created_ids),
            "total_failed": len(failed),
        }
        if failed:
            output["note"] = "no tasks were created"
        click.echo(json.dumps(output, indent=2))
    else:
        if created_ids:
            console.print(f"[green]Created {len(created_ids)} tasks:[/green]")
            for task_id in created_ids:
                console.print(f"  {task_id}")

        if failed:
            console.print(f"[red]Invalid input, no tasks were created ({len(failed)} bad):[/red]")
            for i, reason in failed:
                console.print(f"  index {i}: {escape(reason)}")

    if failed:
        sys.exit(1)


@main.command("list")
@click.argument("project_arg", required=False, default=None)
@click.option("-p", "--project", help="Filter by project (default: auto-detect from cwd)")
@click.option("--global", "show_global", is_flag=True, help="Show all projects")
@click.option(
    "--status",
    type=click.Choice(["open", "in_progress", "done", "archived", "closed"], case_sensitive=False),
    callback=lambda ctx, param, value: value.lower() if value else value,
    help="Filter by status (open, in_progress, done, archived, closed)",
)
@click.option("--owner", help="Filter by owner")
@click.option("--priority", type=PRIORITY, help="Filter by priority (0-3, p1, high)")
@click.option(
    "--parent",
    "parent_filter",
    type=TASK_ID,
    help="Filter by parent task ID (direct children only)",
)
@click.option("--recursive", is_flag=True, help="Include all descendants (requires --parent)")
@click.option("--all", "show_all", is_flag=True, help="Include done/archived")
@click.option(
    "--include-parents",
    is_flag=True,
    help="Show parent tasks (hidden by default whenever a listed task is their child)",
)
@click.option("--session", help="Filter by session ID")
@click.option("--source", help="Filter by session source (claude, codex, gemini, etc.)")
@click.option("--has-attachments", is_flag=True, help="Only show tasks with attachments")
@click.option("--ref-type", help="Filter to tasks with refs of this type (e.g., pr, branch)")
@click.option("--no-ref-type", help="Filter to tasks WITHOUT refs of this type")
@click.option(
    "--tag",
    "--tags",
    "tags",
    multiple=True,
    help="Filter by tag (repeatable AND; comma-sep OK)",
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["table", "markdown", "md", "csv", "json"]),
    default=None,
    help="Output format (default: table)",
)
@click.option(
    "--json", "json_output", is_flag=True, help="Output as JSON (shorthand for --format json)"
)
@click.option("-q", "--quiet", "--ids-only", is_flag=True, help="Only show IDs")
@click.option("--count", is_flag=True, help="Only show count")
@click.option("--limit", type=int, default=0, help="Limit number of results (0=no limit)")
@click.option(
    "--phase",
    "phase_filter",
    type=click.Choice(["captured", "research", "defined", "decomposed", "in_progress", "done"]),
    help="Filter by lifecycle phase",
)
@click.option(
    "--sort",
    "sort_spec",
    default="newest",
    help="Sort by field[:direction]. Fields: priority, created, updated, due, title, id, status. "
    "Aliases: newest, oldest, recent. Direction: asc, desc. "
    "Default: newest (created:desc). Example: --sort priority or --sort due:asc",
)
def list_cmd(
    project_arg,
    project,
    show_global,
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
    ref_type,
    no_ref_type,
    tags,
    output_format,
    json_output,
    quiet,
    count,
    limit,
    phase_filter,
    sort_spec,
):
    """List tasks.

    By default, auto-detects project from cwd. Use --global to show all projects.

    A task that has children in the result is hidden so each piece of work
    appears once; pass --include-parents to show organizer tasks too, or use
    `bloon tree` to see a whole hierarchy.

    \b
    Use --has-attachments to show only tasks with attached files.
    Use --ref-type to filter by reference type (e.g., pr, branch).

    Output formats:
      table     Human-readable table (default)
      markdown  GitHub-flavored markdown with checkboxes
      md        Alias for markdown
      csv       Comma-separated values
      json      JSON array

    Sort options (default: newest first):
      --sort priority      By priority (P0 first)
      --sort created:desc  Newest first (default)
      --sort newest        Alias for created:desc (default)
      --sort due           By due date (soonest first)
      --sort status        By workflow state (open -> in_progress -> done)

    Ref type examples:
      --ref-type pr        Tasks with PR refs
      --ref-type branch    Tasks with branch refs
      --no-ref-type pr     Tasks WITHOUT PR refs
    """
    from bloon.config import get_project_from_cwd

    conn = get_db()

    # Resolve positional project arg
    resolved = _resolve_positional_project(conn, project_arg, project)
    if resolved:
        project = resolved

    # Auto-detect project from cwd unless --global or -p specified
    if not project and not show_global:
        project = get_project_from_cwd()

    # Validate --format and --json are mutually exclusive
    if output_format and json_output:
        fail("Error: --format and --json are mutually exclusive")

    # Handle --json as shorthand for --format json
    if json_output:
        output_format = "json"

    # Normalize format aliases
    if output_format == "md":
        output_format = "markdown"

    # Validate --recursive requires --parent
    if recursive and not parent_filter:
        fail("Error: --recursive requires --parent")

    # Validate parent exists if specified
    if parent_filter:
        parent_task = get_task(conn, parent_filter)
        if not parent_task:
            fail(f"Error: Parent task {parent_filter} not found")

    # Parse --sort option
    sort_field = None
    sort_direction = "asc"
    if sort_spec:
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
            fail(f"Error: Invalid sort field '{sort_field}'. Valid: {valid}")

        # Validate sort direction
        if sort_direction not in ("asc", "desc"):
            fail(f"Error: Invalid sort direction '{sort_direction}'. Use 'asc' or 'desc'")

    # Normalize tags: accept both repeated --tag flags and comma-separated values
    tag_list: list[str] | None = None
    if tags:
        normalized: list[str] = []
        for raw in tags:
            for part in raw.split(","):
                t = part.strip()
                if t and t not in normalized:
                    normalized.append(t)
        tag_list = normalized or None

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
        ref_type=ref_type,
        no_ref_type=no_ref_type,
        tags=tag_list,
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

    # Compute phases for filtering and output
    task_ids = [t["id"] for t in tasks]
    parents_with_children = get_tasks_with_children(conn, task_ids)
    task_phases = {
        t["id"]: infer_phase(t, has_subtasks=t["id"] in parents_with_children) for t in tasks
    }

    # Filter by phase if requested
    if phase_filter:
        tasks = [t for t in tasks if task_phases[t["id"]] == phase_filter]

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
        output = [task_to_dict(t, phase=task_phases.get(t["id"])) for t in tasks]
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

    show_claims = any(task.get("claimed_machine") for task in tasks)
    if show_claims:
        table.add_column("Claim", no_wrap=True, overflow="ellipsis")

    for task in tasks:
        table.add_row(
            escape(task["project"]),
            task["id"],
            escape(task["title"]),
            format_date(task["due"]),
            f"P{task['priority']}",
            escape(format_tags(task["tags"]) or "-"),
            *([escape(format_claim(task) or "-")] if show_claims else []),
        )

    console.print(table)


@main.command()
@click.argument("project_arg", required=False, default=None)
@click.option("-p", "--project", help="Filter by project (default: auto-detect from cwd)")
@click.option("--global", "show_global", is_flag=True, help="Show all projects")
@click.option("--owner", help="Filter by owner")
@click.option("--tags", "--tag", help="Filter by tags (comma-separated, matches any)")
@click.option("--due-within", help="Filter by due date (e.g., 7d, 2w)")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("-q", "--quiet", "--ids-only", is_flag=True, help="Only show IDs")
@click.option("--count", is_flag=True, help="Only show count")
@click.option("--limit", type=int, default=0, help="Limit number of results (0=no limit)")
@click.option("--all-worktrees", is_flag=True, help="Include tasks focused in other worktrees")
def ready(
    project_arg,
    project,
    show_global,
    owner,
    tags,
    due_within,
    json_output,
    quiet,
    count,
    limit,
    all_worktrees,
):
    """Show tasks ready to work on (unblocked, not deferred).

    By default, auto-detects project from cwd.
    Use --global to show all projects, or -p to specify one.
    Excludes tasks focused in other worktrees (use --all-worktrees to include).
    """
    from bloon.config import get_project_from_cwd

    conn = get_db()

    # Resolve positional project arg
    resolved = _resolve_positional_project(conn, project_arg, project)
    if resolved:
        project = resolved

    # Auto-detect project from cwd unless --global or -p specified
    if not project and not show_global:
        project = get_project_from_cwd()

    tag_list = tags.split(",") if tags else None
    due_days = parse_due_within(due_within) if due_within else None

    tasks = get_ready_tasks(
        conn,
        project=project,
        owner=owner,
        tags=tag_list,
        due_within_days=due_days,
    )

    # Filter out tasks focused in other worktrees (unless --all-worktrees)
    if not all_worktrees:
        try:
            from bloon.cli.status import get_tasks_focused_elsewhere

            focused_elsewhere = get_tasks_focused_elsewhere()
            if focused_elsewhere:
                tasks = [t for t in tasks if t["id"] not in focused_elsewhere]
        except Exception:
            pass  # Fail silently if worktree detection fails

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
            escape(task["project"]),
            task["id"],
            escape(task["title"]),
            format_date(task["due"]),
            escape(format_tags(task["tags"]) or "-"),
        )

    console.print(table)


@main.command()
@click.argument("project_arg", required=False, default=None)
@click.option("-p", "--project", help="Filter by project (default: auto-detect from cwd)")
@click.option("--global", "show_global", is_flag=True, help="Show all projects")
@click.option("--limit", type=int, default=5, help="Number of candidates to show (default: 5)")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def suggest(project_arg, project, show_global, limit, json_output):
    """Suggest next tasks to work on, ranked by relevance.

    Checks the work queue first, then falls back to ready tasks sorted by priority.
    Auto-detects project from cwd by default.

    \b
    Examples:
        bloon suggest                  # Top 5 candidates for current project
        bloon suggest --global         # Across all projects
        bloon suggest --limit 3        # Top 3 candidates
        bloon suggest --json           # JSON output for AI parsing
    """
    from bloon.config import get_project_from_cwd

    conn = get_db()

    # Resolve positional project arg
    resolved = _resolve_positional_project(conn, project_arg, project)
    if resolved:
        project = resolved

    # Validate: --global and -p are mutually exclusive
    if project and show_global:
        raise click.UsageError("Cannot combine --global with -p/--project")

    # Auto-detect project from cwd unless --global or -p specified
    if not project and not show_global:
        project = get_project_from_cwd()

    # Get focused-elsewhere set once for filtering
    focused_elsewhere = set()
    try:
        from bloon.cli.status import get_tasks_focused_elsewhere

        focused_elsewhere = get_tasks_focused_elsewhere() or set()
    except Exception:
        pass

    def _is_actionable(t):
        """Check if a task is actionable (not blocked, deferred, or focused elsewhere)."""
        if is_blocked_by_task(conn, t["id"]):
            return False
        if t.get("defer") and t["defer"] > datetime.now().strftime("%Y-%m-%d"):
            return False
        if t["id"] in focused_elsewhere:
            return False
        # Skip non-leaf tasks (have open children)
        children = get_subtasks(conn, t["id"])
        if any(c["status"] == "open" for c in children):
            return False
        return True

    candidates = []
    candidate_ids = set()

    # 1. Check queue first - queue items are highest priority
    queue_items = queue_list(conn, project=project)
    for item in queue_items:
        if item.get("status") != "open":
            continue

        task_id = item["task_id"]

        # For umbrella tasks, suggest first actionable subtask
        subtasks = get_subtasks(conn, task_id)
        open_subtasks = [s for s in subtasks if s["status"] == "open"]

        if open_subtasks:
            open_subtasks.sort(
                key=lambda s: (s["priority"], s["created_at"]),
            )
            # Find first actionable subtask
            candidate_task = None
            for st in open_subtasks:
                if _is_actionable(st):
                    candidate_task = st
                    break
            if candidate_task:
                reason = f"next in queue (subtask of {task_id})"
            else:
                continue  # No actionable subtask
        else:
            candidate_task = get_task(conn, task_id)
            reason = "next in queue"

        if candidate_task and _is_actionable(candidate_task):
            candidates.append({"task": candidate_task, "reason": reason})
            candidate_ids.add(candidate_task["id"])

        if len(candidates) >= limit:
            break

    # 2. Fill remaining slots with ready tasks by priority
    if len(candidates) < limit:
        ready = get_ready_tasks(conn, project=project)

        # Filter out tasks focused in other worktrees
        if focused_elsewhere:
            ready = [t for t in ready if t["id"] not in focused_elsewhere]

        for task in ready:
            if task["id"] in candidate_ids:
                continue

            if task["priority"] == 0:
                reason = "critical priority (P0)"
            elif task["priority"] == 1:
                reason = "high priority (P1)"
            elif task["priority"] == 2:
                reason = "medium priority (P2)"
            else:
                reason = "ready"

            candidates.append({"task": task, "reason": reason})
            candidate_ids.add(task["id"])

            if len(candidates) >= limit:
                break

    # Output
    if json_output:
        from bloon.staleness import is_stale as check_stale
        from bloon.staleness import staleness_label

        output = []
        for c in candidates:
            entry = task_to_dict(c["task"])
            entry["reason"] = c["reason"]
            priority = c["task"].get("priority", 2)
            updated = c["task"].get("updated_at")
            entry["stale"] = check_stale(updated, priority) if updated else False
            entry["staleness_threshold"] = staleness_label(priority)
            output.append(entry)
        click.echo(json.dumps(output, indent=2))
        return

    if not candidates:
        console.print("[dim]No task candidates found[/dim]")
        return

    # Split into queue items and other suggestions
    queue_candidates = [c for c in candidates if "queue" in c["reason"]]
    other_candidates = [c for c in candidates if "queue" not in c["reason"]]

    idx = 1
    if queue_candidates:
        console.print(f"[bold]Your work queue ({len(queue_candidates)}):[/bold]\n")
        for c in queue_candidates:
            t = c["task"]
            priority_label = f"P{t['priority']}"
            project_label = f" \\[{escape(t['project'])}]" if show_global else ""
            console.print(
                f"  {idx}. [bold]{t['id']}[/bold] {escape(t['title'])} "
                f"({priority_label}{project_label})"
            )
            console.print(f"     [dim]{escape(c['reason'])}[/dim]")
            idx += 1

    if other_candidates:
        if queue_candidates:
            console.print()
        header = "Other ready tasks" if queue_candidates else "Suggested next tasks"
        console.print(f"[bold]{header} ({len(other_candidates)}):[/bold]\n")
        for c in other_candidates:
            t = c["task"]
            priority_label = f"P{t['priority']}"
            project_label = f" \\[{escape(t['project'])}]" if show_global else ""
            console.print(
                f"  {idx}. [bold]{t['id']}[/bold] {escape(t['title'])} "
                f"({priority_label}{project_label})"
            )
            console.print(f"     [dim]{escape(c['reason'])}[/dim]")
            idx += 1

    # Hint when queue is empty
    if not queue_candidates:
        console.print()
        ids = " ".join(c["task"]["id"] for c in candidates[:3])
        console.print(f"[dim]Tip: Use `bloon queue set {ids}` to lock in a work sequence[/dim]")


@main.command()
@click.argument("project_arg", required=False, default=None)
@click.option("-p", "--project", help="Filter by project (default: auto-detect from cwd)")
@click.option("--global", "show_global", is_flag=True, help="Show all projects")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("-q", "--quiet", "--ids-only", is_flag=True, help="Only show IDs")
@click.option("--limit", type=int, default=0, help="Limit number of results (0=no limit)")
def blocked(project_arg, project, show_global, json_output, quiet, limit):
    """Show blocked tasks.

    By default, auto-detects project from cwd.
    Use --global to show all projects, or -p to specify one.
    """
    from bloon.config import get_project_from_cwd

    conn = get_db()

    # Resolve positional project arg
    resolved = _resolve_positional_project(conn, project_arg, project)
    if resolved:
        project = resolved

    # Auto-detect project from cwd unless --global or -p specified
    if not project and not show_global:
        project = get_project_from_cwd()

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
        blocker_strs = []

        # Blockers from blocked_by column (freeform strings or legacy task IDs)
        blockers = task["blocked_by"].split(",") if task["blocked_by"] else []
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

        # Blockers from task_links (structured blocks links)
        links = get_links(conn, task["id"])
        seen_ids = {b.strip() for b in blockers if is_valid_id(b.strip())}
        for link in links:
            if link["link_type"] == "blocks" and link["target_task_id"] == task["id"]:
                source_id = link["source_task_id"]
                if source_id in seen_ids:
                    continue  # already shown from blocked_by column
                blocker_task = get_task(conn, source_id)
                if blocker_task and blocker_task["status"] == "open":
                    blocker_strs.append(f"{source_id} ({blocker_task['title'][:20]})")

        table.add_row(
            escape(task["project"]),
            task["id"],
            escape(task["title"]),
            escape(", ".join(blocker_strs)),
        )

    console.print(table)


def _close_reason_text(task: dict, links: list[dict], task_id: str) -> str | None:
    """Describe why a done task was closed, or None for open or plainly completed tasks."""
    if task["status"] != "done":
        return None
    reason = task.get("state_reason")
    if reason == "not_planned":
        return "won't fix (not planned)"
    if reason == "duplicate":
        targets = [
            lk["target_task_id"]
            for lk in links
            if lk["link_type"] == "duplicates" and lk["source_task_id"] == task_id
        ]
        return f"duplicate of {', '.join(targets)}" if targets else "duplicate"
    return None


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
        fail(f"Task {task_id} not found", json_output=json_output)

    # Detect if we followed a redirect (requested ID differs from actual ID).
    # TASK_ID usually follows it while parsing and has already printed a note.
    requested = requested_task_id(task_id)
    noted = requested != task_id
    redirected = task["id"] != requested
    actual_id = task["id"]

    refs = get_refs(conn, actual_id)
    subtasks = get_subtasks(conn, actual_id)
    links = get_links(conn, actual_id)
    attachments = get_task_attachments(conn, actual_id, db_path)
    comments = get_comments(conn, actual_id)

    if json_output:
        phase = infer_phase(task, has_subtasks=len(subtasks) > 0)
        output = task_to_dict(task, refs, attachments, comments, phase=phase)
        output["subtasks"] = [task_to_dict(s) for s in subtasks]
        output["links"] = links
        # Add progress info
        done_count, total_count = get_subtask_progress(conn, actual_id)
        output["progress"] = {
            "done": done_count,
            "total": total_count,
            "percent": int(100 * done_count / total_count) if total_count > 0 else 0,
        }
        # Include alias info in JSON output
        aliases = get_task_aliases(conn, actual_id)
        if aliases:
            output["formerly"] = [a["old_id"] for a in aliases]
        if redirected:
            output["redirected_from"] = requested
        click.echo(json.dumps(output, indent=2))
        return

    if redirected and not noted:
        console.print(f"[yellow]({requested} redirected to {actual_id})[/yellow]")

    console.print(f"[bold]ID:[/bold]       {task['id']}")

    # Show former IDs if this task was moved or its project renamed
    aliases = get_task_aliases(conn, actual_id)
    if aliases:
        former_strs = [
            f"{a['old_id']} ({alias_reason(conn, a['old_id'], actual_id)} {a['moved_at'][:10]})"
            for a in aliases
        ]
        console.print(f"[bold]Formerly:[/bold] {', '.join(former_strs)}")

    console.print(f"[bold]Title:[/bold]    {escape(task['title'])}")
    console.print(f"[bold]Project:[/bold]  {escape(task['project'])}")
    console.print(f"[bold]Status:[/bold]   {task['status']}")
    close_reason = _close_reason_text(task, links, actual_id)
    if close_reason:
        console.print(f"[bold]Closed:[/bold]   {escape(close_reason)}")
    for key in CLAIM_FIELDS:
        if task.get(key):
            value = format_claim_time(task[key]) if key == "claimed_at" else task[key]
            line = Text()
            line.append(f"{key.replace('_', ' ').capitalize()}: ", style="bold")
            line.append(value)
            console.print(line)
    if task.get("started_at"):
        console.print(f"[bold]Started:[/bold]  {task['started_at'][:10]}")
    phase = infer_phase(task, has_subtasks=len(subtasks) > 0)
    console.print(f"[bold]Phase:[/bold]    {phase}")
    console.print(f"[bold]Priority:[/bold] P{task['priority']}")

    if task["due"]:
        console.print(f"[bold]Due:[/bold]      {format_date(task['due'])}")
    if task["defer"]:
        console.print(f"[bold]Defer:[/bold]    {format_date(task['defer'])}")
    if task["owner"]:
        console.print(f"[bold]Owner:[/bold]    {escape(task['owner'])}")
    if task["tags"]:
        console.print(f"[bold]Tags:[/bold]     {escape(format_tags(task['tags']))}")
    if task["blocked_by"]:
        console.print(Text(f"Blocked:  {_blocker_citations(conn, task['blocked_by'])}"))
    if task["parent_id"]:
        parent = get_task(conn, task["parent_id"])
        parent_name = parent["title"] if parent else task["parent_id"]
        console.print(f"[bold]Parent:[/bold]   {task['parent_id']} ({escape(parent_name)})")
    if task.get("done_when"):
        console.print(f"[bold]Done when:[/bold] {escape(task['done_when'])}")

    # Session provenance
    if task.get("session_id"):
        source = task.get("session_source", "unknown")
        console.print(
            f"[bold]Session:[/bold]  {escape(task['session_id'])} [dim]({escape(source)})[/dim]"
        )

    # Created in session (history provenance)
    if task.get("created_in_session"):
        console.print(f"[bold]Created in:[/bold] {escape(task['created_in_session'])}")

    # Check if task is focused in another worktree
    try:
        from bloon.cli.status import get_worktree_focus_info

        wt_focus_info = get_worktree_focus_info(conn)
        if actual_id in wt_focus_info:
            info = wt_focus_info[actual_id]
            wt_name = info["worktree_name"]
            time_ago = info["time_ago"]
            if info["stale"]:
                status_str = f"({time_ago} stale)"
            else:
                status_str = "(active)"
            console.print(
                f"\n[bold yellow]Focused in:[/bold yellow] {escape(wt_name)} {status_str}"
            )
    except Exception:
        pass  # Fail silently if worktree detection fails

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
                if source == actual_id:
                    blocks.append(target)
                else:
                    blocked_by.append(source)
            elif lt == "duplicates":
                if source == actual_id:
                    duplicates.append(target)
                else:
                    duplicated_by.append(source)
            elif lt == "relates_to":
                other = target if source == actual_id else source
                relates_to.append(other)
            elif lt == "spawned_from":
                if source == actual_id:
                    spawned_from.append(target)
                else:
                    spawned.append(source)

        for relationship, ids in (
            ("blocks", blocks),
            ("blocked by", blocked_by),
            ("duplicates", duplicates),
            ("duplicated by", duplicated_by),
            ("relates to", relates_to),
            ("spawned from", spawned_from),
            ("spawned", spawned),
        ):
            if ids:
                citations = ", ".join(_task_citation(conn, task_id) for task_id in ids)
                console.print(Text(f"  {relationship}: {citations}"))

    if attachments:
        console.print(f"\n[bold]Attachments ({len(attachments)}):[/bold]")
        for att in attachments:
            hash_prefix = att["hash"][:8]
            name = att.get("filename") or att.get("original_name") or "(unnamed)"
            label = f' "{att["label"]}"' if att.get("label") else ""
            size = format_size(att["size"])
            storage = att.get("storage", "unknown")
            status = att.get("status", "unknown")
            status_str = " [red](missing)[/red]" if status == "missing" else ""
            console.print(
                f"  \\[{hash_prefix}] {escape(name)}{escape(label)} ({size}, {storage}){status_str}"
            )

    if refs:
        console.print("\n[bold]References:[/bold]")
        for ref in refs:
            label = f" ({ref['label']})" if ref["label"] else ""
            description = f" ({ref['description']})" if ref.get("description") else ""
            console.print(
                f"  \\[{escape(ref['ref_type'])}] "
                + escape(f"{ref['ref_value']}{label}{description}")
            )

    if subtasks:
        # Get recursive progress (includes nested subtasks)
        # Use shared cache across all calls to avoid repeated traversals
        progress_cache: dict[str, tuple[int, int]] = {}
        done_count, total_count = get_subtask_progress(conn, actual_id, _cache=progress_cache)
        pct = int(100 * done_count / total_count) if total_count > 0 else 0
        progress_str = f"{done_count}/{total_count} complete ({pct}%)"
        console.print(f"\n[bold]Subtasks ({len(subtasks)}):[/bold] {progress_str}")
        for s in subtasks:
            marker = r"\[x]" if s["status"] == "done" else r"\[ ]"
            # Show nested indicator if subtask has children (cache already populated)
            nested_done, nested_total = get_subtask_progress(conn, s["id"], _cache=progress_cache)
            nested_str = f" \\[{nested_done}/{nested_total}]" if nested_total > 0 else ""
            console.print(f"  {marker} {s['id']}  {escape(s['title'])}{nested_str}")

    if task["description"]:
        console.print(f"\n[bold]Description:[/bold]\n{escape(task['description'])}")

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
            console.print(f"  [dim]\\[{created}][/dim] {escape(body)}")

        if not full and comment_count > 3:
            hidden = comment_count - 3
            console.print(f"  [dim]... and {hidden} more (use --full to see all)[/dim]")


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option("--title", help="New title")
@click.option(
    "--status",
    type=click.Choice(["open", "in_progress", "done", "archived", "closed"], case_sensitive=False),
    help="New status (open, in_progress, done, archived, closed)",
)
@click.option("--due", help="New due date")
@click.option("--defer", help="New defer date")
@click.option("--priority", type=PRIORITY, help="New priority (0-3, p1, high)")
@click.option("--owner", help="New owner")
@click.option(
    "--add-tag",
    "add_tags",
    multiple=True,
    help="Add tag(s); comma list or repeat the flag",
)
@click.option(
    "--rm-tag",
    "--remove-tag",
    "rm_tags",
    multiple=True,
    help="Remove tag(s); comma list or repeat the flag",
)
@click.option(
    "--replace-tags",
    multiple=True,
    help="Replace ALL tags with this list ('' clears them)",
)
@click.option(
    "--tags",
    "--tag",
    "tags",
    multiple=True,
    help="Add tags; refused if it would drop a current tag (see --replace-tags)",
)
@click.option(
    "--description",
    "--desc",
    callback=file_reference_callback,
    is_eager=False,
    help="Replace task description (use @path to read from file)",
)
@click.option(
    "--note",
    hidden=True,
    expose_value=False,
    callback=_note_not_an_option,
    is_eager=True,
)
@click.option(
    "--done-when",
    callback=file_reference_callback,
    is_eager=False,
    help="Replace completion criteria (use @path to read from file)",
)
@click.option("--parent", type=TASK_ID, help="Set parent task (use empty string to remove)")
@click.option("--needs-linear", is_flag=True, help="Task expects Linear issue ref")
@click.option("--needs-pr", is_flag=True, help="Task expects PR ref")
@click.option("--no-needs-linear", is_flag=True, help="Clear Linear expectation")
@click.option("--no-needs-pr", is_flag=True, help="Clear PR expectation")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def edit(
    task_id,
    title,
    status,
    due,
    defer,
    priority,
    owner,
    add_tags,
    rm_tags,
    replace_tags,
    tags,
    description,
    done_when,
    parent,
    needs_linear,
    needs_pr,
    no_needs_linear,
    no_needs_pr,
    json_output,
):
    """Edit a task and print a before -> after diff of every changed field.

    \b
    Tags:
        --add-tag a,b      add tags (repeatable); the normal way to tag
        --rm-tag a         remove tags (repeatable)
        --replace-tags a   overwrite the whole tag set ('' clears it)
        --tags a           add-only: refused if it would drop a current tag

    --title, --description, --done-when, --parent, --owner and the other
    value flags replace that one field. Every change is recorded on this
    machine: `bloon history <id>` lists it and
    `bloon revert <id> --field <name>` restores the earlier value.

    \b
    Examples:
        bloon edit bl-12 --add-tag release-1.2
        bloon edit bl-12 --rm-tag stale --add-tag triaged
        bloon edit bl-12 --done-when @/tmp/criteria.md
        bloon edit bl-12 --replace-tags cli,ux
    """
    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        fail(f"Task {task_id} not found", json_output=json_output)
    task_id = task["id"]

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
    if description:
        updates["description"] = description
    if done_when:
        normalized_done_when = normalize_done_when(done_when)
        if not normalized_done_when.strip():
            # Input normalized to empty (e.g. was pure hook frontmatter).
            # Preserve the existing ``if done_when:`` skip behavior by
            # not updating the field rather than silently clearing it.
            pass
        elif not _has_accepted_done_when_lines(normalized_done_when):
            fail(
                "Error: done_when must be bullet-formatted.\n"
                "Accepted line prefixes:\n"
                "  - <criterion>       (dash bullet)\n"
                "  * <criterion>       (asterisk bullet)\n"
                "  1. <criterion>      (numbered)\n"
                "  1) <criterion>      (numbered, paren style)\n"
                "  - [ ] <criterion>   (checkbox bullet)\n"
                "  - [x] <criterion>   (checkbox bullet, checked)\n"
                "Prose or single-line input won't decompose correctly; "
                "rewrite as a bullet list.",
                json_output=json_output,
            )
        else:
            updates["done_when"] = normalized_done_when

    # Handle parent (reparenting)
    if parent is not None:
        if parent == "":
            # Remove parent (make top-level)
            updates["parent_id"] = None
        else:
            error = parent_error(conn, task_id, parent)
            if error:
                fail(error, json_output=json_output)
            updates["parent_id"] = get_task(conn, parent)["id"]

    # Handle tags. Only --replace-tags may drop a tag the caller did not name:
    # a bare --tags reads as "add" to most agents, and used to wipe tag sets.
    if replace_tags and (tags or add_tags or rm_tags):
        fail(
            "--replace-tags sets the whole tag set; do not combine it with "
            "--tags, --add-tag or --rm-tag",
            json_output=json_output,
        )
    current_tags = split_tags(task["tags"])
    missing_rm: list[str] = []
    if replace_tags:
        updates["tags"] = join_tags(parse_tag_values(replace_tags))
    elif tags or add_tags or rm_tags:
        new_tags = list(current_tags)
        if tags:
            requested = parse_tag_values(tags)
            dropped = [t for t in current_tags if t not in requested]
            if dropped:
                add_cmd, replace_cmd = tag_guard_hint(task_id, current_tags, requested)
                fail(
                    f"Refusing to replace tags on {task_id}: --tags would drop "
                    f"{', '.join(dropped)}.\n"
                    f"  To add tags:          {add_cmd}\n"
                    f"  To replace all tags:  {replace_cmd}",
                    json_output=json_output,
                    extra={
                        "would_drop": dropped,
                        "current_tags": current_tags,
                        "add_command": add_cmd,
                        "replace_command": replace_cmd,
                    },
                )
            new_tags += [t for t in requested if t not in new_tags]
        new_tags += [t for t in parse_tag_values(add_tags) if t not in new_tags]
        for tag in parse_tag_values(rm_tags):
            if tag in new_tags:
                new_tags.remove(tag)
            else:
                missing_rm.append(tag)
        updates["tags"] = join_tags(new_tags)

    # Handle expectations (stored as JSON on the task row, so they share the
    # same update, diff and history path as every other field).
    if needs_linear or needs_pr or no_needs_linear or no_needs_pr:
        current_expectations = get_expectations(conn, task_id) or {}
        if needs_linear:
            current_expectations["needs_linear"] = True
        if needs_pr:
            current_expectations["needs_pr"] = True
        if no_needs_linear:
            current_expectations.pop("needs_linear", None)
        if no_needs_pr:
            current_expectations.pop("needs_pr", None)
        updates["expectations"] = json.dumps(current_expectations) if current_expectations else None

    if not updates:
        if json_output:
            doc = task_to_dict(task)
            doc["changes"] = {}
            click.echo(json.dumps(doc, indent=2))
        else:
            console.print("[yellow]No changes specified[/yellow]")
        return

    # Skip fields already at the requested value, so a no-op edit does not
    # bump updated_at and push an unchanged row through sync.
    updates = {
        k: v
        for k, v in updates.items()
        if not (task.get(k) == v or (task.get(k) in (None, "") and v in (None, "")))
    }

    if updates:
        updated = update_task(conn, task_id, history_meta=edit_history_meta("edit"), **updates)
    else:
        updated = task
    changes = compute_changes(task, updated)

    nudge = None
    if "done_when" in updates or "description" in updates:
        from bloon.cli.decompose_units import definition_nudge

        nudge = definition_nudge(
            conn,
            updated["id"],
            before={"done_when": task.get("done_when"), "description": task.get("description")},
            after={
                "done_when": updated.get("done_when"),
                "description": updated.get("description"),
            },
        )

    if json_output:
        doc = task_to_dict(updated)
        doc["changes"] = changes
        if missing_rm:
            doc["tags_not_present"] = missing_rm
        if nudge:
            doc["decompose_nudge"] = nudge
        click.echo(json.dumps(doc, indent=2))
    else:
        if missing_rm:
            console.print(
                f"[yellow]Not tagged on {task_id}: {', '.join(missing_rm)}[/yellow]",
                highlight=False,
            )
        print_changes(task_id, changes)
        if nudge:
            console.print(
                f"[yellow]{escape(nudge['message'])}[/yellow]", highlight=False, soft_wrap=True
            )


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.argument("target_project", required=False)
@click.option(
    "-p", "--project", "project_opt", help="Target project (same as the positional PROJECT)"
)
@click.option("--json", "json_output", is_flag=True, help="Output result as JSON")
@click.option("--force", is_flag=True, help="Move child task without its parent")
@click.option("--yes", "-y", is_flag=True, help="Skip cascade confirmation")
def move(task_id, target_project, project_opt, json_output, force, yes):
    """Move a task to a different project.

    Usage: bloon move TASK_ID PROJECT   (or: bloon move TASK_ID -p PROJECT)

    The task ID will change to match the target project's prefix.
    All subtasks are moved recursively along with their parent.

    If the task is a child of another task, bloon will suggest moving
    the parent instead. Use --force to move just this task.

    If the task has subtasks, bloon will confirm before moving all of them.
    Use --yes to skip confirmation.
    """
    if project_opt and target_project and project_opt != target_project:
        raise click.UsageError(
            f"Conflicting target projects: '{target_project}' and -p '{project_opt}'."
        )
    target_project = target_project or project_opt
    if not target_project:
        raise click.UsageError("Missing target project: bloon move TASK_ID PROJECT")

    conn = get_db()

    # Verify source task exists
    task = get_task(conn, task_id)
    if not task:
        fail(f"Task {task_id} not found")

    # Verify target project exists
    target = get_project(conn, target_project)
    if not target:
        fail(
            f"Project '{target_project}' not found",
            hint="Use 'bloon project list' to see available projects",
        )

    # Check 1: Is this a child task?
    if task["parent_id"] and not force:
        parent = get_task(conn, task["parent_id"])
        if parent and parent["project"] != target_project:
            fail(
                f"{task_id} is a child of {parent['id']} ({parent['title']}).",
                hint=f"Move the parent tree instead: bloon move {parent['id']} {target_project}\n"
                "Or use --force to move just this task (and its descendants).",
            )

    # Check 2: Does this task have subtasks?
    subtasks = get_subtasks(conn, task["id"])
    if subtasks and not json_output and not yes:
        console.print(
            f"[yellow]{task_id}[/yellow] has {len(subtasks)} subtask(s) that will also move:"
        )
        for st in subtasks:
            console.print(f"  {st['id']}: {escape(st['title'])}")
        if not confirm_or_fail(f"Move all {len(subtasks) + 1} tasks to {target_project}?", "--yes"):
            return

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
@click.option("--note", help="Completion note (added as a comment)")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("--dry-run", is_flag=True, help="Show what would happen without doing it")
@click.option("--no-git", is_flag=True, help="Disable git context capture")
@click.option("--wontfix", is_flag=True, help="Mark as closed (won't fix)")
@click.option("--duplicate-of", help="Mark as duplicate of another task")
@click.option(
    "--force",
    is_flag=True,
    help="Close even if the task still has open child tasks",
)
@click.option(
    "--operator",
    is_flag=True,
    help="The operator closes a gate unit (tag 'gate'); agents must not pass this",
)
def done(task_ids, note, json_output, dry_run, no_git, wontfix, duplicate_of, force, operator):
    """Mark one or more tasks as done.

    Use --wontfix or --duplicate-of X to record why a task is closed without
    being completed (the two are mutually exclusive). A task that is already
    done is left untouched (completed_at is never rewritten).

    A gate unit (a decompose work unit tagged 'gate', such as an operator
    approval) is closed only by the operator, with --operator.
    """
    conn = get_db()

    if wontfix and duplicate_of:
        raise click.UsageError("--wontfix and --duplicate-of are mutually exclusive.")

    # De-duplicate IDs (after alias resolution), preserving order.
    unique_ids = []
    seen = set()
    for tid in task_ids:
        resolved = get_task(conn, tid)
        key = resolved["id"] if resolved else tid
        if key not in seen:
            seen.add(key)
            unique_ids.append(tid)
    task_ids = tuple(unique_ids)

    if duplicate_of:
        dup_target = get_task(conn, duplicate_of)
        dup_key = dup_target["id"] if dup_target else duplicate_of
        if dup_key in seen:
            raise click.UsageError(f"A task cannot be a duplicate of itself ({duplicate_of}).")

    # Capture git context once for all tasks
    git_context = None if no_git else get_git_context()

    succeeded = []
    failed = []
    # Collect per-task JSON payloads so multi-ID --json emits one aggregated
    # document instead of several concatenated ones.
    json_results = []

    for task_id in task_ids:
        task = get_task(conn, task_id)
        if not task:
            failed.append((task_id, "not found"))
            continue

        if task["status"] in ("done", "closed"):
            if json_output:
                payload = task_to_dict(task)
                payload["already_done"] = True
                json_results.append(payload)
            else:
                console.print(
                    f"[yellow]{task_id} is already {task['status']}[/yellow]; nothing changed."
                )
            succeeded.append(task_id)
            continue

        # Gate units hold back the work after them until the operator decides.
        # An agent finishing its own work must not be able to close one.
        if "gate" in {t.lower() for t in split_tags(task.get("tags"))} and not operator:
            failed.append(
                (
                    task_id,
                    "is a gate unit: only the operator closes it "
                    f"(the operator runs: bloon done {task['id']} --operator)",
                )
            )
            continue

        # Warn (do not silently succeed) when closing a parent that still has
        # non-terminal children; closing an organizer over open work is usually
        # a mistake. --force suppresses the warning.
        open_children = []
        if not force:
            open_children = [
                c
                for c in get_subtasks(conn, task_id)
                if c["status"] not in ("done", "archived", "closed")
            ]
            if open_children and not dry_run and not json_output:
                child_ids = ", ".join(c["id"] for c in open_children)
                error_console.print(
                    f"[yellow]Warning:[/yellow] {task_id} still has "
                    f"{len(open_children)} open child task(s): {child_ids}. "
                    "Closing the parent anyway (pass --force to silence)."
                )

        if dry_run:
            if json_output:
                json_results.append({"id": task_id, "title": task["title"], "would_complete": True})
            else:
                console.print(
                    f"Would mark [green]{task_id}[/green] as done: {escape(task['title'])}"
                )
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

        with conn:
            conn.execute("BEGIN IMMEDIATE")
            # Handle duplicate link
            if duplicate_of:
                dup_task = get_task(conn, duplicate_of)
                if not dup_task:
                    failed.append((task_id, f"duplicate target {duplicate_of} not found"))
                    continue
                try:
                    add_link(conn, task_id, "duplicates", duplicate_of, commit=False)
                except Exception:
                    pass  # Link may already exist

            # Add completion note as a comment
            if note:
                add_comment(conn, task_id, note, commit=False)

            updated = update_task(conn, task_id, commit=False, **updates)

            # Emit single closed activity with metadata (replaces dual add_event + add_work_log)
            event_metadata = {"reason": updates["state_reason"]}
            if git_context:
                event_metadata["commit"] = git_context["commit"]
                event_metadata["branch"] = git_context["branch"]
            if duplicate_of:
                event_metadata["duplicate_of"] = duplicate_of

            # Get session context if available
            session_id = os.environ.get("CLAUDE_SESSION_ID")
            if session_id and not get_session(conn, session_id):
                session_id = None

            add_activity(
                conn,
                task_id,
                "closed",
                session_id=session_id,
                metadata=event_metadata,
                note=note or "Task completed",
            )
            # Auto-advance focus if this task was the current focus
            # Depth-aware: leaf (2+) auto-advances, subissue (1) presents
            # candidate, top-level (0) always clears.
            focus_change = None
            current_focus = focused_task_id(conn)
            if current_focus == task_id:
                # Remove from queue if present (always clean up)
                queue_remove(conn, task_id, commit=False)

                depth = get_task_depth(conn, task_id)

                if depth >= 2:
                    # LEAF EXECUTION STEP: auto-advance silently (existing behavior)
                    candidate = _find_advance_candidate(conn, task, None)

                    if candidate:
                        advance_task = get_task(conn, candidate["id"])
                        if advance_task:
                            set_focus_for_cwd(conn, candidate["id"], commit=False)

                            focus_change = {
                                "advanced_to": candidate["id"],
                                "source": candidate["source"],
                                "depth_class": "leaf",
                            }
                            if not json_output:
                                src = f" ({candidate['source']})"
                                console.print(
                                    f"  Focus advanced to {candidate['id']}:"
                                    f" {escape(advance_task['title'])}{escape(src)}"
                                )

                    if not focus_change:
                        # No candidate found at depth 2+, clear focus
                        _clear_focus_interactive(conn, task_id)
                        focus_change = {
                            "cleared": True,
                            "suggest": True,
                            "depth_class": "leaf",
                        }
                        if not json_output:
                            console.print(
                                "  Focus cleared (run [bold]bloon suggest[/bold]"
                                " for next task candidates)"
                            )

                elif depth == 1:
                    # SUBSTANTIAL SUBISSUE: output candidate, don't auto-set
                    candidate = _find_advance_candidate(conn, task, None)

                    if candidate:
                        # Clear focus on completed task, but don't set new focus
                        clear_focus_for_cwd(conn, commit=False)
                        focus_change = {
                            "candidate": candidate["id"],
                            "candidate_title": candidate["title"],
                            "candidate_source": candidate["source"],
                            "depth_class": "subissue",
                            "action": "confirm_before_advance",
                        }
                        if not json_output:
                            src = f" ({candidate['source']})"
                            console.print(
                                f"  Next candidate: {candidate['id']} - "
                                f"{escape(candidate['title'])}{escape(src)}"
                            )
                            console.print(
                                f"  Confirm with: [bold]bloon focus {candidate['id']}[/bold]"
                            )
                    else:
                        # No candidate at depth 1, clear focus
                        _clear_focus_interactive(conn, task_id)
                        focus_change = {
                            "cleared": True,
                            "suggest": True,
                            "depth_class": "subissue",
                        }
                        if not json_output:
                            console.print("  Subissue completed. Focus cleared.")
                            console.print(
                                "  Run [bold]bloon suggest[/bold] for next task candidates."
                            )

                else:
                    # TOP-LEVEL TASK (depth 0): always clear focus
                    _clear_focus_interactive(conn, task_id)
                    focus_change = {
                        "cleared": True,
                        "suggest": True,
                        "depth_class": "top_level",
                    }
                    if not json_output:
                        console.print("  Top-level task completed. Focus cleared.")
                        console.print("  Run [bold]bloon suggest[/bold] for next task candidates.")

        if current_focus == task_id:
            refresh_focus_cache(conn, focus_root())
            try:
                from bloon.focus_inference import log_focus_transition

                transition_target = focus_change.get("advanced_to") or focus_change.get("candidate")
                transition_source = (
                    f"auto_advance_{focus_change['source']}"
                    if focus_change.get("advanced_to")
                    else "candidate_presented"
                    if focus_change.get("candidate")
                    else "interactive_clear"
                )
                log_focus_transition(task_id, transition_target, source=transition_source)
            except ImportError:
                pass
            next_focus = focus_change.get("advanced_to")
            next_task = get_task(conn, next_focus) if next_focus else None
            update_session_state(
                focus={
                    "issue": next_focus,
                    "title": next_task["title"],
                    "started_at": datetime.now().isoformat(),
                }
                if next_task
                else None,
                alignment="unknown",
                last_focus_change=datetime.now().isoformat(),
            )

        # When this was the last open child, the parent is ready to close.
        ready_parent = None
        parent_id = task.get("parent_id")
        if parent_id and not dry_run:
            parent = get_task(conn, parent_id)
            if parent and parent["status"] not in ("done", "archived", "closed"):
                siblings = get_subtasks(conn, parent_id)
                if all(c["status"] in ("done", "archived", "closed") for c in siblings):
                    ready_parent = parent_id

        if json_output:
            output = task_to_dict(updated)
            if ready_parent:
                output["parent_ready_to_close"] = ready_parent
            if git_context:
                output["git_context"] = git_context
            if focus_change:
                if "advanced_to" in focus_change:
                    output["focus_advanced_to"] = focus_change["advanced_to"]
                    if focus_change.get("source"):
                        output["focus_source"] = focus_change["source"]
                    if focus_change.get("depth_class"):
                        output["depth_class"] = focus_change["depth_class"]
                elif "action" in focus_change:
                    output["focus_action"] = focus_change["action"]
                    output["depth_class"] = focus_change["depth_class"]
                    output["candidate"] = {
                        "id": focus_change["candidate"],
                        "title": focus_change["candidate_title"],
                        "source": focus_change["candidate_source"],
                    }
                elif "cleared" in focus_change:
                    output["focus_cleared"] = True
                    if focus_change.get("suggest"):
                        output["suggest_next"] = True
                    if focus_change.get("depth_class"):
                        output["depth_class"] = focus_change["depth_class"]
            json_results.append(output)
        else:
            console.print(f"Completed [green]{task_id}[/green]: {escape(task['title'])}")
            if git_context:
                console.print(
                    f"  Commit: {git_context['commit']} ({escape(git_context['branch'])})"
                )
            if note:
                console.print(f'  Added comment: "{escape(note)}"')
            if duplicate_of:
                console.print(f"  Duplicate of: {duplicate_of}")

            # Show updated roadmap if task has parent
            if task.get("parent_id"):
                console.print()
                console.print("[dim]Updated roadmap:[/dim]")
                # Find root of hierarchy (visited set terminates on a cycle)
                current = task
                seen = {current["id"]}
                while current and current.get("parent_id"):
                    next_id = current["parent_id"]
                    if next_id in seen:
                        break
                    seen.add(next_id)
                    current = get_task(conn, next_id)
                root_id = current["id"] if current else task["parent_id"]

                display_tree_from(conn, root_id, highlight=task_id)

            if ready_parent:
                console.print(
                    f"\n[green]All subtasks of {ready_parent} are done.[/green] "
                    f"Close it with: [bold]bloon done {ready_parent}[/bold]"
                )

        succeeded.append(task_id)

    if json_output:
        # Single-ID keeps the flat task document (stable for existing AI
        # consumers). A lone failure routes through the shared helper so the
        # error lands on stderr as JSON, never on stdout.
        if len(task_ids) == 1:
            if failed:
                task_id, reason = failed[0]
                fail(
                    f"Task {task_id} {reason}",
                    json_output=True,
                    extra={"task_id": task_id},
                )
            click.echo(json.dumps(json_results[0], indent=2))
            return
        # Multi-ID emits ONE aggregated document instead of several
        # concatenated docs, and exits nonzero on any failure.
        aggregate = {
            "completed": json_results,
            "failed": [{"task_id": task_id, "error": reason} for task_id, reason in failed],
        }
        click.echo(json.dumps(aggregate, indent=2))
        if failed:
            sys.exit(1)
        return

    # Report failures to stderr so stdout stays clean.
    for task_id, reason in failed:
        error_console.print(f"[red]Failed {task_id}: {escape(str(reason))}[/red]")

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
        fail(f"Task {task_id} not found")

    update_task(conn, task_id, status="open", completed_at=None)
    console.print(f"Reopened [green]{task_id}[/green]")


@main.command()
@click.argument("task_id", type=TASK_ID)
def archive(task_id):
    """Archive a task (hide from normal queries)."""
    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        fail(f"Task {task_id} not found")

    update_task(conn, task_id, status="archived")
    console.print(f"Archived [green]{task_id}[/green]")


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option(
    "--force",
    "--yes",
    "-y",
    "force",
    is_flag=True,
    help="Skip confirmation (never implies --recursive)",
)
@click.option(
    "--recursive",
    "-r",
    is_flag=True,
    help="Also delete all descendant subtasks (required if the task has any)",
)
@click.option("--dry-run", is_flag=True, help="Show what would happen without doing it")
def delete(task_id, force, recursive, dry_run):
    """Delete a task permanently.

    A task with subtasks is refused unless --recursive is given; the error
    lists every descendant that would be removed.
    """
    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        fail(f"Task {task_id} not found")

    descendants = list_descendants(conn, task["id"])

    if descendants and not recursive:
        lines = "\n".join(f"  {d['id']}: {d['title']}" for d in descendants)
        raise click.ClickException(
            f"{task_id} has {len(descendants)} descendant task(s) that would also be "
            f"deleted:\n{lines}\nPass --recursive to delete them as well."
        )

    if dry_run:
        console.print(
            f"Would delete [red]{task_id}[/red]: {escape(task['title'])}", highlight=False
        )
        for d in descendants:
            console.print(
                f"Would delete [red]{d['id']}[/red]: {escape(d['title'])}", highlight=False
            )
        return

    if not force:
        listing = "".join(f"\n  {d['id']}: {d['title']}" for d in descendants)
        prompt = f"Delete task {task_id}: {task['title']}?"
        if descendants:
            prompt = (
                f"Delete task {task_id}: {task['title']} and {len(descendants)} "
                f"descendant(s)?{listing}\nProceed"
            )
        if not confirm_or_fail(prompt, "--force"):
            return

    delete_task(conn, task_id)
    console.print(f"Deleted [red]{task_id}[/red]")
    for d in descendants:
        console.print(f"Deleted [red]{d['id']}[/red]", highlight=False)


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option("--by", required=True, help="Blocker (task ID or string)")
def block(task_id, by):
    """Block a task by another task or external dependency.

    If --by resolves to an existing task, creates a task_links 'blocks' entry
    (auto-resolves when blocker completes). Otherwise stores as a freeform
    string in blocked_by.
    """
    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        fail(f"Task {task_id} not found")

    by_norm = by.strip()
    if not by_norm:
        raise click.UsageError("--by cannot be empty/whitespace")

    # Check if blocker is an existing task
    blocker_task = get_task(conn, by_norm)
    if blocker_task and blocker_task["id"] != by_norm:
        console.print(f"[yellow]Note:[/yellow] {by_norm} resolved to {blocker_task['id']}")
        by_norm = blocker_task["id"]

    # Error on task-like IDs that don't exist. A task-like ID is one whose shape
    # matches a registered project prefix (e.g. pd-7), so freeform external
    # blockers ("waiting on vendor", "release-2") stay freeform.
    prefixes = {p["prefix"] for p in list_projects(conn)}
    if is_valid_id(by_norm, prefixes) and not blocker_task:
        raise click.UsageError(
            f"--by {by_norm} looks like a task ID, but no such task exists. "
            "If this is an external blocker, use a descriptive string."
        )

    if blocker_task:
        # Reject a self-block and any block that would close a dependency cycle.
        if by_norm == task_id:
            raise click.UsageError(f"--by {by_norm} cannot block itself.")
        if blocks_path_exists(conn, task_id, by_norm):
            raise click.UsageError(
                f"Blocking {task_id} by {by_norm} would create a cycle "
                f"({task_id} already blocks {by_norm}, directly or transitively)."
            )

        # Task-to-task blocking via task_links (auto-resolves when blocker completes)
        try:
            add_link(conn, by_norm, "blocks", task_id)
            console.print(f"[green]{task_id}[/green] blocked by [yellow]{by_norm}[/yellow]")
            console.print(
                f"[dim]Using task_links (auto-resolves when {by_norm} is completed).[/dim]"
            )
        except sqlite3.IntegrityError as e:
            if "UNIQUE constraint failed" in str(e):
                console.print(f"[yellow]{task_id} is already blocked by {by_norm}[/yellow]")
            else:
                fail(f"Error: {e}")
        except Exception as e:
            fail(f"Error: {e}")
    else:
        # Freeform blocker (external dependency) in blocked_by column
        if "," in by_norm:
            raise click.UsageError(
                "Freeform blockers cannot contain commas (blocked_by is comma-separated)."
            )
        current = [b.strip() for b in task["blocked_by"].split(",")] if task["blocked_by"] else []
        if by_norm not in current:
            current.append(by_norm)
        update_task(conn, task_id, blocked_by=",".join(current))
        console.print(f"[green]{task_id}[/green] blocked by [yellow]{by_norm}[/yellow]")


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option("--from", "from_blocker", help="Blocker to remove (task ID or freeform text)")
@click.option("--all", "remove_all", is_flag=True, help="Remove every blocker from the task")
def unblock(task_id, from_blocker, remove_all):
    """Remove a blocker from a task.

    Give --from BLOCKER to remove one, or --all to clear them all. With
    neither, the current blockers are listed.
    """
    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        fail(f"Task {task_id} not found")

    if from_blocker is not None and remove_all:
        raise click.UsageError("--from and --all cannot be used together.")

    if remove_all:
        count = 0
        for lk in get_links(conn, task["id"]):
            if lk["link_type"] == "blocks" and lk["target_task_id"] == task["id"]:
                if remove_link(conn, lk["source_task_id"], "blocks", task["id"]):
                    count += 1
        if task["blocked_by"]:
            count += len([b for b in task["blocked_by"].split(",") if b.strip()])
            update_task(conn, task["id"], blocked_by=None)
        if count:
            console.print(f"[green]{task_id}[/green] unblocked from {count} blocker(s)")
        else:
            console.print(f"[yellow]{task_id} has no blockers[/yellow]")
        return

    if from_blocker is None:
        blockers = [
            lk["source_task_id"]
            for lk in get_links(conn, task["id"])
            if lk["link_type"] == "blocks" and lk["target_task_id"] == task["id"]
        ]
        blockers += [b.strip() for b in (task["blocked_by"] or "").split(",") if b.strip()]
        if not blockers:
            console.print(f"[yellow]{task_id} has no blockers[/yellow]")
            return
        lines = "\n".join(f"  {b}" for b in blockers)
        raise click.UsageError(
            f"Say which blocker to remove. {task_id} is blocked by:\n{lines}\n"
            f"Use 'bloon unblock {task_id} --from <blocker>' or "
            f"'bloon unblock {task_id} --all'."
        )

    from_norm = from_blocker.strip()
    if not from_norm:
        raise click.UsageError("--from cannot be empty/whitespace")

    # Resolve aliases for task-to-task unblock
    blocker_task = get_task(conn, from_norm)
    blocker_id = blocker_task["id"] if blocker_task else from_norm

    removed_any = False

    # Try task_links first (task-to-task blocking)
    removed_link = remove_link(conn, blocker_id, "blocks", task_id)
    if removed_link:
        removed_any = True

    # Also check blocked_by column (freeform blockers)
    current = [b.strip() for b in task["blocked_by"].split(",")] if task["blocked_by"] else []
    if from_norm in current:
        current = [b for b in current if b != from_norm]
        update_task(conn, task_id, blocked_by=",".join(current) if current else None)
        removed_any = True

    if removed_any:
        console.print(f"[green]{task_id}[/green] unblocked from [yellow]{from_norm}[/yellow]")
    else:
        console.print(f"[yellow]{task_id} is not blocked by {from_norm}[/yellow]")


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.argument("reference", required=False)
@click.argument("description", required=False)
@click.option("--add", "add_ref_str", help="Add reference (type:value or type:value|description)")
@click.option("--rm", "rm_ref_str", help="Remove reference (type:value)")
def ref(task_id, reference, description, add_ref_str, rm_ref_str):
    """Manage task references.

    Supports positional args with auto-detection:

        bloon ref bl-1 PROJ-123                  (auto-detects as linear)
        bloon ref bl-1 PROJ-123 "Design doc"     (with description)
        bloon ref bl-1 https://example.com        (auto-detects as url)
        bloon ref bl-1 --add "linear:PROJ-123"   (explicit form)
    """
    if add_ref_str and rm_ref_str:
        raise click.UsageError("--add and --rm cannot be used together; run them separately.")

    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        fail(f"Task {task_id} not found")

    if reference and not add_ref_str:
        # Positional argument: auto-detect type and add
        ref_type, ref_value = parse_ref(reference)
        add_ref(conn, task_id, ref_type, ref_value, description=description)
        desc_display = f" ({description})" if description else ""
        console.print(
            f"Added \\[{escape(ref_type)}] {escape(f'{ref_value}{desc_display}')} "
            f"to [green]{task_id}[/green]"
        )

    elif add_ref_str:
        # Parse: split on FIRST pipe only (description can contain pipes)
        if "|" in add_ref_str:
            ref_part, desc = add_ref_str.split("|", 1)
        else:
            ref_part, desc = add_ref_str, None
        ref_type, ref_value = parse_ref(ref_part)
        add_ref(conn, task_id, ref_type, ref_value, description=desc)
        desc_display = f" ({desc})" if desc else ""
        console.print(
            f"Added \\[{escape(ref_type)}] {escape(f'{ref_value}{desc_display}')} "
            f"to [green]{task_id}[/green]"
        )

    elif rm_ref_str:
        ref_type, ref_value = parse_ref(rm_ref_str)
        if remove_ref(conn, task_id, ref_type, ref_value):
            console.print(
                f"Removed \\[{escape(ref_type)}] {escape(ref_value)} from [green]{task_id}[/green]"
            )
        else:
            console.print("[yellow]Reference not found[/yellow]")

    else:
        # List refs
        refs = get_refs(conn, task_id)
        if not refs:
            console.print(f"[dim]No references for {task_id}[/dim]")
            return

        console.print(f"[bold]References for {task_id}:[/bold]")
        for r in refs:
            label = f" ({r['label']})" if r["label"] else ""
            desc_str = f" ({r['description']})" if r.get("description") else ""
            console.print(
                f"  \\[{escape(r['ref_type'])}] " + escape(f"{r['ref_value']}{label}{desc_str}")
            )


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.argument("message", required=False)
@click.option("--list", "list_comments", is_flag=True, help="List comments for task")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("--edit", type=int, default=None, help="Edit comment by number (#1, #2, ...)")
@click.option("--delete", type=int, default=None, help="Delete comment by number (#1, #2, ...)")
def comment(task_id, message, list_comments, json_output, edit, delete):
    """Add, list, edit, or delete comments on a task.

    MESSAGE supports @path to read from a file (e.g. bloon comment bl-1 @/tmp/note.md).
    """
    from bloon.db import delete_comment, update_comment

    conn = get_db()

    # Resolve @path for the positional message argument
    if message is not None:
        message = resolve_file_reference(message) if message else message
        if not message.strip():
            raise click.UsageError("Comment text cannot be empty or whitespace-only.")

    task = get_task(conn, task_id)
    if not task:
        fail(f"Task {task_id} not found")

    def _resolve_comment_number(num):
        """Resolve per-task comment number to global ID.

        Tries per-task number first, then falls back to global ID
        if it belongs to this task.
        """
        comments = get_comments(conn, task_id)
        if 1 <= num <= len(comments):
            return comments[num - 1]["id"]
        # Fallback: check if num is a global ID on this task
        for c in comments:
            if c["id"] == num:
                return num
        return None

    if delete is not None:
        global_id = _resolve_comment_number(delete)
        if global_id is None:
            fail(f"Comment #{delete} not found on {task_id}")
        ok = delete_comment(conn, global_id)
        if not ok:
            fail(f"Comment #{delete} not found on {task_id}")
        if json_output:
            click.echo(json.dumps({"deleted": delete, "task_id": task_id}))
        else:
            console.print(f"Deleted comment #{delete} from [green]{task_id}[/green]")
        return

    if edit is not None:
        if not message:
            fail("New text required: bloon comment <task> --edit <num> 'new text'")
        global_id = _resolve_comment_number(edit)
        if global_id is None:
            fail(f"Comment #{edit} not found on {task_id}")
        ok = update_comment(conn, global_id, message)
        if not ok:
            fail(f"Comment #{edit} not found on {task_id}")
        if json_output:
            click.echo(json.dumps({"edited": edit, "task_id": task_id, "body": message}))
        else:
            console.print(f"Updated comment #{edit} on [green]{task_id}[/green]")
        return

    if list_comments or not message:
        # List comments (default when no message provided)
        comments = get_comments(conn, task_id)

        if json_output:
            output = [
                {
                    "number": i + 1,
                    "id": c["id"],
                    "body": c["body"],
                    "created_at": normalize_datetime(c["created_at"]),
                }
                for i, c in enumerate(comments)
            ]
            click.echo(json.dumps(output, indent=2))
            return

        if not comments:
            console.print(f"[dim]No comments for {task_id}[/dim]")
            return

        # Comment bodies are untrusted, agent-authored text; a raw ESC or an
        # OSC 52 clipboard payload must not reach the terminal from a listing.
        from bloon.view.safety import strip_terminal_sequences

        console.print(f"[bold]# Comments for {task_id}[/bold]")
        for i, c in enumerate(comments, 1):
            # Format date nicely
            created = c["created_at"][:16].replace("T", " ") if c["created_at"] else ""
            body = strip_terminal_sequences(c["body"])
            console.print(f"  [cyan]#{i}[/cyan] [dim]\\[{created}][/dim] {escape(body)}")
    else:
        # Add comment
        comment_id = add_comment(conn, task_id, message)

        # Determine per-task number for display
        comments = get_comments(conn, task_id)
        task_num = len(comments)

        if json_output:
            data = {"number": task_num, "id": comment_id, "task_id": task_id, "body": message}
            click.echo(json.dumps(data))
        else:
            console.print(f"Added comment [cyan]#{task_num}[/cyan] to [green]{task_id}[/green]")


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.argument("message")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def checkpoint(task_id, message, json_output):
    """Log a progress checkpoint for a task.

    Checkpoints are explicit progress markers, useful for tracking work
    through context compaction. They're stored in the work log and visible
    in session recovery.

    Example:
        bloon checkpoint bl-123 "Completed API implementation, starting tests"
    """
    if not message.strip():
        raise click.UsageError("Checkpoint text cannot be empty or whitespace-only.")

    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        fail(f"Task {task_id} not found")

    # Get session ID from environment (set by Claude Code)
    # Only use it if the session exists in DB (FK constraint)
    session_id = os.environ.get("CLAUDE_SESSION_ID")
    session_missing = False
    if session_id:
        existing_session = get_session(conn, session_id)
        if not existing_session:
            session_missing = True
            session_id = None  # Session not tracked, skip FK

    log_id = add_activity(conn, task_id, "checkpoint", session_id=session_id, note=message)
    conn.commit()

    # Reset drift state - checkpoints signal active work
    try:
        from bloon.drift import log_checkpoint as drift_log_checkpoint

        drift_log_checkpoint(task_id)
    except ImportError:
        pass  # Drift module not available

    if json_output:
        output = {
            "id": log_id,
            "task_id": task_id,
            "event_type": "checkpoint",
            "message": message,
            "session_id": session_id,
        }
        if session_missing:
            output["session_missing"] = True
        click.echo(json.dumps(output))
    else:
        console.print(f"Checkpoint logged for [green]{task_id}[/green]: {escape(message)}")
        if session_missing:
            env_session = os.environ.get("CLAUDE_SESSION_ID")
            console.print(
                f"[yellow]Warning: Session {env_session} not found in DB "
                "(checkpoint not linked to session)[/yellow]"
            )


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option("--limit", type=int, default=50, help="Number of items (default: 50)")
@click.option("--all", "show_all", is_flag=True, help="Show all items (no limit)")
@click.option("--since", help="Filter by date (YYYY-MM-DD)")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def log(task_id, limit, show_all, since, json_output):
    """Show activity history for a task (unified activity log)."""
    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        fail(f"Task {task_id} not found")

    # Get activity from unified table
    if show_all:
        limit = 10000  # Effectively unlimited

    activities = get_activity(conn, task_id, limit=limit)

    # Filter by since date if provided
    if since:
        activities = [a for a in activities if a.get("created_at", "")[:10] >= since]

    if json_output:
        # Convert to JSON-friendly output
        output = []
        for a in activities:
            output.append(
                {
                    "type": "activity",
                    "event_type": a["event_type"],
                    "created_at": a["created_at"],
                    "metadata": a.get("metadata", {}),
                    "note": a.get("note"),
                    "session_id": a.get("session_id"),
                }
            )
        click.echo(json.dumps(output, indent=2))
        return

    if not activities:
        console.print(f"[dim]No activity for {task_id}[/dim]")
        return

    console.print(f"[bold]# {task_id}: Activity (last {len(activities)})[/bold]")
    console.print()

    for a in activities:
        created = a.get("created_at", "")[:16].replace("T", " ") if a.get("created_at") else ""
        event_type = a.get("event_type", "unknown")
        metadata = a.get("metadata", {}) or {}
        note = a.get("note")

        # Format based on event type
        if event_type == "link_added":
            detail = escape(f"{metadata.get('link_type', '')} {metadata.get('target_id', '')}")
        elif event_type == "link_removed":
            detail = escape(f"{metadata.get('link_type', '')} {metadata.get('target_id', '')}")
        elif event_type == "comment_added":
            detail = "comment added"
        elif event_type == "comment_edited":
            detail = "comment edited"
            if metadata.get("from"):
                detail += escape(f" (was: {short_text(metadata['from'])})")
        elif event_type == "comment_deleted":
            detail = "comment deleted"
            if metadata.get("body"):
                detail += escape(f" (was: {short_text(metadata['body'])})")
        elif event_type == "field_changed" and metadata.get("field"):
            name = metadata["field"]
            detail = escape(
                format_change(
                    {
                        "field": name,
                        "before": field_value(name, metadata.get("from")),
                        "after": field_value(name, metadata.get("to")),
                    }
                )
            )
        elif event_type == "closed":
            reason = metadata.get("reason", "")
            commit = metadata.get("commit", "")
            branch = metadata.get("branch", "")
            if commit:
                detail = escape(f"{reason} ({commit} on {branch})")
            else:
                detail = escape(reason or "")
            if note:
                detail += escape(f' "{note}"')
        elif event_type in ("checkpoint", "note", "started", "paused", "resumed"):
            detail = escape(f'"{note}"') if note else ""
        else:
            detail = escape(json.dumps(metadata)) if metadata else ""
            if note:
                detail += escape(f' "{note}"')

        console.print(f"{created}  [yellow]{event_type}[/yellow]  {detail}")


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option("--limit", type=int, default=50, help="Number of commits (default: 50)")
@click.option("--all", "show_all", is_flag=True, help="Show all commits (no limit)")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def commits(task_id, limit, show_all, json_output):
    """Show commit history for a task.

    Extracts git commit information from checkpoint events logged by the
    git post-commit hook.

    Example:
        bloon commits bl-116
    """
    import re

    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        fail(f"Task {task_id} not found")

    # Get checkpoint events from activity log
    if show_all:
        limit = 10000

    activities = get_activity(conn, task_id, event_types=["checkpoint"], limit=limit)

    # Parse commit info from checkpoint notes
    # Format: "Commit abc1234: commit message here"
    commit_pattern = re.compile(r"^Commit ([a-f0-9]+):\s*(.*)$", re.IGNORECASE)

    commit_list = []
    for a in activities:
        note = a.get("note", "")
        match = commit_pattern.match(note)
        if match:
            commit_list.append(
                {
                    "hash": match.group(1),
                    "message": match.group(2),
                    "timestamp": a.get("created_at"),
                    "session_id": a.get("session_id"),
                }
            )

    if json_output:
        click.echo(json.dumps(commit_list, indent=2))
        return

    if not commit_list:
        console.print(f"[dim]No commits found for {task_id}[/dim]")
        return

    console.print(f"[bold]# {task_id}: Commits ({len(commit_list)})[/bold]")
    console.print()

    for c in commit_list:
        ts = c["timestamp"][:16].replace("T", " ") if c.get("timestamp") else ""
        console.print(f"  [yellow]{c['hash']}[/yellow]  {ts}  {escape(c['message'])}")


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option("--phases-only", is_flag=True, help="Show only Phase-prefixed subtasks")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def subtasks(task_id, phases_only, json_output):
    """List subtasks for a task.

    Shows all subtasks with their status and progress.

    Example:
        bloon subtasks bl-123
        bloon subtasks bl-123 --phases-only
    """
    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        fail(f"Task {task_id} not found")

    all_subtasks = get_subtasks(conn, task_id)

    # Filter to phases only if requested
    if phases_only:
        all_subtasks = [s for s in all_subtasks if s["title"].lower().startswith("phase")]

    if json_output:
        click.echo(json.dumps(all_subtasks, indent=2, default=str))
        return

    if not all_subtasks:
        if phases_only:
            console.print(f"[dim]No phase subtasks found for {task_id}[/dim]")
        else:
            console.print(f"[dim]No subtasks found for {task_id}[/dim]")
        return

    # Calculate progress
    progress_cache: dict[str, tuple[int, int]] = {}
    done_count, total_count = get_subtask_progress(conn, task_id, _cache=progress_cache)
    pct = int(100 * done_count / total_count) if total_count > 0 else 0

    console.print(f"[bold]# {task_id}: Subtasks ({len(all_subtasks)})[/bold]")
    console.print(f"Progress: {done_count}/{total_count} ({pct}%)")
    console.print()

    for s in all_subtasks:
        marker = "[green]\\[x][/green]" if s["status"] == "done" else "[dim]\\[ ][/dim]"
        # Show nested progress if subtask has children
        nested_done, nested_total = get_subtask_progress(conn, s["id"], _cache=progress_cache)
        nested_str = f" \\[{nested_done}/{nested_total}]" if nested_total > 0 else ""
        console.print(f"  {marker} {s['id']}  {escape(s['title'])}{nested_str}")


# =============================================================================
# Decompose command (BL-240)
# =============================================================================


# Maximum size of a leading YAML block we'll consider for stripping.
# Anything larger is treated as intentional content, not hook output.
_NORMALIZE_YAML_MAX_BYTES = 4096

# Keys emitted by bloon-frontmatter-inject.sh. If the leading YAML block
# parses to a mapping containing at least one of these keys, it's the
# hook's output and safe to strip (strict mode).
_HOOK_FRONTMATTER_KEYS = frozenset(
    {
        "session_id",
        "agent_id",
        "date",
        "task_id",
    }
)


def normalize_done_when(text: str, *, broad: bool = False) -> str:
    """Strip bloon's own YAML frontmatter from done_when input.

    Protects against contamination from the bloon-frontmatter-inject.sh
    PostToolUse hook, which prepends YAML frontmatter to files written
    under /tmp. When that frontmatter flows into ``bloon edit --done-when``
    via ``@path`` references, the ``---`` and ``session_id:`` lines become
    garbage subtasks at decompose time.

    Behavior contract (see docs/specs/done-when-normalization.md for the
    source of truth):

    1. LF-normalize first (``\\r\\n`` and ``\\r`` become ``\\n``) so the
       leading-block regex is deterministic.
    2. Inspect only the first leading ``---\\n...---\\n`` block. Body-
       internal ``---`` horizontal rules are never touched.
    3. Parse the block body as YAML, with a ~4KB size cap. If parsing
       fails or the block exceeds the cap, return the text unchanged --
       it's not our hook's output, so leave it alone.
    4. Strict-by-default (the default shape bloon's hook emits):
       strip only if the parsed YAML is a mapping AND contains at
       least one key from ``{session_id, agent_id, date, task_id}``.
       Other keys may be present; they don't block stripping.
    5. ``broad=True`` opt-in: strip any leading YAML block that parses
       as valid YAML within the size cap. Use only when a future hook
       version adds keys outside the strict set and strict matching
       fails. Not safe as the general-purpose default.

    Idempotent on already-normalized input.

    Args:
        text: Raw done_when input (may include hook frontmatter).
        broad: Opt-in wider stripping (see rule 5 above).

    Returns:
        The input text with any leading hook-shaped YAML block removed.
        Body trailing content is preserved verbatim except for leading
        blank lines which are trimmed once the block is stripped.
    """
    if not text:
        return text

    # Rule 1: LF-normalize.
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")

    # Rule 2: must start with a fenced leading block.
    if not normalized.startswith("---"):
        return normalized

    # Find the closing '---' line. Look only at lines starting at index 0.
    # We need the first closing '---\n' that is on its own line after the
    # opening one. A literal '---' inside a subsequent line (e.g. 'a---b')
    # must not count.
    lines = normalized.split("\n")
    if len(lines) < 2 or lines[0].strip() != "---":
        return normalized

    close_idx: int | None = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            close_idx = i
            break
    if close_idx is None:
        # No closing delimiter; not a complete frontmatter block.
        return normalized

    # Reject an empty block (``---\n---``): no content between the
    # delimiters is not a valid frontmatter payload.
    if close_idx == 1:
        return normalized

    block_body = "\n".join(lines[1:close_idx])

    # Rule 3a: size cap. Treat oversized blocks as intentional content.
    if len(block_body.encode("utf-8", errors="ignore")) > _NORMALIZE_YAML_MAX_BYTES:
        return normalized

    # Rule 3b: must parse as valid YAML. On failure, leave unchanged.
    import yaml

    try:
        parsed = yaml.safe_load(block_body)
    except yaml.YAMLError:
        return normalized

    # Rule 4 / Rule 5: decide whether to strip.
    if broad:
        # Any valid YAML inside the size cap is strippable.
        should_strip = parsed is not None
    else:
        should_strip = (
            isinstance(parsed, dict)
            and bool(parsed)
            and any(key in _HOOK_FRONTMATTER_KEYS for key in parsed)
        )

    if not should_strip:
        return normalized

    # Everything after the closing '---' line is the body. Preserve
    # trailing newlines and internal structure; only trim leading blank
    # lines directly after the frontmatter so the body starts cleanly.
    body_lines = lines[close_idx + 1 :]
    while body_lines and body_lines[0].strip() == "":
        body_lines.pop(0)
    return "\n".join(body_lines)


# Regex describing accepted done_when line prefixes. Checkbox bullets
# (``- [ ]``, ``- [x]``) are a bullet variant and match the general
# bullet prefix; ``parse_done_when`` handles the checkbox body.
_DONE_WHEN_ITEM_PREFIX = re.compile(r"^\s*(?:[-*]\s+|\d+[.)]\s+)")


def _has_accepted_done_when_lines(text: str) -> bool:
    """Return True iff ``text`` has at least one bullet/numbered line.

    Empty input returns False; callers decide whether empty is allowed
    (it's allowed when clearing the field, rejected when setting it).
    """
    if not text or not text.strip():
        return False
    for line in text.split("\n"):
        if _DONE_WHEN_ITEM_PREFIX.match(line):
            return True
    return False


def parse_done_when(text: str) -> list[dict]:
    """Parse done_when text into structured items.

    Extracts top-level items (bullets or numbered) and includes
    indented sub-bullets as description on the parent item.

    Handles both newline-separated and single-line ' - ' formats
    (the latter is common when done_when is set via CLI flags).

    Returns list of dicts with 'title' and 'description' keys.
    """
    if not text or not text.strip():
        return []

    # Normalize single-line format: "- item1 - item2" -> "- item1\n- item2"
    # Only apply if there are no newlines and multiple " - " separators
    import re

    if "\n" not in text.strip():
        parts = re.split(r"\s+-\s+", text.strip())
        if len(parts) > 1:
            # Strip leading "- " from first part if present
            cleaned = [re.sub(r"^[-*]\s+", "", p) for p in parts]
            text = "\n".join(f"- {p}" for p in cleaned)
        else:
            # Try sentence-boundary splitting for prose-style done_when.
            # Split on ". " followed by an uppercase letter, avoiding
            # common abbreviations (e.g., i.e., vs., etc., Dr., Mr., etc.)
            _abbrev = (
                r"(?<!\be\.g)(?<!\bi\.e)(?<!\bvs)"
                r"(?<!\betc)(?<!\bDr)(?<!\bMr)(?<!\bMs)(?<!\bSt)"
            )
            sentences = re.split(_abbrev + r"\.\s+(?=[A-Z])", text.strip())
            if len(sentences) > 1:
                # Strip trailing period from each sentence
                cleaned = [s.rstrip(".").strip() for s in sentences if s.strip()]
                text = "\n".join(f"- {s}" for s in cleaned)

    items: list[dict] = []
    current_title = ""
    current_desc_lines: list[str] = []
    in_code_block = False

    for line in text.split("\n"):
        stripped = line.strip()

        # Track fenced code blocks
        if stripped.startswith("```"):
            in_code_block = not in_code_block
            if current_title:
                current_desc_lines.append(line)
            continue

        if in_code_block:
            if current_title:
                current_desc_lines.append(line)
            continue

        # Check for top-level item (no leading whitespace)
        top_level_match = re.match(r"^[-*]\s+(.+)$|^(\d+)[.)]\s+(.+)$", line)
        if top_level_match:
            # Save previous item
            if current_title:
                desc = "\n".join(current_desc_lines).strip()
                items.append(
                    {
                        "title": current_title,
                        "description": desc if desc else None,
                    }
                )
            # Start new item
            if top_level_match.group(1):
                current_title = top_level_match.group(1).strip()
            else:
                current_title = top_level_match.group(3).strip()
            current_desc_lines = []
        elif current_title and stripped:
            # Indented sub-bullet or continuation
            current_desc_lines.append(stripped)
        elif not current_title and stripped:
            # Plain text without bullet (treat as single item)
            items.append({"title": stripped, "description": None})

    # Save last item
    if current_title:
        desc = "\n".join(current_desc_lines).strip()
        items.append(
            {
                "title": current_title,
                "description": desc if desc else None,
            }
        )

    return items


# Words that signal vague/unclear items when used without specifics
_VAGUE_PATTERNS = [
    r"^(?:implement|fix|update|improve|handle|support|add|make)\s",
    r"^(?:ensure|verify|check|validate)\s.*(?:works?|correct|proper)",
    r"^(?:clean ?up|refactor|optimize)\b",
]


def assess_clarity(item: dict) -> str:
    """Assess whether a done_when item is clear or vague.

    Returns 'clear', 'vague', or 'mixed'.
    """
    import re

    title = item["title"].lower()

    # Short items with generic verbs are vague
    for pattern in _VAGUE_PATTERNS:
        if re.match(pattern, title, re.IGNORECASE):
            # But if there's a description with specifics, upgrade
            if item.get("description"):
                return "mixed"
            return "vague"

    # Items with concrete deliverables are clear
    clear_indicators = [
        r"test[s]?\s+(pass|cover|exist)",
        r"returns?\s",
        r"output[s]?\s",
        r"flag\s",
        r"--\w+",
        r"\.py\b|\.sh\b|\.md\b",
        r"JSON|YAML|SQL|API|CLI|DB",
        r"error\s.*message",
        r"accept[s]?\s",
        r"reject[s]?\s",
    ]
    for pattern in clear_indicators:
        if re.search(pattern, title, re.IGNORECASE):
            return "clear"

    # Default: items with some specifics are clear enough
    if len(title.split()) >= 4:
        return "clear"

    return "vague"


def _decompose_guidance(conn, task: dict, task_id: str, json_output: bool):
    """Output guidance when decompose is called on a task without done_when."""
    comments = get_comments(conn, task_id)
    phase = infer_phase(task)
    # Comments indicate research activity even without a description
    if phase == "captured" and comments:
        phase = "research"

    context_pieces = []
    if task.get("description"):
        context_pieces.append(task["description"])
    for c in comments[:5]:
        context_pieces.append(c["body"])

    if json_output:
        guidance = {
            "status": "needs_definition",
            "task_id": task_id,
            "title": task["title"],
            "phase": phase,
            "has_description": bool(task.get("description")),
            "has_comments": bool(comments),
            "comment_count": len(comments),
            "context": context_pieces if context_pieces else None,
            "guidance": _build_guidance_text(phase, task_id),
            "suggested_actions": _build_suggested_actions(phase, task_id),
        }
        click.echo(json.dumps(guidance, indent=2))
    else:
        console.print(
            f"\n[bold]{task_id}:[/bold] {escape(task['title'])}  [yellow]NEEDS DEFINITION[/yellow]"
        )
        console.print(f"[dim]Lifecycle phase: {phase}[/dim]\n")

        if context_pieces:
            console.print("[bold]Available context:[/bold]")
            for piece in context_pieces:
                for line in piece.split("\n")[:3]:
                    console.print(f"  [dim]{escape(line)}[/dim]")
            console.print()

        console.print("[bold]Next steps:[/bold]")
        for step in _build_guidance_text(phase, task_id).split("\n"):
            if step.strip():
                console.print(f"  {step}")
        console.print()


def _build_guidance_text(phase: str, task_id: str) -> str:
    """Build phase-appropriate guidance text."""
    if phase == "captured":
        return (
            f"This task has no context yet. Before defining done_when criteria:\n"
            f"1. Research what this task involves\n"
            f'2. Add findings: bloon comment {task_id} "Research: ..."\n'
            f"3. Define criteria: bloon decompose {task_id} "
            f"--define '- criterion 1\\n- criterion 2'"
        )
    else:  # research phase - has some context
        return (
            f"This task has context but needs concrete done_when criteria.\n"
            f"Review the context above, then:\n"
            f"  bloon decompose {task_id} "
            f"--define '- criterion 1\\n- criterion 2'"
        )


def _build_suggested_actions(phase: str, task_id: str) -> list[dict]:
    """Build structured suggested actions for JSON output."""
    actions = []
    if phase == "captured":
        actions.append(
            {
                "action": "research",
                "description": "Investigate what this task involves",
                "command": f'bloon comment {task_id} "Research: ..."',
            }
        )
    actions.append(
        {
            "action": "define",
            "description": "Set done_when criteria and decompose",
            "command": f"bloon decompose {task_id} --define '- criterion 1\\n- criterion 2'",
        }
    )
    actions.append(
        {
            "action": "set_done_when",
            "description": "Set done_when directly (without decomposing)",
            "command": f"bloon edit {task_id} --done-when '- criterion 1\\n- criterion 2'",
        }
    )
    return actions


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option(
    "--units",
    "units_plan",
    default=None,
    type=str,
    callback=file_reference_callback,
    help="Validate and apply a work-unit plan (JSON; use @path to read from file)",
)
@click.option(
    "--per-item",
    is_flag=True,
    help="One subtask per done_when item (for small, step-shaped tasks)",
)
@click.option("--execute", is_flag=True, help="Create subtasks (default: preview)")
@click.option(
    "--refresh",
    is_flag=True,
    help="Re-plan onto existing subtasks (matched by stable item ID and unit key)",
)
@click.option(
    "--confirm",
    is_flag=True,
    help="Allow --refresh to rewrite or delete in-progress or done subtasks",
)
@click.option(
    "--define",
    "define_criteria",
    default=None,
    type=str,
    callback=file_reference_callback,
    is_eager=False,
    help="Set done_when criteria then decompose (use @path to read from file)",
)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def decompose(
    task_id, units_plan, per_item, execute, refresh, confirm, define_criteria, json_output
):
    """Coach a work-unit plan for a task, then validate and apply it.

    \b
    Coach:   bloon decompose ID            prints the coaching packet: items with
                                           stable IDs, the brief, existing subtasks,
                                           the last applied plan, unit rules, the
                                           plan schema and the submit command
    Apply:   --units @plan.json            validates the plan and previews it
             --units @plan.json --execute  creates subtasks, blocks links and
                                           closing subtasks, attaches the plan
    Refresh: --refresh                     packet with item ownership and changes
             --units @plan.json --refresh --execute
                                           re-plans onto existing subtasks; never
                                           deletes manual subtasks; in-progress or
                                           done subtasks change only with --confirm
    Steps:   --per-item [--execute]        one subtask per done_when item (small,
                                           step-shaped tasks); --refresh supported
    --define: set done_when criteria first, then decompose

    \b
    A plan is refused for an uncovered item, an item covered twice, a
    dependency cycle or dangling link, a unit without done_when, or a stale
    item set. It warns on fragmented plans, oversized units, wide fan-out,
    unordered units sharing a file and untagged items.

    Closing subtasks (default: a code review and a documentation check) are
    added once at the parent. In units mode they are blocked by every unit and
    skipped when a planned unit has the same kind. Customize or disable them
    with task.decompose.closing_subtasks in project-config.yaml.

    \b
    Examples:
        bloon decompose bl-123                                  # Coaching packet
        bloon decompose bl-123 --units @/tmp/bl-123-plan.json   # Validate + preview
        bloon decompose bl-123 --units @/tmp/bl-123-plan.json --execute
        bloon decompose bl-123 --per-item --execute             # One per item
        bloon decompose bl-123 --define '- Step A\\n- Step B'    # Define + coach
        bloon decompose bl-123 --json                           # Machine-readable
    """
    from bloon.cli import decompose_units

    if units_plan is not None and per_item:
        raise click.UsageError("--units and --per-item are separate modes; pick one.")
    if confirm and units_plan is None:
        raise click.UsageError("--confirm only applies with --units.")

    conn = get_db()

    task = get_task(conn, task_id)
    if not task:
        if json_output:
            click.echo(json.dumps({"error": f"Task {task_id} not found"}), err=True)
        else:
            error_console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    # Resolve alias
    if task["id"] != task_id:
        task_id = task["id"]

    # Handle --define: set done_when on the task, then proceed. Reject
    # whitespace-only criteria so the phase is not falsely advanced to
    # "defined" on empty input.
    if define_criteria is not None:
        normalized_define = normalize_done_when(define_criteria)
        if not normalized_define.strip():
            raise click.UsageError("--define cannot be empty/whitespace")
        update_task(conn, task_id, done_when=normalized_define)
        task = get_task(conn, task_id)

    done_when = task.get("done_when")
    if not done_when:
        _decompose_guidance(conn, task, task_id, json_output)
        return

    # Defensive pre-parse: strip any leading hook-shaped YAML block that
    # leaked into the stored value (e.g. historical rows written before
    # ``bloon edit --done-when`` started normalizing at save time). A no-op
    # on clean input.
    done_when = normalize_done_when(done_when)
    if not done_when.strip():
        _decompose_guidance(conn, task, task_id, json_output)
        return

    if units_plan is not None:
        decompose_units.apply_plan(
            conn,
            task,
            units_plan,
            execute=execute,
            refresh=refresh,
            confirm=confirm,
            json_output=json_output,
        )
        return

    if per_item:
        _decompose_per_item(conn, task, task_id, done_when, execute, refresh, json_output)
        return

    # No plan and no --per-item: this is the coach step. Creating subtasks
    # needs an explicit plan or an explicit --per-item, never a default.
    if execute:
        fail(
            f"--execute needs a plan: bloon decompose {task_id} --units @plan.json --execute, "
            f"or --per-item --execute for one subtask per item",
            hint=f"Run `bloon decompose {task_id}` for the coaching packet and plan schema.",
        )
    decompose_units.print_packet(conn, task, refresh=refresh, json_output=json_output)


def _decompose_per_item(conn, task, task_id, done_when, execute, refresh, json_output):
    """One subtask per done_when item (``decompose --per-item``)."""
    # Parse done_when into items
    items = parse_done_when(done_when)
    if not items:
        if json_output:
            click.echo(
                json.dumps(
                    {
                        "error": "Could not parse any items from done_when",
                        "done_when": done_when,
                    }
                ),
                err=True,
            )
        else:
            error_console.print("[red]Could not parse any items from done_when[/red]")
            error_console.print(f"[dim]Raw text: {escape(done_when)}[/dim]")
        sys.exit(1)

    # Assess clarity for each item
    for item in items:
        item["clarity"] = assess_clarity(item)

    # Get existing subtasks
    existing = get_subtasks(conn, task_id)
    completed = [s for s in existing if s["status"] in ("done", "archived")]
    pending = [s for s in existing if s["status"] not in ("done", "archived")]

    # Guard: if subtasks already exist and --refresh not set, prevent duplicates
    if execute and pending and not refresh:
        msg = (
            f"Task {task_id} already has {len(pending)} pending subtask(s). "
            "Use --per-item --refresh --execute to regenerate."
        )
        if json_output:
            click.echo(json.dumps({"error": msg}), err=True)
        else:
            error_console.print(f"[red]{msg}[/red]")
        sys.exit(1)

    # Under --refresh, match each criterion to an existing subtask (completed
    # or pending) by normalized title. Matched criteria are not recreated.
    # Pending subtasks that match no criterion (and are not a configured
    # closing subtask) are the ones --refresh deletes.
    def _norm(text: str) -> str:
        return " ".join(text.split()).casefold()

    existing_by_title: dict[str, dict] = {}
    for sub in completed + pending:
        existing_by_title.setdefault(_norm(sub["title"]), sub)
    closing_prefixes = {c["title"].split(":")[0] + ":" for c in get_closing_subtasks()}
    to_delete: list[dict] = []
    if refresh:
        item_keys = {_norm(i["title"]) for i in items}
        to_delete = [
            sub
            for sub in pending
            if _norm(sub["title"]) not in item_keys
            and not any(sub["title"].startswith(cp) for cp in closing_prefixes)
        ]
    delete_ids = {sub["id"] for sub in to_delete}

    # Build output
    output = {
        "task_id": task_id,
        "title": task["title"],
        "item_count": len(items),
        "items": [],
        "existing_completed": len(completed),
        "existing_pending": len(pending),
    }
    if refresh:
        output["will_delete"] = [sub["id"] for sub in to_delete]

    clarity_icons = {"clear": "✓", "vague": "?", "mixed": "~"}

    for i, item in enumerate(items, 1):
        entry = {
            "index": i,
            "title": item["title"],
            "description": item.get("description"),
            "clarity": item["clarity"],
        }
        if refresh:
            match = existing_by_title.get(_norm(item["title"]))
            entry["existing"] = match["id"] if match else None
            entry["new"] = match is None
        output["items"].append(entry)

    # Closing subtasks execute will add. Source of truth is
    # `task.decompose.closing_subtasks` in project-config.yaml; if unset or
    # malformed, the built-in defaults apply. Empty list = opt-out. Preview
    # computes the same list so it matches what --execute creates.
    surviving = [sub for sub in completed + pending if sub["id"] not in delete_ids]
    existing_titles = {s["title"] for s in surviving} | {item["title"] for item in items}
    closing_to_add: list[str] = []
    for closing in get_closing_subtasks():
        title = closing["title"]
        # Skip if a subtask with matching prefix already exists. Prefix dedup
        # (text before the colon) means "Review: ..." matches any existing
        # "Review:" subtask regardless of trailing text.
        prefix = title.split(":")[0] + ":"
        if any(t.startswith(prefix) for t in existing_titles):
            continue
        closing_to_add.append(title)
        existing_titles.add(title)
    output["closing_subtasks"] = closing_to_add

    if execute:
        session_id = os.environ.get("CLAUDE_SESSION_ID")
        created_ids = []
        project = task["project"]

        # Delete pending subtasks first (if refresh), then create new ones.
        # Note: DB helpers commit individually (each calls conn.commit()).
        # True atomicity would require refactoring all helpers to defer commits.
        # The duplicate guard above prevents the most common footgun.
        for sub in to_delete:
            delete_task(conn, sub["id"])

        created_by_index: dict[int, str] = {}
        for idx, item in enumerate(items):
            if refresh and _norm(item["title"]) in existing_by_title:
                continue
            created = create_task_with_next_id(
                conn,
                title=item["title"],
                project=project,
                priority=task.get("priority", 2),
                parent_id=task_id,
                description=item.get("description"),
                created_in_session=session_id,
            )
            created_ids.append(created["id"])
            created_by_index[idx] = created["id"]

        for title in closing_to_add:
            created = create_task_with_next_id(
                conn,
                title=title,
                project=project,
                priority=task.get("priority", 2),
                parent_id=task_id,
                created_in_session=session_id,
            )
            created_ids.append(created["id"])

        output["created"] = created_ids
        output["mode"] = "execute"
    else:
        output["mode"] = "preview"

    if json_output:
        click.echo(json.dumps(output, indent=2))
        return

    # Human-readable output
    mode_label = "[green]CREATED[/green]" if execute else "[yellow]PREVIEW[/yellow]"
    console.print(f"\n[bold]{task_id}:[/bold] {escape(task['title'])}  {mode_label}")

    if completed:
        console.print(f"[dim]  {len(completed)} completed subtask(s) preserved[/dim]")
    if refresh and to_delete:
        verb = "removed" if execute else "will be removed"
        ids = ", ".join(sub["id"] for sub in to_delete)
        console.print(f"[dim]  {len(to_delete)} pending subtask(s) {verb}: {ids}[/dim]")

    console.print()
    for i, item in enumerate(items):
        icon = clarity_icons.get(item["clarity"], " ")
        clarity_color = {
            "clear": "green",
            "vague": "yellow",
            "mixed": "blue",
        }.get(item["clarity"], "white")

        prefix = ""
        entry = output["items"][i]
        if refresh and not entry["new"]:
            prefix = f"[dim]({entry['existing']} exists, kept)[/dim] "
        elif execute:
            prefix = f"[green]{created_by_index[i]}[/green] "
        elif refresh:
            prefix = "[green](new)[/green] "

        console.print(
            f"  [{clarity_color}]{icon}[/{clarity_color}] {prefix}{escape(item['title'])}"
        )
        if item.get("description"):
            for desc_line in item["description"].split("\n"):
                console.print(f"      [dim]{escape(desc_line)}[/dim]")

    if closing_to_add:
        label = "Closing subtasks added" if execute else "Closing subtasks (added by --execute)"
        console.print(f"\n[dim]{label}:[/dim]")
        for title in closing_to_add:
            console.print(f"  [dim]+[/dim] {escape(title)}")

    if not execute:
        n_new = sum(1 for e in output["items"] if e.get("new", True)) + len(closing_to_add)
        console.print(f"\n[dim]Run with --per-item --execute to create {n_new} subtask(s)[/dim]")

    console.print("[dim]Clarity: ✓ clear  ? vague (needs detail)  ~ mixed[/dim]")

    console.print()


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.pass_context
def phases(ctx, task_id, json_output):
    """List phase subtasks for a task (alias for subtasks --phases-only).

    Shows only subtasks with titles starting with "Phase".

    Example:
        bloon phases bl-123
    """
    ctx.invoke(subtasks, task_id=task_id, phases_only=True, json_output=json_output)


@main.command()
@click.argument("source_id", type=TASK_ID)
@click.argument("link_type")
@click.argument("target_id", type=TASK_ID)
def link(source_id, link_type, target_id):
    """Create a link between two tasks.

    Link types: blocks, duplicates, relates-to, spawned-from.

    A blocks link that would make a task block itself or close a dependency
    cycle is rejected. When a blocker is completed, its outgoing blocks links
    are converted to relates-to links (the dependent is released but the
    association is kept), so a finished blocker shows as "relates to".
    """
    conn = get_db()

    # Validate source task exists
    source_task = get_task(conn, source_id)
    if not source_task:
        fail(f"Task {source_id} not found")

    # Validate target task exists
    target_task = get_task(conn, target_id)
    if not target_task:
        fail(f"Task {target_id} not found")

    # Normalize link type (relates-to -> relates_to)
    normalized_type = link_type.replace("-", "_")

    if normalized_type not in VALID_LINK_TYPES:
        valid = ", ".join(sorted(VALID_LINK_TYPES))
        fail(f"Invalid link type: {link_type}. Valid types: {valid}")

    if normalized_type == "blocks":
        if source_id == target_id:
            raise click.UsageError(f"{source_id} cannot block itself.")
        if blocks_path_exists(conn, target_id, source_id):
            raise click.UsageError(
                f"{source_id} blocks {target_id} would create a cycle "
                f"({target_id} already blocks {source_id}, directly or transitively)."
            )

    for tid, t in ((source_id, source_task), (target_id, target_task)):
        if t["status"] in ("done", "archived", "closed"):
            console.print(f"[yellow]Warning: {tid} is already {t['status']}.[/yellow]")
            if normalized_type == "blocks" and tid == source_id:
                console.print(
                    f"[dim]A completed blocker does not block {target_id}; completed "
                    "blocks links display as relates-to.[/dim]"
                )

    try:
        add_link(conn, source_id, normalized_type, target_id)
        # Display with original format
        display_type = link_type.replace("_", " ").replace("-", " ")
        console.print(
            f"Linked: [green]{source_id}[/green] {display_type} [green]{target_id}[/green]"
        )
        if normalized_type == "blocks":
            console.print(
                f"[dim]Tip: 'bloon block {target_id} --by"
                f" {source_id}' also works and supports"
                ' non-task blockers (e.g. --by "PR review").[/dim]'
            )
    except Exception as e:
        if "UNIQUE constraint failed" in str(e):
            console.print("[yellow]Link already exists[/yellow]")
        else:
            fail(f"Error: {e}")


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
        fail(f"Invalid link type: {link_type}. Valid types: {valid}")

    removed = remove_link(conn, source_id, normalized_type, target_id)

    if removed:
        display_type = link_type.replace("_", " ").replace("-", " ")
        console.print(
            f"Unlinked: [green]{source_id}[/green] no longer {display_type} "
            f"[green]{target_id}[/green]"
        )
    else:
        console.print("[yellow]Link not found[/yellow]")


@main.command(context_settings={"ignore_unknown_options": True})
@click.argument("query", required=False, nargs=-1, type=click.UNPROCESSED)
@click.option("-p", "--project", help="Filter by project (default: auto-detect from cwd)")
@click.option("--global", "show_global", is_flag=True, help="Search all projects")
@click.option(
    "--ref",
    "ref_pattern",
    help="Search by ref pattern (e.g., 'linear:PROJ-9008' or 'linear:PROJ')",
)
@click.option("--has-attachments", is_flag=True, help="Only show tasks with attachments")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("-q", "--quiet", "--ids-only", is_flag=True, help="Only show IDs")
@click.option("--limit", type=int, default=0, help="Limit number of results (0=no limit)")
def search(query, project, show_global, ref_pattern, has_attachments, json_output, quiet, limit):
    """Search tasks by exact internal ID, text, or external ref pattern.

    By default, auto-detects project from cwd.
    Use --global to search all projects, or -p to specify one.

    QUERY accepts an exact internal task ID (e.g., 'pd-123') as well as text
    from task titles, descriptions, and comments. Exact ID matches appear first.

    Use --ref for external references (e.g., 'linear:TEAM-123'). Partial
    matching is supported (e.g., 'linear:TEAM' matches 'linear:TEAM-123').

    Use --has-attachments alone to list all tasks with attached files, or combine
    with QUERY/--ref to filter results to only tasks with attachments.

    Unknown option-looking queries are auto-interpreted as search text, so
    `bloon search --primary` and `bloon search "--primary"` both search for the
    literal string "--primary". Known option names (--json, --limit, --ref,
    --has-attachments, --global, -p, -q) still parse as options regardless of
    quoting; use the canonical `bloon search -- "--json"` form to search for a
    literal known-option string. Tradeoff: if you typo a real option (e.g.
    `--jsom` instead of `--json`), it will be searched for as text instead of
    triggering an error.
    """
    from bloon.config import get_project_from_cwd

    # Coalesce variadic query tokens into a single search phrase. Unknown
    # option-looking tokens are captured here (ignore_unknown_options=True).
    query = " ".join(query) if query else None

    conn = get_db()

    # Auto-detect project from cwd unless --global or -p specified.
    # Reference lookups are cross-project identifiers by default: shadow
    # resolution often runs from an orchestration repo whose cwd project is not
    # the shadow's project.
    if not project and not show_global and not ref_pattern:
        project = get_project_from_cwd()

    # Validate that either query or --ref is provided, but not both
    if ref_pattern and query:
        fail(
            "Error: Cannot use both QUERY and --ref at the same time",
            json_output=json_output,
        )

    if not ref_pattern and not query and not has_attachments:
        fail(
            "Error: Must provide QUERY, --ref, or --has-attachments",
            json_output=json_output,
        )

    # Search by ref or by title/description/comments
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
            escape(task["project"]),
            task["id"],
            escape(task["title"]),
            task["status"],
        )

    console.print(table)


@main.command()
@click.argument("project_arg", required=False, default=None)
@click.option("-p", "--project", help="Project to audit")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON (for CI integration)")
def audit(project_arg, project, json_output):
    """Audit tasks for quality issues.

    Checks for:
    - Tasks missing done_when criteria
    - In-progress or P0/P1 tasks with no context (no description AND no comments)
    - Stale tasks (no update in 30+ days)

    Exit code 0 if clean, 1 if issues found.
    """
    from bloon.config import get_project_from_cwd
    from bloon.db import get_comments

    conn = get_db()

    # Resolve positional project arg
    resolved = _resolve_positional_project(conn, project_arg, project)
    if resolved:
        project = resolved

    # Auto-detect from cwd if not provided
    if not project:
        project = get_project_from_cwd()
        if not project:
            fail(
                "Error: No project specified.",
                hint="Use: bloon audit PROJECT or bloon audit -p PROJECT",
            )

    # Get all open tasks for project
    tasks = list_tasks(
        conn,
        project=project,
        include_done=False,
        include_archived=False,
    )

    from bloon.staleness import is_stale as check_stale

    issues = []

    for task in tasks:
        task_issues = []

        # Check for missing done_when
        if not task.get("done_when"):
            task_issues.append("missing_done_when")

        # Check for no context (no description AND no comments) on important tasks
        if task.get("status") == "in_progress" or task.get("priority", 2) <= 1:
            if not task.get("description"):
                comments = get_comments(conn, task["id"])
                if not comments:
                    task_issues.append("no_context")

        # Check for stale tasks using priority-aware thresholds
        if task.get("updated_at"):
            priority = task.get("priority", 2)
            if check_stale(task["updated_at"], priority):
                task_issues.append("stale")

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
                f"[yellow]Audit found issues in {project}[/yellow] "
                f"({len(issues)}/{len(tasks)} tasks)"
            )
            console.print()

            # Group by issue type for summary
            missing_done_when = [i for i in issues if "missing_done_when" in i["issues"]]
            no_context = [i for i in issues if "no_context" in i["issues"]]
            stale = [i for i in issues if "stale" in i["issues"]]

            if missing_done_when:
                console.print(f"[bold]Missing done_when ({len(missing_done_when)}):[/bold]")
                for i in missing_done_when[:5]:
                    console.print(f"  {i['id']}: {escape(i['title'][:50])}")
                if len(missing_done_when) > 5:
                    console.print(f"  ... and {len(missing_done_when) - 5} more")
                console.print()

            if no_context:
                console.print(
                    f"[bold]No context - no description or comments ({len(no_context)}):[/bold]"
                )
                for i in no_context[:5]:
                    console.print(f"  {i['id']}: {escape(i['title'][:50])}")
                if len(no_context) > 5:
                    console.print(f"  ... and {len(no_context) - 5} more")
                console.print()

            if stale:
                console.print(
                    f"[bold]Stale tasks - exceeded priority threshold ({len(stale)}):[/bold]"
                )
                for i in stale[:5]:
                    console.print(f"  {i['id']}: {escape(i['title'][:50])}")
                if len(stale) > 5:
                    console.print(f"  ... and {len(stale) - 5} more")

    # Exit 1 if issues found
    if issues:
        sys.exit(1)


def display_tree_from(
    conn,
    root_id: str | None = None,
    project: str | None = None,
    include_done: bool = False,
    show_refs: bool = True,
    max_depth: int | None = None,
    highlight: str | None = None,
):
    """Display task tree starting from root or filtering by project.

    Args:
        conn: Database connection
        root_id: If provided, show subtree from this task
        project: If provided, filter to this project
        include_done: Include completed/archived tasks
        show_refs: Show external references inline
        max_depth: Limit tree depth (None = unlimited)
        highlight: Task ID to highlight (e.g., recently focused)
    """
    # Get tasks
    tasks = list_tasks(
        conn,
        project=project,
        include_done=include_done,
        include_archived=include_done,
    )

    if not tasks:
        console.print("[dim]No tasks found[/dim]")
        return

    # If --from specified, filter to that subtree
    if root_id:
        root_task = get_task(conn, root_id)
        if not root_task:
            fail(f"Task {root_id} not found")

        # Get all descendants using existing tasks list
        descendants = get_all_descendants(conn, root_id, tasks)
        descendant_ids = {d["id"] for d in descendants}
        all_ids = {root_id} | descendant_ids
        tasks = [t for t in tasks if t["id"] in all_ids]

        if not tasks:
            console.print("[dim]No tasks found in subtree[/dim]")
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

    # Batch-fetch refs and expectations for all tasks
    task_refs = {}
    task_expectations = {}
    if show_refs:
        for task in tasks:
            task_refs[task["id"]] = get_refs(conn, task["id"])
            task_expectations[task["id"]] = get_expectations(conn, task["id"])

    # Build tree for each project
    projects = {}
    for task in roots:
        proj = task["project"]
        if proj not in projects:
            projects[proj] = []
        projects[proj].append(task)

    def add_task_to_tree(tree_node, task, current_depth=0):
        """Recursively add task and its children to tree."""
        status_icon = get_task_status_icon(task, conn)
        priority_color = {0: "red", 1: "yellow", 2: "white", 3: "dim"}.get(
            task["priority"], "white"
        )

        # Build label with task ID and title
        task_id_display = task["id"]
        if highlight and task["id"] == highlight:
            task_id_display = f"[bold underline]{task['id']}[/bold underline]"
        else:
            task_id_display = f"[{priority_color}]{task['id']}[/{priority_color}]"

        label = f"{status_icon} {task_id_display} {escape(task['title'])}"

        # Add refs if showing
        if show_refs:
            refs = task_refs.get(task["id"], [])
            expectations = task_expectations.get(task["id"])
            ref_str = format_refs_compact(refs, expectations)
            if ref_str:
                label += f" [cyan]{escape(ref_str)}[/cyan]"

        if task["tags"]:
            label += f" [dim]\\[{escape(format_tags(task['tags']))}][/dim]"

        child_node = tree_node.add(label)

        # Add children (respect depth limit)
        if max_depth is None or current_depth < max_depth:
            if task["id"] in children_map:
                for child in children_map[task["id"]]:
                    add_task_to_tree(child_node, child, current_depth + 1)

    # Create tree for each project
    for proj_name in sorted(projects.keys()):
        proj_tree = Tree(f"[bold blue]{escape(proj_name)}[/bold blue]")
        for task in projects[proj_name]:
            add_task_to_tree(proj_tree, task)
        console.print(proj_tree)
        console.print()


@main.command()
@click.argument("task_id_arg", type=TASK_ID, required=False, default=None)
@click.option("-p", "--project", help="Filter by project (default: auto-detect from cwd)")
@click.option("--global", "show_global", is_flag=True, help="Show all projects")
@click.option(
    "--all",
    "show_all",
    is_flag=True,
    help="Include done/archived tasks (done children are hidden without it)",
)
@click.option("--from", "from_task", type=TASK_ID, help="Show subtree from this task")
@click.option("--no-refs", is_flag=True, help="Hide external references")
@click.option("--depth", type=int, help="Limit tree depth")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def tree(task_id_arg, project, show_global, show_all, from_task, no_refs, depth, json_output):
    """Display tasks in a tree hierarchy.

    Shows task hierarchies with status icons and optional external references.
    Pass a task ID to focus on a subtree, or use --from.

    By default, shows tasks for the current project (detected from cwd).
    Use --global to show all projects.

    \b
    Status icons:
      V  done (green)
      >  in progress (cyan)
      x  blocked (red)
      o  open (dim)

    \b
    Examples:
      bloon tree                    # Show current project's tasks
      bloon tree bl-75              # Show subtree starting at bl-75
      bloon tree --global           # Show all projects
      bloon tree -p myproject       # Filter to specific project
      bloon tree --from bl-75       # Show subtree (flag form)
      bloon tree bl-75 --all        # Include done children
      bloon tree --depth 1          # Show only top-level tasks
      bloon tree --no-refs          # Hide external references
      bloon tree --json             # JSON output for scripting
    """
    # Accept task ID as positional arg or --from flag
    if task_id_arg and from_task:
        fail("Specify task ID as argument or --from, not both")
    if task_id_arg:
        from_task = task_id_arg
    from bloon.config import get_project_from_cwd

    conn = get_db()

    # Auto-detect project from cwd unless --global, -p, or --from specified
    effective_project = project
    if not project and not show_global and not from_task:
        effective_project = get_project_from_cwd()
        if not effective_project and not json_output:
            console.print("[yellow]No project detected from current directory.[/yellow]")
            console.print("[dim]Use --global to show all projects, or -p to specify one.[/dim]")
            return

    # If --from specified without project, use the task's project
    if from_task and not project and not show_global:
        root_task = get_task(conn, from_task)
        if root_task:
            effective_project = root_task.get("project")

    # Get tasks
    tasks = list_tasks(
        conn,
        project=effective_project,
        include_done=show_all,
        include_archived=show_all,
    )

    if not tasks:
        if json_output:
            click.echo(json.dumps({"tasks": []}))
        else:
            console.print("[dim]No tasks found[/dim]")
        return

    # If --from specified, filter to that subtree
    if from_task:
        root_task = get_task(conn, from_task)
        if not root_task:
            if json_output:
                click.echo(json.dumps({"error": f"Task {from_task} not found"}), err=True)
            else:
                error_console.print(f"[red]Task {from_task} not found[/red]")
            sys.exit(1)

        # Get all descendants using existing tasks list
        descendants = get_all_descendants(conn, from_task, tasks)
        descendant_ids = {d["id"] for d in descendants}
        all_ids = {from_task} | descendant_ids
        tasks = [t for t in tasks if t["id"] in all_ids]

        if not tasks:
            if json_output:
                click.echo(json.dumps({"tasks": []}))
            else:
                console.print("[dim]No tasks found in subtree[/dim]")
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

    # Batch-fetch refs and expectations for all tasks
    task_refs = {}
    task_expectations = {}
    if not no_refs:
        for task in tasks:
            task_refs[task["id"]] = get_refs(conn, task["id"])
            task_expectations[task["id"]] = get_expectations(conn, task["id"])

    # JSON output
    if json_output:

        def build_json_tree(task, current_depth=0):
            """Recursively build JSON tree structure."""
            refs = task_refs.get(task["id"], [])
            expectations = task_expectations.get(task["id"])

            task_json = {
                "id": task["id"],
                "title": task["title"],
                "status": task["status"],
                "priority": task["priority"],
                "refs": [{"type": r["ref_type"], "value": r["ref_value"]} for r in refs],
                "done_when": task.get("done_when"),
                "expectations": expectations,
                "children": [],
            }

            # Add children (respect depth limit)
            if depth is None or current_depth < depth:
                if task["id"] in children_map:
                    for child in children_map[task["id"]]:
                        task_json["children"].append(build_json_tree(child, current_depth + 1))

            return task_json

        output = {"tasks": []}
        for task in roots:
            output["tasks"].append(build_json_tree(task))

        click.echo(json.dumps(output, indent=2))
        return

    # Get worktree focus info for tasks focused in other worktrees
    wt_focus_info = {}
    try:
        from bloon.cli.status import get_worktree_focus_info

        wt_focus_info = get_worktree_focus_info(conn)
    except Exception:
        pass  # Fail silently if worktree detection fails

    # Build tree for each project
    projects = {}
    for task in roots:
        proj = task["project"]
        if proj not in projects:
            projects[proj] = []
        projects[proj].append(task)

    def add_task_to_tree(tree_node, task, current_depth=0):
        """Recursively add task and its children to tree."""
        status_icon = get_task_status_icon(task, conn)
        priority_color = {0: "red", 1: "yellow", 2: "white", 3: "dim"}.get(
            task["priority"], "white"
        )

        label = (
            f"{status_icon} [{priority_color}]{task['id']}[/{priority_color}] "
            f"{escape(task['title'])}"
        )

        # Add refs if showing
        if not no_refs:
            refs = task_refs.get(task["id"], [])
            expectations = task_expectations.get(task["id"])
            ref_str = format_refs_compact(refs, expectations)
            if ref_str:
                label += f" [cyan]{escape(ref_str)}[/cyan]"

        if task["tags"]:
            label += f" [dim]\\[{escape(format_tags(task['tags']))}][/dim]"

        # Add worktree annotation if focused in another worktree
        if task["id"] in wt_focus_info:
            wt_name = wt_focus_info[task["id"]]["worktree_name"]
            label += f" [yellow]\\[{escape(wt_name)}][/yellow]"

        child_node = tree_node.add(label)

        # Add children (respect depth limit)
        if depth is None or current_depth < depth:
            if task["id"] in children_map:
                for child in children_map[task["id"]]:
                    add_task_to_tree(child_node, child, current_depth + 1)

    # Create tree for each project
    for proj_name in sorted(projects.keys()):
        proj_tree = Tree(f"[bold blue]{escape(proj_name)}[/bold blue]")
        for task in projects[proj_name]:
            add_task_to_tree(proj_tree, task)
        console.print(proj_tree)
        console.print()
    console.print("[dim]Status: V done  > in progress  x blocked  o open[/dim]")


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


def _context_linear_fields_omitted(issue: dict) -> bool:
    """Whether Markdown drops any fields from a successful Linear result."""
    fields = {"identifier", "title", "state", "priority", "description", "comments"}
    if issue.keys() - fields or any(key in issue and not issue[key] for key in fields):
        return True
    state = issue.get("state")
    if isinstance(state, dict) and "name" in state and len(state) > 1:
        return True
    return any(
        isinstance(comment, dict)
        and (
            ("body" in comment and bool(comment.keys() - {"body", "createdAt"}))
            or len(comment.get("createdAt") or "") > 16
        )
        for comment in issue.get("comments", ())
    )


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option("--json", "json_output", is_flag=True, default=True, help="Output as JSON (default)")
@click.option(
    "--markdown", "markdown_output", is_flag=True, help="Output as Markdown for AI consumption"
)
def context(task_id, json_output, markdown_output):
    """Load a task, its comments, attached brief, refs, and linked Linear issues.

    Lists all attachments, inlines eligible primary text, and gives retrieval
    instructions for omitted material. JSON keys: task (with ordered refs),
    comments, external, attachments, primary_attachment, omissions.
    """
    from contextlib import closing
    from dataclasses import asdict

    from bloon.view.markdown_out import render_primary_attachment
    from bloon.view.payload import attachment_loader, build_attachments
    from bloon.view.safety import strip_terminal_sequences

    db_path = get_db_path()
    with closing(get_db()) as conn, conn:
        conn.execute("BEGIN")
        task = get_task(conn, task_id)
        if not task:
            fail(f"Task {task_id} not found")

        actual_id = task["id"]
        comments = get_comments(conn, actual_id)
        refs = get_refs(conn, actual_id)
        attachments, primary = build_attachments(conn, actual_id, db_path)
        brief = render_primary_attachment(
            primary, attachment_loader(conn, db_path), include_fallback=False
        )
        has_subtasks, has_links, has_aliases = conn.execute(
            """
            SELECT EXISTS(SELECT 1 FROM tasks WHERE parent_id = :id),
                   EXISTS(SELECT 1 FROM task_links
                          WHERE source_task_id = :id OR target_task_id = :id),
                   EXISTS(SELECT 1 FROM task_aliases WHERE new_id = :id)
            """,
            {"id": actual_id},
        ).fetchone()
        if markdown_output:
            blockers = _blocker_citations(conn, task["blocked_by"]) if task["blocked_by"] else None
            parent = _task_citation(conn, task["parent_id"]) if task["parent_id"] else None

    omissions: list[dict[str, str]] = []

    def omit(material: str, reason: str, command: str, *, diagnostic: str | None = None) -> None:
        entry = {"material": material, "reason": reason, "command": command}
        if diagnostic:
            entry["diagnostic"] = diagnostic
        omissions.append(entry)

    for attachment in attachments:
        selected = brief if attachment is primary else None
        if selected is not None and selected.text is not None:
            continue
        export = f"bloon attachment export {attachment.hash} DEST"
        material = f"Attachment content ({attachment.display_name})"
        if attachment.status == "missing" or (selected is not None and not selected.available):
            diagnostic = (
                "bloon verify --attachments"
                if attachment.status == "missing"
                else f"bloon attachment list {actual_id} --json"
            )
            omit(material, "Unavailable locally", export, diagnostic=diagnostic)
        elif selected is not None and selected.reason:
            omit(material, selected.reason, export)
        elif primary is None:
            omit(material, "No brief is marked primary", export)
        else:
            omit(material, "Only primary content is eligible for inlining", export)

    show_details = f"bloon show {actual_id} --json"
    if task["parent_id"]:
        omit(
            "Parent task details",
            "Only a parent reference is included",
            f"bloon read {task['parent_id']} --markdown",
        )
    if has_subtasks:
        omit("Subtasks and progress", "Only the requested task is loaded", show_details)
    if has_links:
        omit("Task links", "Typed links are outside the context output", show_details)
    if has_aliases:
        omit("Former task IDs", "Only the current ID is shown", show_details)
    context_json = f"bloon context {actual_id} --json"
    if markdown_output:
        if any(task.get(key) for key in ("created_at", "updated_at", "completed_at")):
            omit("Task timestamps", "Markdown shows scheduling dates only", context_json)
        if any(task.get(key) for key in (*CLAIM_FIELDS, "created_in_session")):
            omit("Task claim and session metadata", "Markdown omits these fields", context_json)
        if comments:
            omit(
                "Comment IDs and full timestamps", "Markdown shows time to the minute", context_json
            )
        if any(ref.get("description") for ref in refs):
            omit(
                "Reference descriptions", "Markdown lists reference values and labels", context_json
            )

    # External lookups may block; the local snapshot is already closed.
    external = {}
    for ref in refs:
        value = ref["ref_value"]
        if ref["ref_type"] == "linear":
            key = f"linear:{value}"
            issue = external[key] = fetch_linear_issue(value)
            if "error" in issue:
                retry = context_json
                if issue["error"] != "linearis CLI not found" and re.fullmatch(
                    r"[a-zA-Z0-9][a-zA-Z0-9_-]*", value
                ):
                    retry = f"linearis issues read {shlex.quote(value)}"
                omit(f"Linear issue {value}", "Fetch failed", retry)
            elif markdown_output and _context_linear_fields_omitted(issue):
                omit(
                    f"Full Linear result for {value}",
                    "Markdown shows selected fields",
                    context_json,
                )
        elif ref["ref_type"] == "github":
            qualified = re.fullmatch(
                r"([\w.-]+/[\w.-]+)#([0-9]+)", value, flags=re.ASCII
            ) or re.fullmatch(
                r"https://github\.com/([\w.-]+/[\w.-]+)/issues/([0-9]+)", value, flags=re.ASCII
            )
            if qualified:
                repo, number = qualified.groups()
                omit(
                    f"GitHub issue {value}",
                    "Body is not fetched",
                    f"gh issue view {number} --repo={repo}",
                )
            elif re.fullmatch(r"#?[0-9]+", value):
                omit(
                    f"GitHub issue {value}",
                    "Supply the repository as OWNER/REPO to fetch the body",
                    f"gh issue view {value.lstrip('#')} --repo OWNER/REPO",
                )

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
            output_lines.append(f"**Tags:** {format_tags(task['tags'])}")
        if blockers is not None:
            output_lines.append(f"**Blocked by:** {blockers}")
        if parent is not None:
            output_lines.append(f"**Parent:** {parent}")
        if task.get("done_when"):
            output_lines.append(f"**Done when:** {task['done_when']}")

        # Description section
        if task["description"]:
            output_lines.append("")
            output_lines.append("## Description")
            output_lines.append("")
            output_lines.append(task["description"])

        # References section
        if refs:
            output_lines.append("")
            output_lines.append("## References")
            output_lines.append("")
            for ref in refs:
                label = f" ({ref['label']})" if ref["label"] else ""
                output_lines.append(f"- [{ref['ref_type']}] {ref['ref_value']}{label}")

        if brief is not None:
            output_lines.extend(
                [
                    "",
                    f"## {strip_terminal_sequences(brief.section.title)}",
                    "",
                    strip_terminal_sequences(brief.section.body),
                ]
            )
        others = [attachment for attachment in attachments if attachment is not primary]
        if others:
            output_lines.extend(["", "## Attachments", ""])
            if primary is None:
                output_lines.extend(
                    [
                        "No brief is marked primary. To designate a file, use "
                        f"`bloon attachment add {actual_id} FILE --primary`.",
                        "",
                    ]
                )
            for attachment in others:
                parts = [
                    f"`{attachment.display_name}`",
                    attachment.size_display,
                    f"`{attachment.hash}`",
                ]
                if attachment.label:
                    parts.append(f"label: {attachment.label}")
                output_lines.append(
                    " ".join(strip_terminal_sequences("- " + " · ".join(parts)).split())
                )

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

        if omissions:
            if output_lines[-1] != "":
                output_lines.append("")
            output_lines.extend(["## Omissions", ""])
            for entry in omissions:
                detail = f"{entry['material']} — {entry['reason']}"
                line = f"- {' '.join(strip_terminal_sequences(detail).split())}. "
                if diagnostic := entry.get("diagnostic"):
                    line += f"Check with `{diagnostic}`. After recovery, use `{entry['command']}`."
                else:
                    line += f"Use `{entry['command']}`."
                output_lines.append(line)
        click.echo("\n".join(output_lines))
    else:
        # Output as JSON (default)
        output = {
            "task": task_to_dict(task, refs),
            "comments": [
                {
                    "id": c["id"],
                    "body": c["body"],
                    "created_at": normalize_datetime(c["created_at"]),
                }
                for c in comments
            ],
            "external": external,
            "attachments": [
                {
                    **asdict(attachment),
                    "added_at": attachment.added_at.isoformat() if attachment.added_at else None,
                    "is_primary": attachment is primary,
                }
                for attachment in attachments
            ],
            "primary_attachment": (
                {
                    "hash": primary.hash,
                    "text": strip_terminal_sequences(brief.text)
                    if brief.text is not None
                    else None,
                    "available": brief.available,
                }
                if primary is not None
                else None
            ),
            "omissions": omissions,
        }
        click.echo(json.dumps(output, indent=2))


@main.command()
@click.argument("external_id")  # e.g., PROJ-9008
@click.option("--create", is_flag=True, help="Create shadow if not found")
@click.option("--focus", is_flag=True, help="Set focus to found shadow")
@click.option("--quiet", "-q", is_flag=True, help="Output only task ID (for scripting)")
@click.option(
    "-p", "--project", help="Project name (for --create, auto-detected from team if not provided)"
)
@click.option("--prefix", type=PROJECT_PREFIX, help="Project prefix (only used if project is new)")
@click.option("-t", "--title", help="Override title (default: fetched from Linear)")
@click.option("--description", "--desc", help="Task description (for --create)")
@click.option(
    "--note",
    hidden=True,
    expose_value=False,
    callback=_note_not_an_option,
    is_eager=True,
)
@click.option("--force", is_flag=True, help="Create even if shadow already exists")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def shadow(
    external_id,
    create,
    focus,
    quiet,
    project,
    prefix,
    title,
    description,
    force,
    json_output,
):
    """Find or create a shadow task for an external issue.

    By default, looks up existing shadow for the given external ID (Linear or GitHub).
    Supports partial matching - searching for "9010" will find "PROJ-9010".

    Examples:
        bloon shadow PROJ-9008           # Find shadow for PROJ-9008
        bloon shadow PROJ-9008 --quiet   # Output just task ID
        bloon shadow PROJ-9008 --focus   # Find and set focus
        bloon shadow PROJ-9008 --create  # Create if not found
        bloon shadow 2082                 # Partial match
    """
    from bloon.external_pm import find_shadow_for_external_id, search_shadows_by_external_id

    conn = get_db()

    # First try exact match
    existing_shadow = find_shadow_for_external_id(conn, external_id, "linear")
    if not existing_shadow:
        # Try github
        existing_shadow = find_shadow_for_external_id(conn, external_id, "github")

    # If no exact match, try partial matching
    matches = []
    if not existing_shadow:
        matches = search_shadows_by_external_id(conn, external_id)
        if len(matches) == 1:
            existing_shadow = matches[0][0]  # task_id
            external_id = matches[0][2]  # actual ref_value for display

    if existing_shadow:
        task = get_task(conn, existing_shadow)
        if not task:
            fail(f"Error: Shadow task {existing_shadow} not found in database")

        # Handle focus flag
        if focus:
            set_focus_for_cwd(conn, existing_shadow)
            # Update session state if in a Claude session
            if os.environ.get("CLAUDE_SESSION_ID"):
                update_session_state(
                    focused_task=existing_shadow,
                    focus={
                        "issue": existing_shadow,
                        "title": task["title"],
                        "started_at": datetime.now().isoformat(),
                    },
                )

        # Output format
        if quiet:
            click.echo(existing_shadow)
        elif json_output:
            task_refs = get_refs(conn, existing_shadow)
            output = task_to_dict(task, task_refs)
            output["found"] = True
            if focus:
                output["focused"] = True
            click.echo(json.dumps(output, indent=2))
        else:
            console.print(f"[green]{existing_shadow}[/green]: {escape(task['title'])}")
            console.print(f"  [dim]Status: {task['status']} | Project: {task['project']}[/dim]")
            if focus:
                console.print(f"  [cyan]Focus set to {existing_shadow}[/cyan]")
        return

    # Multiple matches - show them all
    if len(matches) > 1:
        if json_output:
            output = {
                "found": False,
                "multiple_matches": [
                    {"task_id": m[0], "ref_type": m[1], "ref_value": m[2]} for m in matches
                ],
            }
            click.echo(json.dumps(output, indent=2))
        else:
            console.print(f"[yellow]Multiple shadows match '{external_id}':[/yellow]")
            for task_id, ref_type, ref_value in matches:
                task = get_task(conn, task_id)
                if task:
                    console.print(
                        f"  {task_id}: {escape(task['title'])} "
                        f"\\[{escape(ref_type)}:{escape(ref_value)}]"
                    )
            console.print("[dim]Use the full external ID to select one[/dim]")
        sys.exit(1)

    # No shadow found
    if not create:
        if quiet:
            sys.exit(1)
        elif json_output:
            click.echo(json.dumps({"found": False, "external_id": external_id}))
            sys.exit(1)
        else:
            fail(f"No shadow found for {external_id}", hint="Use --create to create one")

    # --- Creation mode (--create flag) ---

    # For creation, we need a valid Linear ID format
    linear_id = external_id

    # Auto-detect project from Linear team if not provided
    if not project:
        # Extract team prefix from linear_id (e.g., "PROJ" from "PROJ-9008")
        if "-" not in linear_id:
            fail(f"Error: Invalid Linear ID format '{linear_id}'. Expected format: TEAM-123")

        team_prefix = linear_id.split("-")[0].upper()
        project = get_project_for_linear_team(team_prefix)

        if not project:
            fail(
                f"Error: No project found with Linear team '{team_prefix}'",
                hint="To configure a project for this team, add to project-config.yaml:\n"
                "  task:\n    external:\n      linear:\n"
                f"        team: {team_prefix}",
            )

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
                fail(f"Error fetching Linear issue: {result.stderr.strip()}")

            import json as json_module

            issue_data = json_module.loads(result.stdout)
            linear_title = issue_data.get("title", "")
            if not linear_title:
                fail(f"Error: Could not get title from Linear issue {linear_id}")
            title = f"Shadow: {linear_title}"
        except subprocess.TimeoutExpired:
            fail(f"Error: Timeout fetching Linear issue {linear_id}")
        except FileNotFoundError:
            fail("Error: linearis CLI not found. Install it or provide --title")
        except json.JSONDecodeError:
            fail(f"Error: Could not parse Linear response for {linear_id}")

    # Register the project only now, so a failed create leaves no side effects
    ensure_project_exists(conn, project, prefix)

    # Get defaults
    priority = get_default_priority()
    owner = get_default_owner()

    # Auto-capture session info from environment
    session_id, session_source = detect_session_info()

    # Capture which session created this task (for history provenance)
    created_in_session = os.environ.get("CLAUDE_SESSION_ID")

    task = create_task_with_next_id(
        conn,
        title=title,
        project=project,
        priority=priority,
        owner=owner,
        description=description,
        session_id=session_id,
        session_source=session_source,
        created_in_session=created_in_session,
    )
    task_id = task["id"]

    # Add linear ref
    add_ref(conn, task_id, "linear", linear_id)

    # Handle focus flag for newly created task
    if focus:
        set_focus_for_cwd(conn, task_id)
        if os.environ.get("CLAUDE_SESSION_ID"):
            update_session_state(
                focused_task=task_id,
                focus={
                    "issue": task_id,
                    "title": task["title"],
                    "started_at": datetime.now().isoformat(),
                },
            )

    if quiet:
        click.echo(task_id)
    elif json_output:
        task_refs = get_refs(conn, task_id)
        output = task_to_dict(task, task_refs)
        output["created"] = True
        if focus:
            output["focused"] = True
        click.echo(json.dumps(output, indent=2))
    else:
        console.print(
            f"Created [green]{task_id}[/green]: {escape(title)} [dim]\\[{escape(project)}][/dim]"
        )
        console.print(f"  Linked to [cyan]linear:{linear_id}[/cyan]")
        if focus:
            console.print(f"  [cyan]Focus set to {task_id}[/cyan]")


@main.command()
@click.option("-p", "--project", help="Project to sync (auto-detected from cwd if not provided)")
@click.option(
    "--status",
    "status_opt",
    default="in_progress",
    type=click.Choice(["in_progress", "todo", "all"], case_sensitive=False),
    help="Filter external issues by status",
)
@click.option("--create", is_flag=True, help="Auto-create shadows for unshadowed issues")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def sync(project, status_opt, create, json_output):
    """Sync shadows with external PM system.

    Checks for:
    - Assigned issues without shadows (unshadowed)
    - Shadows where external issue is done (stale)

    Use at session start to see what needs attention.

    Example:
        bloon sync -p product              # Check sync status
        bloon sync -p product --create     # Auto-create missing shadows
        bloon sync --status all            # Include todo items
    """
    from bloon.config import get_project_from_cwd, get_project_settings
    from bloon.external_pm import (
        find_stale_shadows,
        get_external_pm_config,
        get_unshadowed_issues,
    )

    conn = get_db()

    # Auto-detect project from cwd if not provided
    if not project:
        project = get_project_from_cwd()
        if not project:
            if json_output:
                err = {"error": "no_project", "message": "No project specified and none detected"}
                click.echo(json.dumps(err))
            else:
                console.print(
                    "[red]Error: No project specified and none detected from cwd. "
                    "Use -p/--project.[/red]"
                )
            sys.exit(1)

    # Get project settings and external PM config
    settings = get_project_settings(project)
    pm_config = get_external_pm_config(settings)

    if not pm_config:
        if json_output:
            click.echo(json.dumps({"error": "no_external_pm", "project": project}), err=True)
        else:
            console.print(f"[yellow]No external PM configured for project '{project}'[/yellow]")
        sys.exit(0)

    # Determine status filter
    status_filter = None if status_opt == "all" else status_opt

    # Get unshadowed issues (with error handling)
    unshadowed_result = get_unshadowed_issues(conn, pm_config, status_filter)

    # Get stale shadows (project-scoped)
    stale_result = find_stale_shadows(conn, pm_config, project=project)

    # Check for adapter errors
    has_error = not unshadowed_result.success or not stale_result.success

    if json_output:
        result = {
            "project": project,
            "pm_type": pm_config.pm_type,
        }

        if unshadowed_result.success:
            result["unshadowed"] = [
                {"id": i.id, "title": i.title, "status": i.status} for i in unshadowed_result.issues
            ]
        else:
            result["unshadowed_error"] = {
                "message": unshadowed_result.error,
                "type": unshadowed_result.error_type,
            }

        if stale_result.success or stale_result.stale:  # Include partial results
            result["stale"] = [
                {"task_id": t[0], "external_id": t[1], "external_status": t[2]}
                for t in stale_result.stale
            ]
            result["stale_checked"] = stale_result.checked_count
            if stale_result.skipped_count > 0:
                result["stale_skipped"] = stale_result.skipped_count
        if stale_result.error:
            result["stale_error"] = {
                "message": stale_result.error,
                "type": stale_result.error_type,
            }

        if has_error:
            result["error"] = "external_pm_unavailable"

        click.echo(json.dumps(result, indent=2))

        # Exit non-zero if adapter failed completely
        if not unshadowed_result.success:
            sys.exit(1)
    else:
        console.print(f"[bold]Sync status for {project}[/bold] ({pm_config.pm_type})")
        console.print()

        # Handle unshadowed issues
        if not unshadowed_result.success:
            error_console.print(f"[red]Error querying external PM:[/red] {unshadowed_result.error}")
            error_console.print("[dim]Cannot determine unshadowed issues[/dim]")
        elif unshadowed_result.issues:
            console.print(f"[yellow]Unshadowed issues ({len(unshadowed_result.issues)}):[/yellow]")
            for issue in unshadowed_result.issues:
                console.print(f"  • {escape(issue.id)}: {escape(issue.title[:60])}...")

            if create:
                console.print()
                for issue in unshadowed_result.issues:
                    title = f"Shadow: {issue.title}"
                    task = create_task_with_next_id(
                        conn,
                        title=title,
                        project=project,
                        priority=get_default_priority(),
                        owner=get_default_owner(),
                    )
                    task_id = task["id"]
                    add_ref(conn, task_id, pm_config.pm_type, issue.id)
                    conn.commit()  # Commit each shadow creation
                    console.print(f"  [green]Created {task_id}[/green] → {issue.id}")
            else:
                console.print()
                console.print("[dim]Use --create to auto-create shadows[/dim]")
        else:
            console.print("[green]All assigned issues have shadows[/green]")

        # Handle stale shadows
        if stale_result.stale:
            console.print()
            console.print(f"[yellow]Stale shadows ({len(stale_result.stale)}):[/yellow]")
            for task_id, external_id, external_status in stale_result.stale:
                console.print(f"  • {task_id} → {external_id} (external: {external_status})")
            console.print()
            console.print("[dim]Consider closing these tasks with 'bloon done <task>'[/dim]")

        if stale_result.skipped_count > 0:
            console.print()
            skipped = stale_result.skipped_count
            console.print(f"[dim]Note: {skipped} shadows not checked (cap reached)[/dim]")

        if stale_result.error:
            console.print()
            console.print(f"[yellow]Warning:[/yellow] {stale_result.error}")

        if unshadowed_result.success and not unshadowed_result.issues and not stale_result.stale:
            console.print("[green]Everything in sync![/green]")

        # Exit non-zero if adapter failed completely
        if not unshadowed_result.success:
            sys.exit(1)
