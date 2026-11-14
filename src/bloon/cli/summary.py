"""Bloon CLI - Session summary commands.

RFC Principle 4: "Context Survives Sessions" - Automatic state preservation.

Context exhaustion is a CRASH scenario. SessionEnd never fires.
State must be preserved proactively via summaries.
"""

import json
import os
import sys
from datetime import datetime
from pathlib import Path

import click

from bloon.cli.common import (
    TASK_ID,
    console,
    error_console,
    focused_task_id,
    format_duration,
    get_db,
    get_session_state,
)
from bloon.cli.main import main
from bloon.db import (
    add_attachment_from_bytes,
    get_activity,
    get_comments,
    get_task,
    get_total_session_time,
    link_attachment,
)


def _build_summary_content(
    task_id: str,
    session_id: str,
    task: dict,
    conn,
    context_pct: float = 0,
) -> str:
    """Build session summary markdown content.

    Args:
        task_id: The focused task ID
        session_id: Current session ID
        task: Task dict from database
        conn: Database connection
        context_pct: Current context window usage percentage

    Returns:
        Markdown formatted summary content
    """
    now = datetime.now()
    date_str = now.strftime("%Y-%m-%d")

    lines = [
        "---",
        f"session_id: {session_id}",
        f"date: {date_str}",
        f"task_id: {task_id}",
        f"context_pct: {context_pct:.1f}",
        "type: session-summary",
        "---",
        "",
        f"# Session Summary: {task_id} | {session_id[:8]}",
        "",
    ]

    # Focus section
    lines.extend(
        [
            "## Focus",
            f"- Primary: {task_id} - {task['title']}",
        ]
    )

    # Get focus transitions from session state
    state = get_session_state() or {}
    transitions = state.get("transitions", [])

    # Count tangents (focus shifts away from primary)
    tangents = []
    for t in transitions[-10:]:  # Last 10 transitions
        if t.get("from") == task_id and t.get("to"):
            tangents.append(
                {
                    "task": t["to"],
                    "duration": t.get("duration_seconds", 0),
                }
            )

    if tangents:
        for tangent in tangents[:3]:
            dur = tangent["duration"] // 60
            lines.append(f"- Tangent: {tangent['task']} ({dur}min)")

    # Total time on task
    total_seconds = get_total_session_time(conn, task_id)
    if total_seconds:
        lines.append(f"- Total focused time: {format_duration(total_seconds)}")

    lines.append("")

    # Progress section - get recent checkpoints
    lines.append("## Progress")

    activity = get_activity(conn, task_id, limit=20, event_types=["checkpoint"])
    if activity:
        for a in activity[:10]:
            note = a.get("note", "")
            if note:
                # Truncate long notes
                if len(note) > 80:
                    note = note[:77] + "..."
                lines.append(f"- {note}")
    else:
        lines.append("- No checkpoints recorded")

    lines.append("")

    # Recent comments (may contain decisions)
    comments = get_comments(conn, task_id)
    if comments:
        lines.append("## Notes & Decisions")
        for comment in comments[-5:]:  # Last 5 comments
            body = comment.get("body", "")
            # Truncate long bodies
            if len(body) > 200:
                body = body[:197] + "..."
            lines.append(f"- {body}")
        lines.append("")

    # Task description if present
    if task.get("description"):
        lines.append("## Task Context")
        desc = task["description"]
        if len(desc) > 500:
            desc = desc[:497] + "..."
        lines.append(desc)
        lines.append("")

    # Done criteria if present
    if task.get("done_when"):
        lines.append("## Done When")
        lines.append(task["done_when"])
        lines.append("")

    # Context warning if high
    if context_pct >= 85:
        lines.extend(
            [
                "## Context Warning",
                f"Context usage: {context_pct:.1f}%",
                "",
                "**Recommended Actions:**",
                "1. Commit any pending changes",
                "2. Write a continuation prompt to /tmp/",
                "3. Run `bloon checkpoint` with progress summary",
                "",
            ]
        )

    # Next steps placeholder
    lines.extend(
        [
            "## Next Steps",
            "- [ ] Continue from last checkpoint",
            "",
            f"*Generated at {now.strftime('%Y-%m-%d %H:%M:%S')} (context: {context_pct:.1f}%)*",
        ]
    )

    return "\n".join(lines)


@main.command()
@click.argument("task_id", type=TASK_ID, required=False)
@click.option("--context-pct", type=float, default=0, help="Current context usage percentage")
@click.option("--attach", is_flag=True, help="Attach summary to the task")
@click.option(
    "--output",
    "-o",
    "output",
    type=click.Path(path_type=Path),
    help="Write to this file, or into this directory (default: /tmp/)",
)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def summary(task_id, context_pct, attach, output, json_output):
    """Generate a session summary for context preservation.

    Creates a markdown summary capturing:
    - Focus history and tangents
    - Progress checkpoints
    - Notes and decisions
    - Done criteria
    - Context warnings if usage is high

    The summary is written to /tmp/ by default (choose with --output), with
    frontmatter for artifact collection.
    Use --attach to also link it to the task's attachments.

    \b
    Examples:
        bloon summary              # Summary for current focus
        bloon summary bl-125       # Summary for specific task
        bloon summary --context-pct 85  # Include context warning
        bloon summary --attach     # Attach to task
        bloon summary -o notes.md  # Write to a chosen file (or directory)
    """
    conn = get_db()

    # Determine task
    if not task_id:
        task_id = focused_task_id(conn)
        if not task_id:
            if json_output:
                click.echo(json.dumps({"error": "No task specified and no focus set"}), err=True)
            else:
                error_console.print("[red]No task specified and no focus set[/red]")
            sys.exit(1)

    task = get_task(conn, task_id)
    if not task:
        if json_output:
            click.echo(json.dumps({"error": f"Task {task_id} not found"}), err=True)
        else:
            error_console.print(f"[red]Task {task_id} not found[/red]")
        sys.exit(1)

    # Get session ID
    session_id = os.environ.get("CLAUDE_SESSION_ID", "unknown")

    # Build summary content
    content = _build_summary_content(
        task_id=task_id,
        session_id=session_id,
        task=task,
        conn=conn,
        context_pct=context_pct,
    )

    # Write to /tmp/
    # Include timestamp to seconds and session ID prefix to avoid collision
    timestamp_str = datetime.now().strftime("%Y%m%d-%H%M%S")
    session_prefix = session_id[:8] if session_id != "unknown" else "local"
    filename = f"session-summary-{task_id}-{timestamp_str}-{session_prefix}.md"
    output_path = Path("/tmp") / filename
    if output:
        output = output.expanduser()
        output_path = output / filename if output.is_dir() else output
        output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(content)

    # Attach to task if requested
    attachment_hash = None
    if attach:
        try:
            from bloon.config import get_db_path

            db_path = get_db_path()
            file_hash, _, _ = add_attachment_from_bytes(
                conn,
                content.encode("utf-8"),
                db_path,
            )
            link_attachment(
                conn,
                task_id,
                file_hash,
                label="Session Summary",
                filename=filename,
                mime_type="text/markdown",
            )
            conn.commit()
            attachment_hash = file_hash[:8]
        except Exception as e:
            if not json_output:
                error_console.print(f"[yellow]Warning: Failed to attach: {e}[/yellow]")

    if json_output:
        output = {
            "task_id": task_id,
            "session_id": session_id,
            "output_path": str(output_path),
            "context_pct": context_pct,
            "attached": attachment_hash is not None,
            "attachment_hash": attachment_hash,
        }
        click.echo(json.dumps(output, indent=2))
    else:
        console.print(f"[green]Summary generated:[/green] {output_path}")
        if attachment_hash:
            console.print(f"  Attached as: {attachment_hash}")
        if context_pct >= 85:
            console.print(
                f"  [yellow]Context at {context_pct:.1f}% - consider wrapping up[/yellow]"
            )
