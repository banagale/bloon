"""Bloon CLI - Session tracking commands."""

import json
import sys
from datetime import datetime

import click
from rich.markup import escape
from rich.table import Table

from bloon.cli.common import (
    TASK_ID,
    console,
    error_console,
    fail,
    focus_root,
    focused_task_id,
    format_duration,
    get_db,
)
from bloon.cli.main import main
from bloon.db import (
    TERMINAL_STATUSES,
    SessionRootConflictError,
    TerminalTaskLinkError,
    add_activity,
    end_session,
    get_activity,
    get_comments,
    get_interrupted_sessions,
    get_session,
    get_task,
    list_sessions,
    parse_session_time,
    register_session,
    session_duration_seconds,
    update_session,
)


def _local_time(value: str, fmt: str) -> str:
    """Format a stored timestamp in this machine's local time."""
    return parse_session_time(value).astimezone().strftime(fmt)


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
@click.option("--model", help="Model name")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def session_start(task_id, session_id, transcript, model, json_output):
    """Start tracking a session.

    Called by Claude Code hooks at session start. If TASK_ID is not provided,
    reads the current worktree's database focus. A task in a terminal status is
    never linked: an explicit one is refused and a focused one is skipped.

    The session is created with ended_at=NULL. If the session crashes (context
    exhaustion), ended_at remains NULL and can be detected on next start.
    Starting the same session again in the same worktree keeps its original
    start and task link and logs nothing; another worktree is refused.
    """
    conn = get_db()

    # Track whether task was explicitly provided vs auto-detected
    task_from_arg = task_id is not None

    # If no task_id is provided, use the current worktree's focus.
    if not task_id:
        task_id = focused_task_id(conn)

    # Validate task exists if provided
    if task_id:
        task = get_task(conn, task_id)
        if not task:
            if task_from_arg:
                # User explicitly provided a task that doesn't exist - fail
                if json_output:
                    click.echo(json.dumps({"error": f"Task {task_id} not found"}), err=True)
                else:
                    error_console.print(f"[red]Task {task_id} not found[/red]")
                sys.exit(1)
            else:
                # Auto-detected task doesn't exist - proceed without task
                if not json_output:
                    error_console.print(
                        f"[yellow]Warning: Auto-detected task {task_id} not found, "
                        "proceeding without task[/yellow]"
                    )
                task_id = None
        elif task["status"] in TERMINAL_STATUSES:
            if task_from_arg:
                fail(
                    f"Task {task_id} is {task['status']} and cannot be linked to a session",
                    json_output=json_output,
                )
            if not json_output:
                error_console.print(
                    f"[yellow]Warning: Focused task {task_id} is {task['status']}, "
                    "proceeding without task[/yellow]"
                )
            task_id = None

    try:
        sess, _created = register_session(
            conn,
            session_id=session_id,
            task_id=task_id,
            transcript_path=transcript,
            model=model,
            worktree_root=str(focus_root()),
        )
    except (SessionRootConflictError, TerminalTaskLinkError) as e:
        fail(str(e), json_output=json_output)
    task_id = sess["task_id"]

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
            click.echo(json.dumps({"error": f"Session {session_id} not found"}), err=True)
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
        note = "Session ended"
        if context_pct:
            note += f" at {context_pct:.1f}% context"
        add_activity(conn, sess["task_id"], "paused", session_id=session_id, note=note)
        conn.commit()

    if json_output:
        click.echo(json.dumps(sess, indent=2))
    else:
        console.print(f"[green]Ended session[/green] {session_id[:8]}...")
        if sess["task_id"]:
            console.print(f"  Task: {sess['task_id']}")
            console.print(f"  Duration: {format_duration(session_duration_seconds(sess))}")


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
            click.echo(json.dumps({"error": f"Session {session_id} not found"}), err=True)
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
                click.echo(json.dumps({"error": f"Task {task_id} not found"}), err=True)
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

    try:
        sess = update_session(conn, session_id, **fields)
    except TerminalTaskLinkError as e:
        fail(str(e), json_output=json_output)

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
        started_str = _local_time(sess["started_at"], "%Y-%m-%d %H:%M")

        if sess["ended_at"]:
            duration_str = format_duration(session_duration_seconds(sess))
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
@click.option(
    "--task", "task_id", type=TASK_ID, help="Check for interrupted sessions for this task"
)
@click.option(
    "-g", "--global", "all_roots", is_flag=True, help="Include sessions from every worktree"
)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def session_check(task_id, all_roots, json_output):
    """Suggest sessions for interruption recovery.

    Detects sessions where ended_at is NULL and started_at is over 1 hour ago.
    These sessions may have ended without running the session-end hook.
    Sessions linked to a task in a terminal status are not reported.

    Only sessions that started in the current worktree are checked unless
    --global is given. If --task is provided, only checks that task. Otherwise
    checks the current worktree's focus if set, or shows all of the worktree's
    interrupted sessions. Results are suggestions and never change focus.

    Output includes task context and recent work log for resumption.
    """
    conn = get_db()

    # Track whether task was explicitly provided vs auto-detected
    task_from_arg = task_id is not None

    # If no task is specified, use the current worktree's focus.
    if not task_id:
        task_id = focused_task_id(conn)

    # Validate task exists if auto-detected (don't filter by non-existent task)
    if task_id and not task_from_arg:
        task = get_task(conn, task_id)
        if not task:
            # Auto-detected task doesn't exist - show all sessions instead
            task_id = None

    # Get interrupted sessions
    interrupted = get_interrupted_sessions(
        conn, worktree_root=None if all_roots else str(focus_root())
    )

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
                    "description": task.get("description"),
                    "done_when": task.get("done_when"),
                    "status": task["status"],
                }

                # Get recent task comments as well as session activity.
                comments = get_comments(conn, sess["task_id"])
                session_info["recent_comments"] = comments[-5:] if len(comments) > 5 else comments

                # Get activity log for this session
                activity = get_activity(conn, sess["task_id"], session_id=sess["id"], limit=10)
                session_info["work_log"] = [
                    {
                        "id": a["id"],
                        "task_id": a["task_id"],
                        "session_id": a.get("session_id"),
                        "timestamp": a["created_at"],
                        "event_type": a["event_type"],
                        "note": a.get("note"),
                    }
                    for a in activity
                ]

        resumption_data.append(session_info)

    if json_output:
        click.echo(
            json.dumps(
                {
                    "interrupted": True,
                    "sessions": resumption_data,
                },
                indent=2,
            )
        )
        return

    # Human-readable output
    console.print(f"[yellow]Found {len(interrupted)} interrupted session(s)[/yellow]")
    console.print()

    for data in resumption_data:
        console.print(f"[bold red]Interrupted Session: {data['session_id'][:8]}...[/bold red]")
        console.print(f"  Started: {_local_time(data['started_at'], '%Y-%m-%d %H:%M')}")

        if data.get("context_used_pct"):
            console.print(f"  Last known context: {data['context_used_pct']:.0f}%")

        if data.get("task"):
            task = data["task"]
            console.print(f"  Task: [green]{task['id']}[/green] - {escape(task['title'])}")
            if task.get("done_when"):
                console.print(f"  Done when: {escape(task['done_when'])}")

            checkpoints = [
                entry
                for entry in data.get("work_log", [])
                if entry["event_type"] == "checkpoint" and entry["note"]
            ]
            if checkpoints:
                console.print("  Recent checkpoints:")
                for checkpoint in reversed(checkpoints[:3]):
                    created = datetime.fromisoformat(checkpoint["timestamp"])
                    console.print(
                        f"    \\[{created.strftime('%H:%M')}] {escape(checkpoint['note'])}"
                    )

            if data.get("recent_comments"):
                console.print("  Recent comments:")
                for comment in data["recent_comments"][-3:]:
                    created = datetime.fromisoformat(comment["created_at"])
                    console.print(
                        f"    \\[{created.strftime('%H:%M')}] {escape(comment['body'][:60])}..."
                    )

        console.print()

    console.print("[dim]Previous session may have crashed due to context exhaustion.[/dim]")
    console.print("[dim]Check transcript for last actions and consider resuming work.[/dim]")
