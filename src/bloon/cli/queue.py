"""Bloon CLI - Work queue commands."""

import json
import sys

import click

from bloon.cli.main import main
from bloon.cli.common import (
    console,
    error_console,
    get_db,
    TASK_ID,
)
from bloon.db import (
    get_task,
    get_subtasks,
    queue_add,
    queue_remove,
    queue_list,
    queue_next,
    queue_clear,
    queue_count,
)


@main.group()
def queue():
    """Manage the work queue.

    The work queue persists "what to work on next" across context loss.
    Queue items are task references - add tasks with 'queue add'.

    \b
    Examples:
        bloon queue add bl-125        # Add task to queue
        bloon queue add bl-127 --top  # Add at front of queue
        bloon queue list              # Show queue
        bloon queue next              # Get next actionable task
        bloon queue remove bl-125     # Remove from queue
        bloon queue clear             # Clear entire queue
    """
    pass


@queue.command("add")
@click.argument("task_id", type=TASK_ID)
@click.option("--top", is_flag=True, help="Add at front of queue (position 0)")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def queue_add_cmd(task_id, top, json_output):
    """Add a task to the work queue."""
    conn = get_db()

    try:
        position = queue_add(conn, task_id, top=top)
    except ValueError as e:
        if json_output:
            click.echo(json.dumps({"error": str(e)}))
        else:
            error_console.print(f"[red]{e}[/red]")
        sys.exit(1)

    task = get_task(conn, task_id)

    if json_output:
        output = {
            "task_id": task_id,
            "title": task["title"],
            "position": position,
            "queue_size": queue_count(conn),
        }
        click.echo(json.dumps(output, indent=2))
    else:
        pos_str = "front" if position == 0 else f"position {position}"
        console.print(f"[green]Added to queue[/green] ({pos_str}): {task_id} - {task['title']}")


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
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def queue_list_cmd(json_output):
    """List all tasks in the work queue."""
    conn = get_db()

    items = queue_list(conn)

    if json_output:
        click.echo(json.dumps(items, indent=2))
        return

    if not items:
        console.print("[dim]Queue is empty[/dim]")
        return

    console.print(f"[bold]Work Queue ({len(items)} items):[/bold]\n")

    for item in items:
        task_id = item["task_id"]
        title = item["title"]
        position = item["position"]
        priority = f"P{item['priority']}"

        # Check for subtasks
        subtasks = get_subtasks(conn, task_id)
        open_subtasks = [s for s in subtasks if s["status"] == "open"]

        if open_subtasks:
            # Show umbrella with subtasks
            console.print(f"  {position}. [bold]{task_id}[/bold] {title} ({priority})")
            for st in open_subtasks[:3]:  # Show first 3
                console.print(f"     └─ {st['id']}: {st['title']}")
            if len(open_subtasks) > 3:
                console.print(f"     └─ ... and {len(open_subtasks) - 3} more")
        else:
            console.print(f"  {position}. [bold]{task_id}[/bold] {title} ({priority})")


@queue.command("next")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def queue_next_cmd(json_output):
    """Get the next task to work on.

    Returns the first actionable task from the queue.
    If the first queue item is an umbrella task with open subtasks,
    returns the first ready subtask instead.
    """
    conn = get_db()

    task = queue_next(conn)

    if json_output:
        if task:
            click.echo(json.dumps(task, indent=2))
        else:
            click.echo(json.dumps({"next": None}))
        return

    if not task:
        console.print("[dim]Queue is empty - no next task[/dim]")
        return

    task_id = task["id"]
    title = task["title"]
    priority = f"P{task['priority']}"

    console.print(f"[bold]Next:[/bold] {task_id} - {title} ({priority})")

    if task.get("parent_id"):
        console.print(f"  [dim](subtask of {task['parent_id']})[/dim]")


@queue.command("clear")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("--yes", "-y", is_flag=True, help="Skip confirmation")
def queue_clear_cmd(json_output, yes):
    """Clear the entire work queue."""
    conn = get_db()

    count = queue_count(conn)

    if count == 0:
        if json_output:
            click.echo(json.dumps({"cleared": 0}))
        else:
            console.print("[dim]Queue is already empty[/dim]")
        return

    if not yes and not json_output:
        if not click.confirm(f"Clear {count} items from the queue?"):
            console.print("[dim]Cancelled[/dim]")
            return

    cleared = queue_clear(conn)

    if json_output:
        click.echo(json.dumps({"cleared": cleared}))
    else:
        console.print(f"[green]Cleared {cleared} items from the queue[/green]")
