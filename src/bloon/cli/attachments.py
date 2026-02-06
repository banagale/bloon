"""Bloon CLI - Attachment management commands."""

import json
import sys
from pathlib import Path

import click
from rich.table import Table

from bloon.cli.common import (
    TASK_ID,
    console,
    error_console,
    format_size,
    get_db,
)
from bloon.cli.main import main
from bloon.config import get_db_path
from bloon.db import (
    ATTACHMENT_THRESHOLD,
    add_attachment,
    add_attachment_from_bytes,
    detect_mime_type,
    get_all_attachments,
    get_attachment,
    get_attachment_content,
    get_files_dir,
    get_task,
    get_task_attachments,
    link_attachment,
    lookup_attachment_by_prefix,
    lookup_attachment_by_task_and_filename,
    unlink_attachment,
)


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
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def attachment_add(task_id, file, label, move, from_stdin, name, mime_type, json_output):
    """Attach a file to a task.

    The file is stored in the database (for small files < 512KB) or in a
    managed files directory (for larger files). Duplicate files are
    automatically deduplicated.

    Use --json for machine-readable output containing hash, filename,
    size, storage location, and task_id.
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
            filename = name
            if not mime_type:
                # Try to detect from name
                mime_type = detect_mime_type(Path(name))
        else:
            # Read from file
            file_path = Path(file)
            file_hash, file_size, is_new = add_attachment(conn, file_path, db_path)
            filename = name or file_path.name
            if not mime_type:
                mime_type = detect_mime_type(file_path)

        # Link to task
        link_attachment(conn, task_id, file_hash, label, filename, mime_type)

        # Delete source if --move was used
        if move and file:
            Path(file).unlink()

        # Determine storage location
        if file_size < ATTACHMENT_THRESHOLD:
            storage = "database"
        else:
            storage = "external"

        # Output feedback
        if json_output:
            output = {
                "task_id": task_id,
                "hash": file_hash,
                "filename": filename,
                "size": file_size,
                "storage": storage,
                "status": "attached",
            }
            click.echo(json.dumps(output, indent=2))
        else:
            if is_new:
                if storage == "database":
                    storage_msg = f"stored in database, {format_size(file_size)}"
                else:
                    files_dir = get_files_dir(db_path)
                    storage_msg = f"stored in {files_dir}/, {format_size(file_size)}"
            else:
                storage_msg = "deduplicated, already stored"

            console.print(
                f"Attached [green]{filename}[/green] to "
                f"[green]{task_id}[/green] ({storage_msg})"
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
                "filename": a.get("filename") or a.get("original_name"),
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
            name = att.get("filename") or att.get("original_name") or "(unnamed)"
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
                att.get("filename") or att.get("original_name") or "-",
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
@click.option(
    "--task", "task_id", type=TASK_ID,
    help="Task ID for filename lookup when dest is directory"
)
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
    dest_path = Path(dest)

    if dest_path.is_dir():
        # Need to determine filename
        if task_id:
            # Get filename from specific task
            cursor = conn.execute(
                "SELECT filename FROM task_attachments WHERE task_id = ? AND hash = ?",
                (task_id, full_hash),
            )
            row = cursor.fetchone()
            if row is None:
                console.print(f"[red]Attachment {hash_prefix} not linked to task {task_id}[/red]")
                sys.exit(1)
            export_filename = row["filename"]
        else:
            # Check how many different names this attachment has
            cursor = conn.execute(
                "SELECT DISTINCT filename FROM task_attachments "
                "WHERE hash = ? AND filename IS NOT NULL",
                (full_hash,),
            )
            names = [r["filename"] for r in cursor.fetchall()]

            if len(names) == 0:
                console.print(
                    "[red]No filename recorded for this attachment; "
                    "provide explicit filename[/red]"
                )
                sys.exit(1)
            elif len(names) == 1:
                export_filename = names[0]
            else:
                console.print(
                    f"[red]Attachment has multiple names: {', '.join(names)}; "
                    "use --task or explicit filename[/red]"
                )
                sys.exit(1)

        dest_path = dest_path / export_filename

    # Check if destination exists
    if dest_path.exists() and not force:
        console.print(f"[red]Destination exists: {dest_path}. Use --force to overwrite.[/red]")
        sys.exit(1)

    # Write content
    dest_path.write_bytes(content)
    console.print(f"Exported to [green]{dest_path}[/green] ({format_size(len(content))})")


@attachment.command("show")
@click.argument("identifier")
@click.argument("filename", required=False)
def attachment_show(identifier, filename):
    """Output attachment content to stdout.

    IDENTIFIER can be:
      - A hash prefix (e.g., 'c152f8d2')
      - A task ID with FILENAME as second argument (e.g., 'bl-150 design.md')
      - A task ID and filename with colon syntax (e.g., 'bl-150:design.md')

    When using task ID + filename, the filename can be a partial match.

    Useful for piping to other commands or inspecting text-based attachments.
    Binary content is written directly to stdout.
    """
    conn = get_db()
    db_path = get_db_path()

    full_hash = None
    error = None

    # Check for colon syntax: task_id:filename
    if filename is None and ":" in identifier:
        parts = identifier.split(":", 1)
        if len(parts) == 2 and parts[1]:
            task_id, filename = parts
            full_hash, error = lookup_attachment_by_task_and_filename(conn, task_id, filename)

    # If filename argument is provided, treat as task_id + filename
    if full_hash is None and error is None and filename is not None:
        full_hash, error = lookup_attachment_by_task_and_filename(conn, identifier, filename)

    # Check if identifier is a task ID with exactly one attachment
    if full_hash is None and error is None and filename is None:
        task = get_task(conn, identifier)
        if task:
            attachments = get_task_attachments(conn, identifier)
            if len(attachments) == 1:
                full_hash = attachments[0]["hash"]
            elif len(attachments) > 1:
                error = f"task {identifier} has {len(attachments)} attachments, specify filename"
            else:
                error = f"task {identifier} has no attachments"

    # Fall back to hash prefix lookup
    if full_hash is None and error is None:
        full_hash, error = lookup_attachment_by_prefix(conn, identifier)

    if error:
        error_console.print(f"[red]Error: {error}[/red]")
        sys.exit(1)

    # Get content
    content = get_attachment_content(conn, full_hash, db_path)
    if content is None:
        error_console.print("[red]Attachment content not found[/red]")
        sys.exit(1)

    # Write to stdout (binary mode)
    sys.stdout.buffer.write(content)


@main.command("attach")
@click.argument("task_id", type=TASK_ID)
@click.argument("file", required=False, type=click.Path(exists=True))
@click.option("--label", help="Label for the attachment")
@click.option("--move", is_flag=True, help="Delete source file after attaching")
@click.option("--stdin", "from_stdin", is_flag=True, help="Read content from stdin")
@click.option("--name", help="Filename (required with --stdin)")
@click.option("--type", "mime_type", help="Override MIME type detection")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.pass_context
def attach(ctx, **kwargs):
    """Shorthand for 'attachment add'. Attach a file to a task."""
    ctx.invoke(attachment_add, **kwargs)
