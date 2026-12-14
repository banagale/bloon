"""Bloon CLI - Attachment management commands."""

import json
import os
import secrets
import sqlite3
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import TypedDict

import click
from rich.markup import escape
from rich.table import Table

from bloon.cli.common import (
    TASK_ID,
    console,
    fail,
    format_size,
    get_db,
)
from bloon.cli.main import main
from bloon.config import get_db_path, get_execute_context_budget
from bloon.db import (
    ATTACHMENT_THRESHOLD,
    add_attachment,
    add_attachment_from_bytes,
    compute_file_hash,
    detect_mime_type,
    get_all_attachments,
    get_attachment,
    get_attachment_content,
    get_comments,
    get_files_dir,
    get_task,
    get_task_attachment_links,
    get_task_attachments,
    link_attachment,
    link_primary_attachment,
    lookup_attachment_by_prefix,
    lookup_attachment_by_task_and_filename,
    migrate_compress_attachments,
    restore_primary_attachment_links,
    unlink_attachment,
)

# Baseline and elevated budgets (in bytes) used by the `/execute` look-ahead
# policy in ``bloon attachment recommend-budget``. Bloon's own dump CLI keeps
# the baseline as its conservative default; /execute may pass the elevated
# value when the task has richer executable context (primary attachment or
# multiple text attachments).
BASELINE_CONTEXT_BUDGET = 12288  # 12 KB
ELEVATED_CONTEXT_BUDGET = 32768  # 32 KB

# Default budget (in bytes) for the aggregate dump output.
# Covers description + substantive comments + attachment bodies. The manifest
# section itself is never budgeted and is always emitted in full.
DUMP_DEFAULT_BUDGET = BASELINE_CONTEXT_BUDGET

# Minimum comment body length for a comment to be considered substantive
# enough to include in dump output.
DUMP_SUBSTANTIVE_COMMENT_MIN_CHARS = 100

# Maximum number of substantive comments to include.
DUMP_MAX_COMMENTS = 5


class DumpAttachmentEntry(TypedDict):
    """State for a single attachment as it moves through the dump pipeline.

    ``status`` is one of: ``"pending"`` (initial), ``"loaded"`` (body fully
    included), ``"truncated"`` (body cut at remaining budget), or ``"skipped"``
    (body not injected; ``reason`` populated).
    """

    hash: str
    filename: str
    label: str | None
    size: int
    mime_type: str | None
    is_text: bool
    status: str
    reason: str | None
    body: str | None
    included_bytes: int


class ContextBudgetSignals(TypedDict):
    """Signals used by recommend-budget to pick a context budget."""

    has_single_primary: bool
    text_attachment_count: int
    config_override: int | None


class ContextBudgetRecommendation(TypedDict):
    """Machine-readable recommendation emitted by recommend-budget."""

    budget: int
    reason: str
    signals: ContextBudgetSignals


# Extensions considered "text-like" for inclusion in dump body output.
# Binary attachments (anything else, or files whose mime_type starts with
# image/, application/pdf, application/zip, etc.) are listed in the manifest
# but their bodies are NOT injected.
DUMP_TEXT_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".md",
        ".txt",
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".sh",
        ".go",
        ".rs",
        ".rb",
        ".java",
        ".kt",
        ".swift",
    }
)


def _source_identity(path: Path) -> tuple[int, int, int, int]:
    """Return the stat fields that change when a file is rewritten or replaced."""
    st = path.stat()
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def _inside_managed_storage(path: Path, db_path: Path) -> bool:
    """Return True if ``path`` resolves into bloon's attachment storage."""
    files_dir = get_files_dir(db_path, create=False).resolve()
    try:
        path.resolve().relative_to(files_dir)
    except ValueError:
        return False
    return True


def _restore_moved_source(aside: Path, path: Path) -> Path:
    """Restore a quarantined source without replacing a recreated path."""
    try:
        os.link(aside, path)
    except OSError:
        return aside
    aside.unlink()
    return path


def _matches_moved_source(aside: Path, before: tuple[int, int, int, int], file_hash: str) -> bool:
    try:
        return (
            _source_identity(aside) == before
            and compute_file_hash(aside) == file_hash
            and _source_identity(aside) == before
        )
    except OSError:
        return False


@contextmanager
def _stage_moved_source(
    path: Path,
    before: tuple[int, int, int, int] | None,
    file_hash: str,
    *,
    on_commit_change: Callable[[Path], None] | None = None,
) -> Iterator[Path | None]:
    """Remove a moved source only if it is still the file whose bytes were stored.

    The source is first renamed aside so that whatever is checked is exactly
    what gets deleted: a file swapped into ``path`` afterwards is untouched.
    Identity is checked before and after the final hash of the aside file.
    When the check fails the file is returned to ``path``; if ``path`` has
    been recreated meanwhile, the file stays aside rather than overwrite it.

    Yields the retained path on verification failure. A verified file stays
    aside until the body succeeds, so a database failure can restore it.
    For a primary move staged before commit, check again after the commit
    and report the retained path if an open descriptor changed the file.
    """
    if before is None:
        yield path
        return
    aside = path.with_name(f".{path.name}.bloon-move-{secrets.token_hex(6)}")
    try:
        os.rename(path, aside)
    except OSError:
        yield path
        return
    if not _matches_moved_source(aside, before, file_hash):
        yield _restore_moved_source(aside, path)
        return

    try:
        yield None
    except BaseException as exc:
        kept_at = _restore_moved_source(aside, path)
        if kept_at != path and isinstance(exc, Exception):
            raise OSError(f"{exc}; the source was kept at {kept_at}") from exc
        raise
    else:
        if on_commit_change is not None and not _matches_moved_source(aside, before, file_hash):
            on_commit_change(_restore_moved_source(aside, path))
        else:
            aside.unlink()


@main.group()
def attachment():
    """Manage task attachments."""
    pass


@attachment.command("add")
@click.argument("task_id", type=TASK_ID)
@click.argument("file", required=False, type=click.Path(exists=True))
@click.option("--label", help="Label for the attachment")
@click.option(
    "--primary",
    "is_primary",
    is_flag=True,
    help="Set as the canonical primary attachment, demoting any existing primary on this task.",
)
@click.option(
    "--move",
    is_flag=True,
    help="Delete the source file once it is stored, verified and linked; kept on any failure",
)
@click.option("--stdin", "from_stdin", is_flag=True, help="Read content from stdin")
@click.option("--name", help="Filename (required with --stdin)")
@click.option("--type", "mime_type", help="Override MIME type detection")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def attachment_add(
    task_id: str,
    file: str | None,
    label: str | None,
    is_primary: bool,
    move: bool,
    from_stdin: bool,
    name: str | None,
    mime_type: str | None,
    json_output: bool,
) -> None:
    """Attach a file to a task.

    The file is stored in the database (for small files < 512KB) or in a
    managed files directory (for larger files). Duplicate files are
    automatically deduplicated.

    Use --json for machine-readable output containing hash, filename,
    size, storage location, and task_id.

    Use ``--primary`` to mark this file as the canonical primary attachment.
    Any existing primary-labeled attachments on the same task are demoted
    (their ``label`` is cleared) before the new file is linked with
    ``label = "primary"``. This enforces single-primary semantics and is
    the recommended path when a task's canonical spec evolves and a newer
    attachment supersedes an older brief (see ``skills/bloon/SKILL.md``).
    ``--primary`` and ``--label primary`` are equivalent; combining
    ``--primary`` with a different ``--label`` value is rejected.
    """
    conn = get_db()
    db_path = get_db_path()

    # Validate task exists
    task = get_task(conn, task_id)
    if not task:
        fail(f"Task {task_id} not found")

    # Validate input
    if from_stdin and file:
        fail("Error: Cannot use both FILE and --stdin")

    if not from_stdin and not file:
        fail("Error: Must provide FILE or --stdin")

    if from_stdin and not name:
        fail("Error: --name is required with --stdin")

    # --primary / --label conflict check. --primary and --label primary are
    # equivalent and silently accepted; --primary with any other --label is
    # rejected so the user picks one or the other. `primary_requested` is the
    # single signal both paths funnel into for the atomic demote-and-link
    # below.
    primary_requested = is_primary or label == "primary"
    if is_primary and label is not None and label != "primary":
        fail(
            f'Error: --primary conflicts with --label "{label}". '
            f"Use --primary OR --label primary, not both with a different value."
        )

    if move and file and _inside_managed_storage(Path(file), db_path):
        fail(
            f"Error: {file} is inside bloon's managed attachment storage; attach it without --move",
            json_output=json_output,
        )

    demoted = 0
    previous_primaries: list[str] = []
    move_path = Path(file) if move and file else None
    kept_at = None
    links_before = links_after = None

    def keep_source(path: Path) -> None:
        nonlocal kept_at
        kept_at = path

    def link(file_hash: str) -> None:
        nonlocal demoted, previous_primaries, kept_at, links_before, links_after
        if not primary_requested:
            link_attachment(conn, task_id, file_hash, label, filename, mime_type)
            return

        links = get_task_attachment_links(conn, task_id)
        previous_primaries = [
            file_hash for file_hash, row in links.items() if row["label"] == "primary"
        ]
        if move_path is not None:
            links_before = links
            conn.execute("SAVEPOINT move_primary")
        demoted = link_primary_attachment(conn, task_id, file_hash, filename, mime_type)
        if move_path is not None:
            kept_at = source_disposal.enter_context(
                _stage_moved_source(
                    move_path, source_before, file_hash, on_commit_change=keep_source
                )
            )
            if kept_at is not None:
                # Keep the captured content but undo the link changes while
                # the storage transaction still holds the write lock.
                conn.execute("ROLLBACK TO move_primary")
            else:
                links_after = get_task_attachment_links(conn, task_id)
            conn.execute("RELEASE move_primary")

    try:
        with ExitStack() as source_disposal:
            if from_stdin:
                filename = name
                if not mime_type:
                    mime_type = detect_mime_type(Path(name))
                data = sys.stdin.buffer.read()
                file_hash, file_size, is_new = add_attachment_from_bytes(
                    conn, data, db_path, link=link
                )
            else:
                file_path = Path(file)
                filename = name or file_path.name
                if not mime_type:
                    mime_type = detect_mime_type(file_path)
                source_before = _source_identity(file_path) if move else None
                file_hash, file_size, is_new = add_attachment(conn, file_path, db_path, link=link)

                if move_path is not None and not primary_requested:
                    kept_at = source_disposal.enter_context(
                        _stage_moved_source(move_path, source_before, file_hash)
                    )

        if kept_at is not None:
            recovery_note = ""
            if links_after is not None and links_before is not None:
                try:
                    if not restore_primary_attachment_links(
                        conn, task_id, links_before, links_after
                    ):
                        recovery_note = "; attachment links changed again after commit"
                except sqlite3.Error as exc:
                    recovery_note = f"; could not restore the previous attachment links: {exc}"
            summary = (
                f"Could not set {file_hash[:12]} as primary on {task_id}"
                if primary_requested
                else f"Attached {file_hash[:12]} to {task_id}"
            )
            fail(
                f"{summary}: {file} changed while it was being attached; "
                f"the source was kept at {kept_at}{recovery_note}",
                json_output=json_output,
                extra={
                    "task_id": task_id,
                    "hash": file_hash,
                    "source_kept": True,
                    "source_path": str(kept_at),
                },
            )

        nudge = None
        if primary_requested:
            label = "primary"
            if file_hash not in previous_primaries:
                from bloon.cli.decompose_units import definition_nudge

                definition = {
                    "done_when": task.get("done_when"),
                    "description": task.get("description"),
                }
                nudge = definition_nudge(
                    conn,
                    task["id"],
                    before=definition,
                    after=definition,
                    primary_change="replaced" if previous_primaries else "added",
                )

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
                "demoted_primaries": demoted,
            }
            if nudge:
                output["decompose_nudge"] = nudge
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
                f"Attached [green]{escape(filename)}[/green] to [green]{task_id}[/green] "
                f"({escape(storage_msg)})"
            )
            if demoted > 0:
                console.print(f"Demoted {demoted} existing primary attachment(s) on {task_id}")
            if nudge:
                console.print(
                    f"[yellow]{escape(nudge['message'])}[/yellow]", highlight=False, soft_wrap=True
                )

    except Exception as e:
        fail(f"Error attaching file: {e}")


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
            fail("Error: Must provide TASK_ID or --all")

        # Validate task exists
        task = get_task(conn, task_id)
        if not task:
            fail(f"Task {task_id} not found")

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
                "compression": a.get("compression", "none"),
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
            console.print(f"{att['hash'][:8]} {escape(name)} {size}")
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
                escape(att.get("filename") or att.get("original_name") or "-"),
                escape(att.get("label") or "-"),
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
        fail(f"Task {task_id} not found")

    # Look up hash by prefix
    full_hash, error = lookup_attachment_by_prefix(conn, hash_prefix)
    if error:
        fail(f"Error: {error}")

    # Unlink
    if unlink_attachment(conn, task_id, full_hash):
        console.print(f"Detached [yellow]{hash_prefix}[/yellow] from [green]{task_id}[/green]")
    else:
        fail(f"Attachment {hash_prefix} not linked to {task_id}")


@attachment.command("export")
@click.argument("hash_prefix")
@click.argument("dest", type=click.Path())
@click.option(
    "--task", "task_id", type=TASK_ID, help="Task ID for filename lookup when dest is directory"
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
        fail(f"Error: {error}")

    # Get attachment content
    content = get_attachment_content(conn, full_hash, db_path)
    if content is None:
        # Check if attachment exists but file is missing
        att = get_attachment(conn, full_hash)
        if att is None:
            fail(f"Attachment {hash_prefix} not found")
        files_dir = get_files_dir(db_path)
        expected_path = files_dir / att["external_path"]
        fail(f"Attachment file missing from disk; expected: {expected_path}")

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
                fail(f"Attachment {hash_prefix} not linked to task {task_id}")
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
                fail("No filename recorded for this attachment; provide explicit filename")
            elif len(names) == 1:
                export_filename = names[0]
            else:
                fail(
                    f"Attachment has multiple names: {', '.join(names)}; "
                    "use --task or explicit filename"
                )

        # The stored filename is untrusted task data: an attachment linked with
        # a name like ``../../x`` or ``/etc/x`` would otherwise escape the
        # destination directory. Reduce it to a bare basename, then confirm the
        # joined path still resolves inside the requested directory.
        # Imported lazily: bloon.view.safety pulls in the rendering stack, and
        # this command module is imported at every CLI startup.
        from bloon.view.safety import sanitize_filename

        dest_dir = dest_path
        safe_name = sanitize_filename(export_filename)
        candidate = dest_dir / safe_name
        if candidate.resolve().parent != dest_dir.resolve():
            fail(
                f"Refusing to export outside {dest_dir}: "
                f"filename {export_filename!r} escapes the destination."
            )
        dest_path = candidate

    # Check if destination exists. ``lexists`` so a pre-existing symlink counts
    # as present and is not silently followed.
    if os.path.lexists(dest_path) and not force:
        fail(f"Destination exists: {dest_path}. Use --force to overwrite.")

    # Write via a temp file in the destination directory, then atomically
    # rename it into place. ``os.replace`` swaps the directory entry itself, so
    # a pre-existing symlink at ``dest_path`` is replaced rather than written
    # through -- ``--force`` never follows a planted symlink to clobber its
    # target.
    try:
        tmp_fd, tmp_name = tempfile.mkstemp(dir=dest_path.parent, prefix=".bloon-export-")
    except OSError as exc:
        fail(f"Could not write to {dest_path.parent}: {exc}")
    try:
        with os.fdopen(tmp_fd, "wb") as handle:
            handle.write(content)
        os.replace(tmp_name, dest_path)
    except OSError as exc:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        fail(f"Could not write to {dest_path}: {exc}")
    console.print(f"Exported to [green]{dest_path}[/green] ({format_size(len(content))})")


@attachment.command("show")
@click.argument("identifier")
@click.argument("filename", required=False)
@click.option("--force", is_flag=True, help="Write binary content even when stdout is a terminal")
def attachment_show(identifier, filename, force):
    """Output attachment content to stdout.

    IDENTIFIER can be:
      - A hash prefix (e.g., 'c152f8d2')
      - A task ID with FILENAME as second argument (e.g., 'pd-150 design.md')
      - A task ID and filename with colon syntax (e.g., 'pd-150:design.md')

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
        fail(f"Error: {error}")

    # Get content
    content = get_attachment_content(conn, full_hash, db_path)
    if content is None:
        fail("Attachment content not found")

    if not force and _stdout_is_tty() and b"\x00" in content[:8192]:
        fail(
            "Refusing to write binary content to a terminal. "
            "Use 'bloon attachment export HASH DEST', redirect stdout, or pass --force."
        )

    # Write to stdout (binary mode)
    sys.stdout.buffer.write(content)


@attachment.command("migrate-compress")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def attachment_migrate_compress(json_output: bool) -> None:
    """Compress existing inline attachment blobs in place.

    This is idempotent: already-compressed attachments and tiny attachments
    below the compression threshold are skipped.
    """
    conn = get_db()
    stats = migrate_compress_attachments(conn)

    if json_output:
        click.echo(json.dumps(stats, indent=2))
        return

    saved = format_size(stats["saved_bytes"])
    before = format_size(stats["stored_bytes_before"])
    after = format_size(stats["stored_bytes_after"])
    console.print(
        f"Compressed [green]{stats['compressed']}[/green] attachment(s) "
        f"from {before} to {after} (saved {saved})"
    )


def _stdout_is_tty() -> bool:
    return sys.stdout.isatty()


def _is_unsafe_markup(filename: str | None, mime_type: str | None) -> bool:
    """True for HTML/SVG attachments, which are never inlined into context."""
    name = (filename or "").lower()
    mime = (mime_type or "").lower()
    return name.endswith((".html", ".htm", ".svg")) or mime in ("text/html", "image/svg+xml")


def _is_text_like(filename: str | None, mime_type: str | None) -> bool:
    """Classify an attachment as text-like for dump-body inclusion.

    An attachment qualifies when either:
      - Its filename extension is in ``DUMP_TEXT_EXTENSIONS``.
      - Its filename has no extension at all (e.g., a ``Makefile``).

    When neither condition holds, the attachment is treated as binary. A
    ``mime_type`` that starts with a common binary family (``image/``,
    ``video/``, ``audio/``, ``application/pdf``, ``application/zip``,
    ``application/octet-stream``) forces binary classification even if the
    filename would otherwise pass — defends against cases where a binary
    file was uploaded with a misleading extension.
    """
    if mime_type:
        lowered = mime_type.lower()
        binary_prefixes = ("image/", "video/", "audio/")
        binary_exact = {
            "application/pdf",
            "application/zip",
            "application/gzip",
            "application/x-tar",
            "application/octet-stream",
        }
        if lowered.startswith(binary_prefixes) or lowered in binary_exact:
            return False

    if not filename:
        # No filename at all: cannot classify; treat as binary to be safe.
        return False

    # Consider only the portion after the last path separator so labels like
    # ``notes/design.md`` still resolve to ``.md``.
    base = filename.rsplit("/", 1)[-1]
    if "." not in base:
        # No extension (e.g., Makefile, README) - treat as text-like.
        return True

    ext = "." + base.rsplit(".", 1)[-1].lower()
    return ext in DUMP_TEXT_EXTENSIONS


def _normalize_text(content: bytes) -> str:
    """Decode attachment bytes and normalize line endings to ``\\n``.

    Uses universal newline handling (CRLF and lone CR both become LF). Any
    decoding failure is replaced with the Unicode replacement character rather
    than crashing; the dump output is meant to be best-effort context.
    """
    text = content.decode("utf-8", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _order_attachments_for_dump(attachments: list[dict]) -> list[dict]:
    """Order attachments for dump output.

    - If exactly one attachment has ``label == "primary"``, it sorts first;
      the remainder follow in ``added_at`` descending order (newest-first).
    - Otherwise, all attachments are sorted by ``added_at`` descending.
    """
    primary = [a for a in attachments if (a.get("label") or "") == "primary"]

    def dump_sort_key(att: dict) -> tuple[str, str]:
        # ``added_at`` has second-level precision, so two attachments can share a
        # timestamp. Include ``hash`` as a stable secondary key so dump output
        # is deterministic across runs (hashes are content-addressed and thus
        # uniquely identify the attachment).
        return (att.get("added_at") or "", att.get("hash") or "")

    if len(primary) == 1:
        rest = [a for a in attachments if a is not primary[0]]
        rest.sort(key=dump_sort_key, reverse=True)
        return [primary[0], *rest]

    ordered = list(attachments)
    ordered.sort(key=dump_sort_key, reverse=True)
    return ordered


def _recommend_context_budget(task_id: str) -> ContextBudgetRecommendation:
    """Return the recommended `/execute` dump budget for ``task_id``.

    Implements the look-ahead policy used by ``bloon attachment
    recommend-budget`` so /execute can pick a deterministic, content-aware
    budget BEFORE invoking ``bloon attachment dump``. Priority order:

      1. Config override: ``task.execute.context_budget`` from
         ``project-config.yaml`` (positive int) → that value.
      2. Single primary-labeled attachment present → elevated 32KB.
      3. Multiple text-like attachments (count >= 2) → elevated 32KB.
      4. Otherwise → baseline 12KB.

    The returned dict carries the chosen budget, a human-readable reason,
    and the signals used so callers (and tests) can introspect the decision.
    Raises a ``LookupError`` if the task does not exist; callers handle the
    exit semantics.
    """
    conn = get_db()
    db_path = get_db_path()

    task = get_task(conn, task_id)
    if not task:
        raise LookupError(f"Task {task_id} not found")

    actual_id = task["id"]

    config_override = get_execute_context_budget()

    atts = get_task_attachments(conn, actual_id, db_path)

    primary_atts = [a for a in atts if (a.get("label") or "") == "primary"]
    has_single_primary = len(primary_atts) == 1

    text_attachment_count = sum(
        1
        for a in atts
        if (a.get("label") or "") != "decompose-plan"
        and _is_text_like(
            a.get("filename") or a.get("original_name") or "",
            a.get("mime_type"),
        )
    )

    signals = {
        "has_single_primary": has_single_primary,
        "text_attachment_count": text_attachment_count,
        "config_override": config_override,
    }

    if config_override is not None:
        return {
            "budget": config_override,
            "reason": "config override (project-config.yaml task.execute.context_budget)",
            "signals": signals,
        }

    if has_single_primary:
        return {
            "budget": ELEVATED_CONTEXT_BUDGET,
            "reason": "primary attachment present",
            "signals": signals,
        }

    if text_attachment_count >= 2:
        return {
            "budget": ELEVATED_CONTEXT_BUDGET,
            "reason": f"multiple text attachments ({text_attachment_count})",
            "signals": signals,
        }

    return {
        "budget": BASELINE_CONTEXT_BUDGET,
        "reason": "baseline (no elevated context signals)",
        "signals": signals,
    }


@attachment.command("recommend-budget")
@click.argument("task_id", type=TASK_ID)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def attachment_recommend_budget(task_id: str, json_output: bool) -> None:
    """Recommend a dump budget for a task based on its attachment shape.

    This is the look-ahead helper used by `/execute` (Step 2b-5b) to choose a
    content-aware budget BEFORE invoking ``bloon attachment dump``. Bloon's
    own dump CLI default stays conservative; /execute passes the recommended
    value when the task has richer executable context.

    Policy (priority order):
      1. ``task.execute.context_budget`` in ``project-config.yaml`` wins.
      2. Single ``--label primary`` attachment → elevated (32KB).
      3. Two or more text-like attachments → elevated (32KB).
      4. Otherwise → baseline (12KB).

    Text output is one line: ``<budget>  <reason>``. JSON output is a dict
    with keys ``budget``, ``reason``, ``signals`` (``has_single_primary``,
    ``text_attachment_count``, ``config_override``).
    """
    try:
        recommendation = _recommend_context_budget(task_id)
    except LookupError:
        fail(f"Task {task_id} not found")
    except Exception as exc:  # noqa: BLE001 - CLI boundary for machine helper
        fail(f"Error recommending budget for {task_id}: {type(exc).__name__}: {exc}")

    if json_output:
        click.echo(json.dumps(recommendation, indent=2))
        return

    click.echo(f"{recommendation['budget']}  {recommendation['reason']}")


@attachment.command("dump")
@click.argument("task_id", type=TASK_ID)
@click.option(
    "--budget",
    type=click.IntRange(min=0),
    default=DUMP_DEFAULT_BUDGET,
    show_default=True,
    help="Maximum bytes for description + comments + attachment bodies combined. "
    "The manifest section is always emitted regardless of this budget.",
)
def attachment_dump(task_id: str, budget: int) -> None:
    """Emit a deterministic markdown document with task context.

    Assembles the task's description, done_when, substantive comments (body length
    at or above ``DUMP_SUBSTANTIVE_COMMENT_MIN_CHARS``, newest-first, capped
    at ``DUMP_MAX_COMMENTS``), and text-like attachment bodies into a single
    markdown document for consumption by ``/execute``'s Step 2b-5b.

    Binary attachments are listed in the manifest but their bodies are never
    injected. Over-budget attachments are truncated at the remaining budget
    with a ``(truncated at budget)`` marker. Description content is always
    included, even if it alone exceeds the budget (with a manifest note).
    done_when is always included and counts toward the budget. HTML and SVG
    attachments are never inlined (listed as "not inlined: unsafe markup").

    The output is terminated by a ``### Bloon context manifest`` section that
    enumerates every loaded, truncated, or skipped item with byte counts.
    This section is never budgeted — it is a deterministic audit surface.
    """
    conn = get_db()
    db_path = get_db_path()

    task = get_task(conn, task_id)
    if not task:
        fail(f"Task {task_id} not found")

    actual_id = task["id"]
    title = task.get("title") or ""
    description_raw = task.get("description") or ""
    description = description_raw.replace("\r\n", "\n").replace("\r", "\n")

    # Comments
    all_comments = get_comments(conn, actual_id)
    total_comments = len(all_comments)
    substantive = [
        c for c in all_comments if len(c.get("body") or "") >= DUMP_SUBSTANTIVE_COMMENT_MIN_CHARS
    ]
    # Newest-first, capped. ``created_at`` has second-level precision so we
    # break ties with ``id`` (autoincrement: higher id = newer insertion).
    substantive.sort(
        key=lambda c: (c.get("created_at") or "", c.get("id") or 0),
        reverse=True,
    )
    candidate_comments = substantive[:DUMP_MAX_COMMENTS]

    # Attachments (use get_task_attachments and handle failures gracefully).
    attachment_error: str | None = None
    atts: list[dict] = []
    try:
        atts = get_task_attachments(conn, actual_id, db_path)
    except Exception as e:  # noqa: BLE001 - intentionally broad, falls into manifest
        attachment_error = f"{type(e).__name__}: {e}"
        atts = []

    ordered_atts = _order_attachments_for_dump(atts)

    # Partition into text-like (candidates for body injection) and binary.
    attachment_entries: list[DumpAttachmentEntry] = []
    for att in ordered_atts:
        filename = att.get("filename") or att.get("original_name") or ""
        mime_type = att.get("mime_type")
        is_text = _is_text_like(filename, mime_type)
        entry: DumpAttachmentEntry = {
            "hash": att["hash"],
            "filename": filename,
            "label": att.get("label"),
            "size": att.get("size") or 0,
            "mime_type": mime_type,
            "is_text": is_text,
            "status": "pending",  # loaded | truncated | skipped
            "reason": None,  # populated when skipped
            "body": None,  # populated when loaded or truncated
            "included_bytes": 0,
        }
        attachment_entries.append(entry)

    # Begin budget accounting. The manifest is never budgeted; only the body
    # sections consume bytes. Strategy:
    #   1. Description always included (counts toward budget but does not
    #      block other content if it overflows — a note is surfaced).
    #   2. Comments in newest-first order; skip any that would push over.
    #   3. Attachments in ordered list; include whole if it fits, otherwise
    #      truncate at remaining budget.
    #
    # ``budget_used`` counts the content we've committed to inject (UTF-8
    # byte length of the normalized text). This is a conservative proxy for
    # the downstream prompt size the orchestrator has to manage.
    budget_used = 0
    done_when_raw = task.get("done_when") or ""
    done_when = done_when_raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    done_when_included = bool(done_when)
    if done_when_included:
        budget_used += len(done_when.encode("utf-8"))
    description_included = bool(description)
    description_note: str | None = None
    if description_included:
        desc_bytes = len(description.encode("utf-8"))
        budget_used += desc_bytes
        if desc_bytes > budget:
            description_note = "description exceeded budget but included as mandatory"

    loaded_comments: list[dict] = []
    skipped_comment_bytes: int = 0
    for comment in candidate_comments:
        body = (comment.get("body") or "").replace("\r\n", "\n").replace("\r", "\n")
        body_bytes = len(body.encode("utf-8"))
        if budget_used + body_bytes > budget:
            skipped_comment_bytes += body_bytes
            continue
        budget_used += body_bytes
        loaded_comments.append({**comment, "body": body, "bytes": body_bytes})

    # Attachment body loading.
    for entry in attachment_entries:
        if entry.get("label") == "decompose-plan":
            # Applied plan versions are bookkeeping for `decompose --refresh`;
            # each unit already carries its slice. Listed, never inlined.
            entry["status"] = "skipped"
            entry["reason"] = f"decompose plan (read with bloon decompose {actual_id} --json)"
            continue
        if not entry["is_text"]:
            entry["status"] = "skipped"
            reason = "binary"
            if entry.get("mime_type"):
                reason = f"binary ({entry['mime_type']})"
            if _is_unsafe_markup(entry["filename"], entry.get("mime_type")):
                reason = f"not inlined: unsafe markup ({entry.get('mime_type') or 'html'})"
            entry["reason"] = reason
            continue

        try:
            content = get_attachment_content(conn, entry["hash"], db_path)
        except Exception as e:  # noqa: BLE001 - surface in manifest, keep dumping
            entry["status"] = "skipped"
            entry["reason"] = f"content read failed: {type(e).__name__}: {e}"
            continue
        if content is None:
            entry["status"] = "skipped"
            entry["reason"] = "content missing on disk"
            continue

        text = _normalize_text(content)
        text_bytes = len(text.encode("utf-8"))
        remaining = budget - budget_used
        if remaining <= 0:
            entry["status"] = "skipped"
            entry["reason"] = "over budget"
            continue
        if text_bytes <= remaining:
            entry["status"] = "loaded"
            entry["body"] = text
            entry["included_bytes"] = text_bytes
            budget_used += text_bytes
        else:
            # Truncate. Encode then decode to trim to a UTF-8 boundary.
            encoded = text.encode("utf-8")[:remaining]
            truncated = encoded.decode("utf-8", errors="ignore")
            entry["status"] = "truncated"
            entry["body"] = truncated
            entry["included_bytes"] = len(truncated.encode("utf-8"))
            budget_used += entry["included_bytes"]

    # ------------------------------------------------------------------
    # Render markdown.
    # ------------------------------------------------------------------
    lines: list[str] = []
    lines.append(f"## Bloon task context for {actual_id}: {title}")
    lines.append("")

    # Description section
    if description_included:
        lines.append("### Description")
        lines.append("")
        lines.append(description)
        lines.append("")

    # Done-when section
    if done_when_included:
        lines.append("### Done when")
        lines.append("")
        lines.append(done_when)
        lines.append("")

    # Comments section
    if loaded_comments:
        lines.append(f"### Comments ({len(loaded_comments)} of {total_comments} loaded)")
        lines.append("")
        for idx, comment in enumerate(loaded_comments, start=1):
            ts = comment.get("created_at") or ""
            lines.append(f"#### Comment {idx} ({ts})")
            lines.append("")
            lines.append(comment["body"])
            lines.append("")

    # Attachments section (only for entries that have bodies)
    body_entries = [e for e in attachment_entries if e["status"] in ("loaded", "truncated")]
    if body_entries:
        lines.append("### Attachments")
        lines.append("")
        for entry in body_entries:
            header_bits = [entry["filename"] or "(unnamed)"]
            if entry.get("label"):
                header_bits.append(f"label={entry['label']}")
            header_bits.append(f"{entry['size']} bytes")
            header_bits.append(entry["status"])
            lines.append(f"#### {header_bits[0]} ({', '.join(header_bits[1:])})")
            lines.append("")
            lines.append(entry["body"] or "")
            if entry["status"] == "truncated":
                lines.append("")
                lines.append("(truncated at budget)")
            lines.append("")

    # Manifest section (always emitted, never budgeted)
    lines.append("### Bloon context manifest")
    if description_included:
        if description_note:
            lines.append(f"- Description: included ({description_note})")
        else:
            lines.append("- Description: included")
    else:
        lines.append("- Description: omitted (empty)")

    total_substantive = len(substantive)
    lines.append(
        f"- Comments: {len(loaded_comments)} of {total_comments} loaded "
        f"(substantive threshold: body >= {DUMP_SUBSTANTIVE_COMMENT_MIN_CHARS} chars, "
        f"max {DUMP_MAX_COMMENTS})"
    )
    if total_substantive > DUMP_MAX_COMMENTS:
        lines.append(
            f"  - {total_substantive} comments met the substantive threshold; "
            f"{total_substantive - len(loaded_comments)} omitted (cap or budget)"
        )
    elif skipped_comment_bytes > 0:
        lines.append(
            f"  - {skipped_comment_bytes} bytes of substantive comment content "
            f"skipped due to budget"
        )

    if attachment_error is not None:
        lines.append(f"- Attachments: list failed: {attachment_error}")
    elif not attachment_entries:
        lines.append("- Attachments: none")
    else:
        for entry in attachment_entries:
            name = entry["filename"] or "(unnamed)"
            if entry["status"] == "loaded":
                detail = f"{entry['size']} bytes, loaded"
            elif entry["status"] == "truncated":
                detail = (
                    f"{entry['size']} bytes, truncated at budget "
                    f"({entry['included_bytes']} bytes included)"
                )
            else:
                reason = entry["reason"] or "unknown"
                detail = f"{entry['size']} bytes, skipped: {reason}"
            label_part = f", label={entry['label']}" if entry.get("label") else ""
            lines.append(f"- Attachment: {name}{label_part} ({detail})")

    if done_when_included:
        lines.append("- Done when: included")
    lines.append(f"- Budget: {budget_used} of {budget} bytes used")

    click.echo("\n".join(lines))


@main.command("attach")
@click.argument("task_id", type=TASK_ID)
@click.argument("file", required=False, type=click.Path(exists=True))
@click.option("--label", help="Label for the attachment")
@click.option(
    "--primary",
    "is_primary",
    is_flag=True,
    help="Set as the canonical primary attachment, demoting any existing primary on this task.",
)
@click.option(
    "--move",
    is_flag=True,
    help="Delete the source file once it is stored, verified and linked; kept on any failure",
)
@click.option("--stdin", "from_stdin", is_flag=True, help="Read content from stdin")
@click.option("--name", help="Filename (required with --stdin)")
@click.option("--type", "mime_type", help="Override MIME type detection")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.pass_context
def attach(ctx, **kwargs):
    """Shorthand for 'attachment add'. Attach a file to a task."""
    ctx.invoke(attachment_add, **kwargs)
