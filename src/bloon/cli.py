"""Bloon CLI entry point."""

import click

from bloon import __version__


@click.group()
@click.version_option(version=__version__)
def main():
    """Bloon - Cross-project task management CLI."""
    pass


@main.command()
@click.argument("title")
@click.option("-p", "--project", required=True, help="Project name")
@click.option("--due", help="Due date (YYYY-MM-DD or relative like +7d)")
@click.option("--defer", help="Defer until date")
@click.option("--priority", type=int, default=2, help="Priority 0-3 (0=highest)")
@click.option("--tags", help="Comma-separated tags")
@click.option("--ref", multiple=True, help="Reference (type:value)")
@click.option("--note", help="Task notes")
def add(title, project, due, defer, priority, tags, ref, note):
    """Add a new task."""
    click.echo(f"TODO: Add task '{title}' to project '{project}'")


@main.command()
@click.option("-p", "--project", help="Filter by project")
@click.option("--due-within", help="Filter by due date (e.g., 7d)")
@click.option("--tags", help="Filter by tags")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def ready(project, due_within, tags, json_output):
    """Show tasks ready to work on (unblocked, not deferred)."""
    click.echo("TODO: Show ready tasks")


@main.command()
@click.option("-p", "--project", help="Filter by project")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def blocked(project, json_output):
    """Show blocked tasks."""
    click.echo("TODO: Show blocked tasks")


@main.command("list")
@click.option("-p", "--project", help="Filter by project")
@click.option("--status", help="Filter by status")
@click.option("--all", "show_all", is_flag=True, help="Include done/archived")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def list_tasks(project, status, show_all, json_output):
    """List all tasks."""
    click.echo("TODO: List tasks")


@main.command()
@click.argument("task_id")
def show(task_id):
    """Show task details."""
    click.echo(f"TODO: Show task {task_id}")


@main.command()
@click.argument("task_id")
@click.option("--status", help="New status")
@click.option("--due", help="New due date")
@click.option("--priority", type=int, help="New priority")
@click.option("--tags", help="Replace tags")
@click.option("--add-tag", help="Add a tag")
@click.option("--rm-tag", help="Remove a tag")
def edit(task_id, status, due, priority, tags, add_tag, rm_tag):
    """Edit a task."""
    click.echo(f"TODO: Edit task {task_id}")


@main.command()
@click.argument("task_id")
@click.option("--note", help="Completion note")
def done(task_id, note):
    """Mark a task as done."""
    click.echo(f"TODO: Complete task {task_id}")


if __name__ == "__main__":
    main()
