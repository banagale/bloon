"""Bloon CLI - Focus commands."""

import json
import os
import sys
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
    get_db,
    refresh_focus_cache,
    set_focus_for_cwd,
)
from bloon.cli.main import main
from bloon.db import (
    add_activity,
    clear_focus,
    get_session,
    get_subtasks,
    get_task,
    list_focus,
)
from bloon.identity import machine_name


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
        clear_focus_for_cwd(conn)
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
