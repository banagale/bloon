"""Bloon CLI - Work queue commands."""

import json
import sqlite3
import sys

import click
from rich.markup import escape

from bloon.cli.common import (
    TASK_ID,
    confirm_or_fail,
    console,
    error_console,
    fail,
    get_db,
    normalize_datetime,
)
from bloon.cli.main import main
from bloon.config import get_project_from_cwd, get_worktree_from_cwd
from bloon.db import (
    get_project,
    get_subtasks,
    get_task,
    queue_add,
    queue_clear,
    queue_count,
    queue_list,
    queue_next,
    queue_remove,
    queue_reorder,
    queue_set,
)


@main.group()
def queue():
    """Manage the work queue.

    The work queue persists "what to work on next" across context loss.
    Queue items are task references - add tasks with 'queue add'.

    By default, queue commands auto-detect the current project from the
    working directory. Use --global to see/manage the full queue across
    all projects.

    \b
    Examples:
        bloon queue add pd-125        # Add task to queue
        bloon queue add pd-127 --top  # Add at front of queue
        bloon queue list              # Show queue (current project)
        bloon queue list --global     # Show full queue (all projects)
        bloon queue next              # Get next actionable task
        bloon queue remove pd-125     # Remove from queue
        bloon queue clear             # Clear current project's queue
    """
    pass


@queue.command("add")
@click.argument("task_ids", nargs=-1, type=TASK_ID)
@click.option("--top", "--front", is_flag=True, help="Add at front of queue (position 0)")
@click.option(
    "--from-subtasks",
    "from_subtasks",
    help="Add all open subtasks of this parent task",
)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def queue_add_cmd(task_ids, top, from_subtasks, json_output):
    """Add tasks to the work queue.

    \b
    Examples:
        bloon queue add pd-125              # Add one task
        bloon queue add pd-125 pd-127       # Add multiple in order
        bloon queue add pd-127 --top        # Add at front
        bloon queue add --from-subtasks pd-120  # Add all open subtasks
    """
    conn = get_db()

    # Detect worktree for queue scoping - only apply when tasks belong
    # to the cwd project, to avoid cross-project worktree leaking
    detected_project = get_project_from_cwd()
    worktree_id = get_worktree_from_cwd() if detected_project else None

    # Resolve task list
    ids_to_add = list(task_ids)
    if from_subtasks:
        parent = get_task(conn, from_subtasks)
        if not parent:
            fail(f"Task {from_subtasks} not found", json_output=json_output)
        subtasks = get_subtasks(conn, from_subtasks)
        open_subs = [s for s in subtasks if s["status"] == "open"]
        open_subs.sort(key=lambda s: (s["priority"], s["created_at"]))
        ids_to_add.extend(s["id"] for s in open_subs)

    if not ids_to_add:
        fail("No tasks to add", json_output=json_output, style="yellow")

    added = []
    failed = []
    for tid in ids_to_add:
        try:
            # Only stamp worktree when task belongs to cwd project
            task = get_task(conn, tid)
            task_wt = worktree_id if task and task.get("project") == detected_project else None
            queue_add(conn, tid, top=top, worktree_id=task_wt)
            title = task["title"] if task else tid
            task_project = task.get("project") if task else None
            position = _view_index(conn, tid, task_project, task_wt)
            added.append(
                {
                    "task_id": tid,
                    "title": title,
                    "position": position,
                    "project": task_project,
                    "other_project": bool(
                        task_project and detected_project and task_project != detected_project
                    ),
                }
            )
        except ValueError as e:
            failed.append({"task_id": tid, "error": str(e)})
            if not json_output:
                error_console.print(f"[red]{escape(str(e))}[/red]")

    if json_output:
        # One aggregated document, never several concatenated docs.
        output = {
            "added": added,
            "failed": failed,
            "queue_size": queue_count(conn, worktree_id=worktree_id),
        }
        click.echo(json.dumps(output, indent=2))
    else:
        for item in added:
            pos_str = "front" if item["position"] == 0 else f"position {item['position']}"
            project_note = f" of project {item['project']}" if item["project"] else ""
            console.print(
                f"[green]Added to queue[/green]{project_note} ({pos_str}): "
                f"{item['task_id']} - {escape(item['title'])}"
            )
            if item["other_project"]:
                console.print(
                    f"[dim]{item['task_id']} belongs to {item['project']}, not this directory's "
                    f"project ({detected_project}); see it with "
                    f"`bloon queue list -p {item['project']}` or `--global`.[/dim]"
                )

    # Nonzero exit on any failure (including partial failure of a multi-ID add).
    if failed:
        sys.exit(1)


@queue.command("remove")
@click.argument("task_id", type=TASK_ID)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def queue_remove_cmd(task_id, json_output):
    """Remove a task from the work queue."""
    conn = get_db()

    removed = queue_remove(conn, task_id)

    if json_output:
        output = {
            "task_id": task_id,
            "removed": removed,
            "queue_size": queue_count(conn),
        }
        click.echo(json.dumps(output, indent=2))
    else:
        if removed:
            console.print(f"[green]Removed from queue:[/green] {task_id}")
        else:
            error_console.print(f"[yellow]{task_id} was not in the queue[/yellow]")


@queue.command("list")
@click.option(
    "-p",
    "--project",
    help="Filter by project (default: auto-detect from cwd)",
)
@click.option(
    "-g",
    "--global",
    "show_global",
    is_flag=True,
    help="Show all projects",
)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def queue_list_cmd(project, show_global, json_output):
    """List tasks in the work queue.

    By default, auto-detects project from cwd and shows only that
    project's queue items. Use --global to see the full queue.

    \b
    Examples:
        bloon queue list              # Current project's queue
        bloon queue list --global     # Full queue (all projects)
        bloon queue list -p bloon     # Specific project's queue
    """
    conn = get_db()

    # Resolve project and worktree scope
    effective_project, worktree_id = _resolve_queue_scope(conn, project, show_global)

    items = queue_list(conn, project=effective_project, worktree_id=worktree_id)
    _renumber_view(items)

    if json_output:
        for item in items:
            if "added_at" in item:
                item["added_at"] = normalize_datetime(item["added_at"])
        click.echo(json.dumps(items, indent=2))
        return

    if not items:
        if effective_project:
            console.print(f"[dim]Queue is empty for project {effective_project}[/dim]")
        else:
            console.print("[dim]Queue is empty[/dim]")
        return

    # Build header
    if effective_project:
        header = f"Work Queue - {effective_project} ({len(items)} items)"
    else:
        header = f"Work Queue ({len(items)} items)"
    console.print(f"[bold]{header}:[/bold]\n")

    # Group by project when showing global view
    if not effective_project:
        _render_queue_grouped(conn, items)
    else:
        _render_queue_flat(conn, items)


@queue.command("next")
@click.option(
    "-p",
    "--project",
    help="Filter by project (default: auto-detect from cwd)",
)
@click.option(
    "-g",
    "--global",
    "show_global",
    is_flag=True,
    help="Search all projects",
)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def queue_next_cmd(project, show_global, json_output):
    """Get the next task to work on.

    Returns the first actionable task from the queue: open, unblocked, not
    deferred, without active children and not focused in another worktree.
    A queued umbrella yields its first ready descendant, at any depth.

    By default, auto-detects project from cwd and returns the next
    task for that project only.
    """
    conn = get_db()

    # Resolve project and worktree scope
    effective_project, worktree_id = _resolve_queue_scope(conn, project, show_global)

    from bloon.cli.status import get_tasks_focused_elsewhere

    task = queue_next(
        conn,
        project=effective_project,
        worktree_id=worktree_id,
        exclude=get_tasks_focused_elsewhere(conn),
    )

    if json_output:
        if task:
            output = dict(task)
            output["_hint"] = (
                f"Set in progress when starting work: bloon edit {task['id']} --status in_progress"
            )
            click.echo(json.dumps(output, indent=2))
        else:
            click.echo(json.dumps({"next": None}))
        return

    if not task:
        if effective_project:
            console.print(f"[dim]No next task in queue for project {effective_project}[/dim]")
        else:
            console.print("[dim]Queue is empty - no next task[/dim]")
        return

    task_id = task["id"]
    title = escape(task["title"])
    priority = f"P{task['priority']}"

    console.print(f"[bold]Next:[/bold] {task_id} - {title} ({priority})")

    if task.get("parent_id"):
        console.print(f"  [dim](subtask of {task['parent_id']})[/dim]")

    console.print(f"  [dim]Mark in progress: bloon edit {task_id} --status in_progress[/dim]")


@queue.command("clear")
@click.option(
    "-p",
    "--project",
    help="Clear queue for specific project (default: auto-detect from cwd)",
)
@click.option(
    "-g",
    "--global",
    "show_global",
    is_flag=True,
    help="Clear entire queue (all projects)",
)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option(
    "--yes", "-y", is_flag=True, help="Skip confirmation (required without a TTY and with --json)"
)
def queue_clear_cmd(project, show_global, json_output, yes):
    """Clear the work queue.

    By default, clears only the current project's queue items.
    Use --global to clear the entire queue across all projects.
    """
    conn = get_db()

    # Resolve project and worktree scope (fail closed for destructive operation)
    effective_project, worktree_id = _resolve_queue_scope(
        conn, project, show_global, allow_global_fallback=False
    )

    count = queue_count(conn, project=effective_project, worktree_id=worktree_id)

    if count == 0:
        if json_output:
            click.echo(json.dumps({"cleared": 0}))
        else:
            if effective_project:
                console.print(f"[dim]Queue is already empty for project {effective_project}[/dim]")
            else:
                console.print("[dim]Queue is already empty[/dim]")
        return

    if not yes:
        if effective_project:
            scope = f"{count} items for project {effective_project}"
        else:
            scope = f"{count} items"
        console.print(
            "[dim]Tip: 'bloon queue set <ids...>' atomically"
            " replaces the queue without clearing first.[/dim]"
        )
        if not confirm_or_fail(f"Clear {scope} from the queue?", "--yes"):
            console.print("[dim]Cancelled[/dim]")
            return

    cleared = queue_clear(conn, project=effective_project, worktree_id=worktree_id)

    if json_output:
        click.echo(json.dumps({"cleared": cleared}))
    else:
        if effective_project:
            console.print(f"[green]Cleared {cleared} items from {effective_project} queue[/green]")
        else:
            console.print(f"[green]Cleared {cleared} items from the queue[/green]")


@queue.command("set")
@click.argument("task_ids", nargs=-1, required=True, type=TASK_ID)
@click.option(
    "-p",
    "--project",
    help="Replace queue for specific project (default: auto-detect from cwd)",
)
@click.option(
    "-g",
    "--global",
    "show_global",
    is_flag=True,
    help="Replace entire queue (all projects)",
)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def queue_set_cmd(task_ids, project, show_global, json_output):
    """Replace the queue with the given tasks in order.

    By default, only replaces items for the current project, preserving
    other projects' queue items. Use --global to replace the entire queue.

    \b
    Examples:
        bloon queue set pd-125 pd-127 pd-130    # Set project queue
        bloon queue set pd-125 pd-127 --global  # Replace entire queue
    """
    conn = get_db()

    # Resolve project and worktree scope (fail closed for destructive operation)
    effective_project, worktree_id = _resolve_queue_scope(
        conn, project, show_global, allow_global_fallback=False
    )

    # The queue is not in task history, so print what this replaces: that
    # line is the recovery path if the replace was a mistake.
    previous = [
        row["task_id"]
        for row in queue_list(conn, project=effective_project, worktree_id=worktree_id)
    ]

    try:
        count = queue_set(
            conn,
            list(task_ids),
            project=effective_project,
            worktree_id=worktree_id,
        )
    except ValueError as e:
        fail(str(e), json_output=json_output)

    if json_output:
        items = queue_list(conn, project=effective_project, worktree_id=worktree_id)
        click.echo(json.dumps({"set": count, "items": items, "previous": previous}, indent=2))
    else:
        if effective_project:
            console.print(f"[green]Queue set with {count} items for {effective_project}:[/green]")
        else:
            console.print(f"[green]Queue set with {count} items:[/green]")
        for i, tid in enumerate(task_ids):
            task = get_task(conn, tid)
            console.print(f"  {i}. [bold]{tid}[/bold] {escape(task['title'])}")
        if previous and previous != [get_task(conn, t)["id"] for t in task_ids]:
            restore = " ".join(previous)
            console.print(f"[dim]Replaced: {restore}  (restore: bloon queue set {restore})[/dim]")


@queue.command("move")
@click.argument("task_id", type=TASK_ID)
@click.argument("pos_arg", type=int, required=False, default=None)
@click.option("--to", "position", type=int, default=None, help="Target position")
@click.option("--top", "--front", "top", is_flag=True, help="Move to the front (position 0)")
@click.option("--bottom", "--end", "bottom", is_flag=True, help="Move to the end of the queue")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def queue_move_cmd(task_id, pos_arg, position, top, bottom, json_output):
    """Move a task to a different position in the queue.

    \b
    Examples:
        bloon queue move pd-125 0         # Move to front
        bloon queue move pd-125 --to 0    # Same (flag form)
        bloon queue move pd-125 --to 3    # Move to position 3
        bloon queue move pd-125 --top     # Move to the front
        bloon queue move pd-125 --bottom  # Move to the end

    Positions are those shown by `queue list` for the same view (the current
    project, or all projects outside a project directory).
    """
    # Accept position as positional arg, --to, --top or --bottom
    given = [x for x in (pos_arg is not None or position is not None, top, bottom) if x]
    if len(given) > 1 or (pos_arg is not None and position is not None):
        fail(
            "Specify one of: POSITION, --to, --top, --bottom",
            json_output=json_output,
        )
    position = pos_arg if pos_arg is not None else position
    if top:
        position = 0
    if position is None and not bottom:
        fail(
            "Position required: bloon queue move TASK_ID POSITION (or --top / --bottom)",
            json_output=json_output,
        )
    if position is not None and position < 0:
        fail(f"Position must be non-negative, got {position}", json_output=json_output)
    conn = get_db()

    # Positions are per view, so translate to the stored (global) position.
    effective_project, worktree_id = _resolve_queue_scope(conn, None, False)
    view = queue_list(conn, project=effective_project, worktree_id=worktree_id)
    ids = [row["task_id"] for row in view]
    if task_id not in ids:
        fail(
            f"{task_id} is not in the queue"
            + (f" for project {effective_project}" if effective_project else ""),
            json_output=json_output,
            style="yellow",
        )
    if bottom:
        position = len(view) - 1
    position = min(position, len(view) - 1)
    stored_target = view[position]["position"]

    try:
        queue_reorder(conn, task_id, stored_target)
        final_position = _view_index(conn, task_id, effective_project, worktree_id)
    except ValueError as e:
        fail(str(e), json_output=json_output)

    if final_position is None:
        fail(
            f"{task_id} is not in the queue",
            json_output=json_output,
            style="yellow",
        )

    # Report the actual (clamped) position, not the requested one.
    if json_output:
        click.echo(json.dumps({"task_id": task_id, "position": final_position}))
    else:
        console.print(f"[green]Moved {task_id} to position {final_position}[/green]")


# =============================================================================
# Internal helpers
# =============================================================================


def _resolve_queue_scope(
    conn: sqlite3.Connection,
    project: str | None,
    show_global: bool,
    *,
    allow_global_fallback: bool = True,
) -> tuple[str | None, str | None]:
    """Resolve project AND worktree for queue scope.

    Returns (project, worktree_id) tuple.
    When --global: (None, None) = all projects, all worktrees
    When project detected: (project, worktree_id) where worktree_id from cwd

    The worktree_id is auto-detected from cwd. Non-worktree projects
    get worktree_id=None, which means all queue operations work as before.
    """
    if show_global:
        return None, None
    detected = get_project_from_cwd()
    if project:
        if not get_project(conn, project):
            raise click.UsageError(f"Unknown project: {project}")
        # Only apply worktree scoping when the explicit project matches cwd
        worktree_id = get_worktree_from_cwd() if project == detected else None
        return project, worktree_id
    if detected and get_project(conn, detected):
        worktree_id = get_worktree_from_cwd()
        return detected, worktree_id
    if allow_global_fallback:
        return None, None
    raise click.UsageError(
        "No project specified and none detected from cwd. Use -p/--project or --global."
    )


def _renumber_view(items: list[dict]) -> None:
    """Replace stored positions with contiguous 0-based positions for this view."""
    for index, item in enumerate(items):
        item["position"] = index


def _view_index(
    conn: sqlite3.Connection,
    task_id: str,
    project: str | None,
    worktree_id: str | None,
) -> int | None:
    """Position of a task within the (project, worktree) view of the queue."""
    ids = [row["task_id"] for row in queue_list(conn, project=project, worktree_id=worktree_id)]
    return ids.index(task_id) if task_id in ids else None


def _render_queue_flat(conn, items: list[dict]) -> None:
    """Render queue items as a flat list (single project view)."""
    for item in items:
        task_id = item["task_id"]
        title = escape(item["title"])
        position = item["position"]
        priority = f"P{item['priority']}"

        # Check for subtasks
        subtasks = get_subtasks(conn, task_id)
        open_subtasks = [s for s in subtasks if s["status"] == "open"]

        if open_subtasks:
            # Show umbrella with subtasks
            console.print(f"  {position}. [bold]{task_id}[/bold] {title} ({priority})")
            for st in open_subtasks[:3]:  # Show first 3
                console.print(f"     └─ {st['id']}: {escape(st['title'])}")
            if len(open_subtasks) > 3:
                console.print(f"     └─ ... and {len(open_subtasks) - 3} more")
        else:
            console.print(f"  {position}. [bold]{task_id}[/bold] {title} ({priority})")


def _render_queue_grouped(conn, items: list[dict]) -> None:
    """Render queue items grouped by project (global view).

    Shows worktree annotation when multiple worktrees have queue items
    for the same project.
    """
    # Group items by project while preserving order
    projects: dict[str, list[dict]] = {}
    for item in items:
        proj = item.get("project", "unknown")
        if proj not in projects:
            projects[proj] = []
        projects[proj].append(item)

    for proj_name, proj_items in projects.items():
        # Check if this project has items from multiple worktrees
        worktree_ids = {item.get("worktree_id") for item in proj_items}
        show_worktree = len(worktree_ids) > 1

        console.print(f"  [cyan]{proj_name}[/cyan]:")
        for item in proj_items:
            task_id = item["task_id"]
            title = escape(item["title"])
            position = item["position"]
            priority = f"P{item['priority']}"
            wt_tag = ""
            if show_worktree and item.get("worktree_id"):
                wt_tag = f" [dim]@{item['worktree_id']}[/dim]"

            # Check for subtasks
            subtasks = get_subtasks(conn, task_id)
            open_subtasks = [s for s in subtasks if s["status"] == "open"]

            if open_subtasks:
                console.print(
                    f"    {position}. [bold]{task_id}[/bold] {title} ({priority}){wt_tag}"
                )
                for st in open_subtasks[:3]:
                    console.print(f"       └─ {st['id']}: {escape(st['title'])}")
                if len(open_subtasks) > 3:
                    console.print(f"       └─ ... and {len(open_subtasks) - 3} more")
            else:
                console.print(
                    f"    {position}. [bold]{task_id}[/bold] {title} ({priority}){wt_tag}"
                )
