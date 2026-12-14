"""Bloon cloud sync commands using the separately installed Valt SDK."""

import hashlib
import importlib.util
import ipaddress
import json
import os
import sqlite3
import sys
import tempfile
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, nullcontext, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict
from urllib.parse import urlsplit
from uuid import UUID

import click
from rich.table import Table

from bloon.cli import cloud_content
from bloon.cli.common import (
    confirm_or_fail,
    console,
    error_console,
    fail,
    get_db,
    refresh_focus_cache,
    task_to_dict,
)
from bloon.cli.main import main
from bloon.db import (
    MAX_TASK_SEQUENCE,
    KeepReferences,
    ProjectRenameRoutes,
    check_task_sequence,
    get_prefix_reservation,
    get_project_renames,
    get_task,
    list_focus,
    list_tasks,
    preserve_task_updated_at,
    project_rename_routes,
    rekey_task_ids,
    resolve_task_alias,
    task_id_token_pattern,
)
from bloon.identity import CLAIM_FIELDS
from bloon.ids import is_valid_id, parse_friendly_id

if TYPE_CHECKING:
    from valt.client import Valt


def _require_valt(symbol: str = "Valt"):
    """Import and return a symbol from valt.client, or exit with install hint."""
    try:
        from valt import client

        return getattr(client, symbol)
    except ImportError:
        raise SystemExit(
            "The 'valt' package is required for cloud commands.\n"
            "Reinstall Bloon with the Valt client: uv tool install bloon --with valt --force\n"
            "From local checkouts: uv tool install -e /path/to/bloon "
            "--with-editable /path/to/valt --force"
        )


# ---------------------------------------------------------------------------
# Cloud config helpers
# ---------------------------------------------------------------------------

CLOUD_CONFIG_PATH = Path.home() / ".config" / "bloon" / "cloud.json"

SCHEMA_VERSION = 1
# Mirrors the server's push token bucket: 60 burst, then one per second.
_PUSH_BURST = 55
_PUSH_INTERVAL = 1.1
_PUSH_MAX_RETRIES = 5

PRODUCER = "bloon"
KIND = "task"


class CollisionRecord(TypedDict, total=False):
    """A display-id collision: one friendly id, two tasks (different uuids).

    Persisted in cloud_state and returned by the detection/plan helpers.
    ``incoming_task`` is the full remote payload, kept so a row skipped behind
    the pull cursor can be re-inserted once its id is freed. ``original_id``
    keeps its pre-normalization id for restoring a reserved redirect. A rename
    collision instead points to the live row under ``rename_source_id``. ``new_id`` is
    present only on reconcile plan entries, as is ``references``: every
    reference to the contested id sorted into ``local`` (follows the renumber),
    ``incoming`` (keeps the id) and ``ambiguous`` (kept and reported).
    total=False: a legacy record may lack ``incoming_task`` and detection
    results carry ``local_title``.
    """

    id: str
    incoming_uuid: str
    local_uuid: str | None
    incoming_title: str | None
    local_title: str | None
    incoming_task: dict | None
    original_id: str
    rename_source_id: str
    rename_project: str
    new_id: str
    references: dict[str, list[dict]]
    seen_at: str


def _load_cloud_config() -> dict | None:
    """Load cloud config from ~/.config/bloon/cloud.json."""
    if not CLOUD_CONFIG_PATH.exists():
        return None
    try:
        return json.loads(CLOUD_CONFIG_PATH.read_text())
    except (json.JSONDecodeError, OSError):
        return None


def _save_cloud_config(config: dict) -> None:
    """Save cloud config atomically with restricted permissions."""
    CLOUD_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=CLOUD_CONFIG_PATH.parent, prefix=".cloud-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(config, f, indent=2)
            f.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, CLOUD_CONFIG_PATH)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _get_valt_client():
    """Create a Valt client from cloud config. Exits on failure."""
    config = _load_cloud_config()
    if not config:
        raise click.ClickException("Cloud not configured. Run 'bloon cloud setup' first.")

    api_key = config.get("api_key")
    server_url = config.get("server_url")
    if not api_key or not server_url:
        raise click.ClickException("Invalid cloud config. Run 'bloon cloud setup' to reconfigure.")

    try:
        Valt = _require_valt("Valt")
    except SystemExit as e:
        raise click.ClickException(str(e)) from e
    return Valt(api_key=api_key, base_url=server_url)


def _get_automatic_valt_client() -> "Valt":
    """Create a short-timeout client without exiting the calling command."""
    config = _load_cloud_config()
    if not config or not config.get("api_key") or not config.get("server_url"):
        raise RuntimeError("cloud configuration is missing or invalid")
    try:
        from valt.client import Valt
    except ImportError as exc:
        raise RuntimeError("the 'valt' package is not installed") from exc
    return Valt(
        api_key=config["api_key"],
        base_url=config["server_url"],
        timeout=3.0,
    )


# ---------------------------------------------------------------------------
# Cloud state in bloon.db
# ---------------------------------------------------------------------------


# Connections currently applying one fetched task batch. A batch is one
# transaction: its helpers must neither commit nor run executescript (which
# commits first), so a failure can roll the whole batch back before any retry
# metadata or cloud state is written.
_BATCH_CONNECTIONS: set[int] = set()


def _in_batch(conn: sqlite3.Connection) -> bool:
    return id(conn) in _BATCH_CONNECTIONS


def _commit(conn: sqlite3.Connection) -> None:
    """Commit, unless the write belongs to an open task-batch transaction."""
    if not _in_batch(conn):
        conn.commit()


@contextmanager
def _task_batch(conn: sqlite3.Connection) -> Iterator[None]:
    """Apply a fetched task batch, and the state it advances, all or nothing.

    Every row change, conflict record, collision record and cursor update made
    inside commits together. Any exception rolls all of it back before the
    caller records failure metadata, so a rejected batch leaves nothing behind.
    """
    _ensure_cloud_tables(conn)
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    _BATCH_CONNECTIONS.add(id(conn))
    try:
        yield
    except BaseException:
        _BATCH_CONNECTIONS.discard(id(conn))
        conn.rollback()
        raise
    _BATCH_CONNECTIONS.discard(id(conn))
    conn.commit()


def _ensure_cloud_tables(conn: sqlite3.Connection) -> None:
    """Create cloud sync tables if they don't exist."""
    if _in_batch(conn):
        return  # created before the batch began; executescript would commit
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS cloud_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS cloud_conflicts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL,
            local_snapshot TEXT NOT NULL,
            remote_snapshot TEXT NOT NULL,
            resolved_at TEXT DEFAULT (datetime('now')),
            resolution TEXT DEFAULT 'server_wins'
        );
        CREATE TABLE IF NOT EXISTS cloud_deletes (
            task_uuid TEXT PRIMARY KEY,
            task_id TEXT,
            deleted_at TEXT DEFAULT (datetime('now')),
            snapshot TEXT
        );
        CREATE TABLE IF NOT EXISTS cloud_pending_parents (
            task_uuid TEXT PRIMARY KEY,
            parent_id TEXT NOT NULL,
            parent_uuid TEXT
        );
    """)
    _add_column_if_missing(conn, "cloud_pending_parents", "parent_uuid", "TEXT")
    _ensure_remote_applied(conn)
    _migrate_cloud_deletes(conn)
    cloud_content.ensure_content_tables(conn)


def _migrate_cloud_deletes(conn: sqlite3.Connection) -> None:
    """Re-key an existing cloud_deletes journal from friendly id to uuid.

    CREATE TABLE IF NOT EXISTS silently leaves an existing table alone, so a
    database created before tombstones moved to uuid keys keeps the old shape
    and every push dies on a missing column. Rows are carried over by joining
    tasks on the friendly id; any whose task no longer exists are dropped,
    since a tombstone for an unknown task cannot be addressed to the remote.
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(cloud_deletes)")}
    if not cols or "task_uuid" in cols:
        return
    conn.executescript("""
        CREATE TABLE cloud_deletes_new (
            task_uuid TEXT PRIMARY KEY,
            task_id TEXT,
            deleted_at TEXT DEFAULT (datetime('now')),
            snapshot TEXT
        );
        INSERT OR IGNORE INTO cloud_deletes_new (task_uuid, task_id, deleted_at, snapshot)
        SELECT t.uuid, d.task_id, d.deleted_at, d.snapshot
          FROM cloud_deletes d JOIN tasks t ON t.id = d.task_id
         WHERE t.uuid IS NOT NULL AND t.uuid != '';
        DROP TABLE cloud_deletes;
        ALTER TABLE cloud_deletes_new RENAME TO cloud_deletes;
    """)
    conn.commit()


def _get_cloud_state(conn: sqlite3.Connection, key: str) -> str | None:
    """Get a cloud state value."""
    _ensure_cloud_tables(conn)
    row = conn.execute("SELECT value FROM cloud_state WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def _set_cloud_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    """Set a cloud state value."""
    _ensure_cloud_tables(conn)
    conn.execute(
        "INSERT OR REPLACE INTO cloud_state (key, value) VALUES (?, ?)",
        (key, value),
    )
    _commit(conn)


def _add_column_if_missing(conn: sqlite3.Connection, table: str, column: str, decl: str) -> None:
    """Add a nullable column to a sync-state table created by an older build."""
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    if cols and column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def _ensure_remote_applied(conn: sqlite3.Connection) -> None:
    """Prepare what push selection consults besides the watermark itself.

    That is the per-row pull, scoped-push and detachment records, and the SQL
    function that compares row timestamps with the watermark as instants.
    """
    conn.create_function("bloon_at_or_after", 2, _at_or_after)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS cloud_remote_applied (
            task_uuid TEXT PRIMARY KEY,
            updated_at TEXT NOT NULL,
            parent_uuid TEXT
        )"""
    )
    _add_column_if_missing(conn, "cloud_remote_applied", "parent_uuid", "TEXT")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS cloud_pushed_versions (
            task_uuid TEXT PRIMARY KEY,
            updated_at TEXT NOT NULL
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS cloud_detachments (
            task_uuid TEXT PRIMARY KEY,
            updated_at TEXT,
            published INTEGER NOT NULL DEFAULT 0
        )"""
    )


def _record_remote_applied(
    conn: sqlite3.Connection, task_uuid: str, parent_uuid: str | None = None
) -> None:
    """Remember that a pull wrote this task row, at the timestamp it now holds.

    A pulled row keeps the remote updated_at, which is usually later than the
    push watermark. Without this record the row looks like a local edit: it is
    echoed back, logged as a false conflict, and a large incoming batch exceeds
    the automatic push limit and wedges push. A later local edit restamps
    updated_at, so the record stops matching and the row is pending again.

    The record is also the origin evidence ``bloon cloud reconcile`` uses: a
    row that still matches it holds references the sender wrote, so a renumber
    of the local side must not drag them along. ``parent_uuid`` is the parent
    the sender named, when its payload carried one.
    """
    conn.execute(
        """INSERT OR REPLACE INTO cloud_remote_applied (task_uuid, updated_at, parent_uuid)
           SELECT uuid, updated_at, ? FROM tasks WHERE uuid = ?""",
        (parent_uuid, task_uuid),
    )


# Rows edited here since the last successful push: touched after the
# watermark, not exactly as a pull left them, and not exactly as a
# project-scoped push already sent them. Takes the push watermark, or None when
# no push has covered every row yet: every row then counts as touched, and the
# per-row records alone say which versions the remote already has.
_LOCALLY_EDITED = """bloon_at_or_after(updated_at, ?) AND NOT EXISTS (
    SELECT 1 FROM cloud_remote_applied a
     WHERE a.task_uuid = tasks.uuid AND a.updated_at = tasks.updated_at)
    AND NOT EXISTS (
    SELECT 1 FROM cloud_pushed_versions p
     WHERE p.task_uuid = tasks.uuid AND p.updated_at = tasks.updated_at)"""

# Rows to push: edited here, or detached from a deleted parent by a pull that
# has since read every remote change (see _record_detachment).
_LOCALLY_CHANGED = f"""(({_LOCALLY_EDITED}) OR EXISTS (
    SELECT 1 FROM cloud_detachments d WHERE d.task_uuid = tasks.uuid AND d.published))"""


def _mark_pushed(conn: sqlite3.Connection, watermark: str) -> None:
    """Advance the push watermark after a push that covered every pending row.

    Pull records are kept, not pruned: push selection ignores them once the
    watermark passes, and reconcile needs them to tell pulled references from
    local ones (one row per task uuid, so the table stays bounded). Versions a
    scoped push recorded below the new watermark no longer matter.
    """
    _ensure_remote_applied(conn)
    conn.execute(
        "DELETE FROM cloud_pushed_versions WHERE NOT bloon_at_or_after(updated_at, ?)",
        (watermark,),
    )
    _set_cloud_state(conn, "push_watermark", watermark)


def _mark_rows_pushed(conn: sqlite3.Connection, rows: Iterable) -> None:
    """Record exact versions a push sent that the watermark does not cover.

    A scoped push selects only some pending rows, so advancing the global
    watermark would hide every other project's edits. Each sent version is
    remembered instead; a later edit restamps updated_at and is pending again.
    """
    _ensure_remote_applied(conn)
    conn.executemany(
        "INSERT OR REPLACE INTO cloud_pushed_versions (task_uuid, updated_at) VALUES (?, ?)",
        [(row["uuid"], row["updated_at"]) for row in rows if row["updated_at"] is not None],
    )
    _commit(conn)


def _record_detachment(conn: sqlite3.Connection, task_uuid: str) -> None:
    """Remember that a pull moved this task to the root, at its current version.

    The row keeps its updated_at, so a newer remote version still wins however
    it is ordered or paged. The change is selected for push only once a pull
    has read everything (_publish_detachments), and gets its own timestamp
    only when that push succeeds (_outgoing_rows).
    """
    conn.execute(
        """INSERT OR REPLACE INTO cloud_detachments (task_uuid, updated_at, published)
           SELECT uuid, updated_at, 0 FROM tasks WHERE uuid = ?""",
        (task_uuid,),
    )


def _publish_detachments(conn: sqlite3.Connection) -> None:
    """Make detachments pushable, once a pull has applied every remote version.

    A child that still names a deleted parent, because its sender had not seen
    the deletion, is detached here too: its deferred link can never resolve.
    """
    orphaned = conn.execute(
        """SELECT pending.task_uuid FROM cloud_pending_parents pending
             JOIN cloud_task_tombstones gone ON gone.task_uuid = pending.parent_uuid"""
    ).fetchall()
    for row in orphaned:
        _set_pending_parent(conn, row["task_uuid"], None)
        _record_detachment(conn, row["task_uuid"])
    conn.execute(
        """DELETE FROM cloud_detachments WHERE NOT EXISTS (
               SELECT 1 FROM tasks WHERE tasks.uuid = cloud_detachments.task_uuid)"""
    )
    conn.execute("UPDATE cloud_detachments SET published = 1")


class StampedRow(TypedDict):
    """A row pushed under a timestamp it does not hold locally yet."""

    uuid: str
    stored_at: str | None  # updated_at when the row was selected
    updated_at: str  # updated_at as sent


def _outgoing_rows(
    conn: sqlite3.Connection, tasks: Iterable, now: str
) -> tuple[list[dict], list[StampedRow]]:
    """The rows to send, timestamped so that peers accept them.

    Peers ignore a version that is not newer than theirs, and refuse a batch
    holding an unreadable updated_at. A detached row still at the version it
    was detached from, and a row whose timestamp cannot be read, are therefore
    sent with a new one. The stored row keeps its own until the push succeeds:
    a failed push must not make it beat a newer remote version.
    """
    detached = {
        row["task_uuid"]: row["updated_at"]
        for row in conn.execute("SELECT task_uuid, updated_at FROM cloud_detachments")
    }
    rows: list[dict] = []
    stamped: list[StampedRow] = []
    for task in tasks:
        row = dict(task)
        rows.append(row)
        task_uuid, stored = row["uuid"], row["updated_at"]
        instant = _sync_instant(stored)
        if instant is not None and (task_uuid not in detached or detached[task_uuid] != stored):
            continue
        sent = now
        boundary = _sync_instant(now)
        if instant is not None and boundary is not None and instant >= boundary:
            # Stored ahead of this clock; go just past it.
            try:
                later = instant + timedelta(milliseconds=1)
            except OverflowError:
                continue
            sent = later.isoformat(timespec="milliseconds")
        row["updated_at"] = sent
        stamped.append({"uuid": task_uuid, "stored_at": stored, "updated_at": sent})
    return rows, stamped


def _settle_pushed_rows(
    conn: sqlite3.Connection, rows: list[dict], stamped: list[StampedRow]
) -> None:
    """After a successful push, adopt the timestamps sent and end detachments.

    A row edited while the push ran keeps its newer timestamp and is pending.
    """
    conn.executemany(
        "UPDATE tasks SET updated_at = ? WHERE uuid = ? AND updated_at IS ?",
        [(row["updated_at"], row["uuid"], row["stored_at"]) for row in stamped],
    )
    conn.executemany(
        "DELETE FROM cloud_detachments WHERE task_uuid = ?", [(row["uuid"],) for row in rows]
    )
    _mark_rows_pushed(conn, stamped)


def _has_local_changes(conn: sqlite3.Connection, task_id: str) -> bool:
    """Whether a task was edited locally since the last successful push.

    A detachment alone is not an edit a newer remote version could discard.
    Derived from updated_at, which every write path already maintains. The
    previous design kept a cloud_dirty table that nothing ever wrote to, so
    this check silently returned False forever and took conflict detection
    and pull --full's orphan guard down with it.
    """
    _ensure_remote_applied(conn)
    watermark = _get_cloud_state(conn, "push_watermark")
    row = conn.execute(
        f"SELECT 1 FROM tasks WHERE id = ? AND {_LOCALLY_EDITED}",
        (task_id, watermark),
    ).fetchone()
    return row is not None


def _sync_instant(value: object) -> datetime | None:
    """Read a stored or remote timestamp as an aware instant.

    A Z or UTC offset names its instant. Naive values follow how they were
    written: the updated_at trigger and Python's isoformat write local time
    with a 'T' separator, while the column default CURRENT_TIMESTAMP writes
    UTC with a space separator. Returns None for anything unreadable, and
    for a time at either end of the calendar that has no UTC equivalent. It
    never raises: SQLite aborts the whole query when bloon_at_or_after does.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if not parsed.tzinfo and len(text) > 10 and text[10] == " ":
            return parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    except (ValueError, OverflowError, OSError):
        return None


def _at_or_after(value: object, boundary: object) -> int | None:
    """SQL helper: whether a row timestamp is at or after a push watermark.

    Compares normalized instants, so stored rows in any accepted format order
    correctly against the watermark. Unreadable values fall back to the text
    comparison push selection used before; a NULL stays NULL. With no
    watermark there is no boundary, so every row is after it.
    """
    if not boundary:
        return 1
    instant, limit = _sync_instant(value), _sync_instant(boundary)
    if instant is not None and limit is not None:
        return int(instant >= limit)
    if not isinstance(value, str) or not isinstance(boundary, str):
        return None
    return int(value >= boundary)


def _remote_is_newer(local_row, remote: dict) -> bool:
    """Whether the remote payload is strictly newer than the local row.

    Compared as instants, not text: '2026-01-10 23:00' sorts before
    '2026-01-10T09:00' as a string. When either timestamp is missing or
    unreadable this returns True so the row is still applied and, if it also
    changed locally, recorded as a conflict. Failing toward "apply and log"
    keeps the ambiguous case visible instead of dropping it.
    """
    local_updated = _sync_instant(local_row["updated_at"])
    remote_updated = _sync_instant(remote.get("updated_at"))
    if local_updated is None or remote_updated is None:
        return True
    return remote_updated > local_updated


def _log_conflict(
    conn: sqlite3.Connection,
    task_id: str,
    local_snapshot: dict,
    remote_snapshot: dict,
) -> None:
    """Log a conflict for audit purposes."""
    conn.execute(
        "INSERT INTO cloud_conflicts (task_id, local_snapshot, remote_snapshot) VALUES (?, ?, ?)",
        (
            task_id,
            json.dumps(local_snapshot, default=str),
            json.dumps(remote_snapshot, default=str),
        ),
    )
    _commit(conn)


def _journal_delete(
    conn: sqlite3.Connection,
    task_uuid: str,
    task_id: str,
    snapshot: dict | None = None,
) -> None:
    """Record a task deletion in the delete journal for sync.

    Keyed by UUID because that is what the remote matches on; the friendly id
    is kept only so the journal is legible to a human.
    """
    conn.execute(
        "INSERT OR REPLACE INTO cloud_deletes (task_uuid, task_id, snapshot) VALUES (?, ?, ?)",
        (
            task_uuid,
            task_id,
            json.dumps(snapshot, default=str) if snapshot else None,
        ),
    )
    conn.commit()


def _get_pending_deletes(conn: sqlite3.Connection) -> list[str]:
    """UUIDs of tasks pending deletion sync."""
    rows = conn.execute("SELECT task_uuid FROM cloud_deletes").fetchall()
    return [r["task_uuid"] for r in rows]


def _clear_deletes(conn: sqlite3.Connection, task_uuids: list[str]) -> None:
    """Clear delete journal entries (by UUID) after a successful push."""
    if not task_uuids:
        return
    placeholders = ",".join("?" for _ in task_uuids)
    conn.execute(
        f"DELETE FROM cloud_deletes WHERE task_uuid IN ({placeholders})",
        task_uuids,
    )
    # Content for these tasks may still arrive from a peer; remember they are
    # gone so it is dropped rather than held forever awaiting the task.
    cloud_content.record_task_tombstones(conn, task_uuids)
    conn.commit()


# ---------------------------------------------------------------------------
# Task serialization
# ---------------------------------------------------------------------------


# Task-row columns carried in the sync payload but not in ``task_to_dict``
# (which also shapes CLI JSON output). ``expectations`` travels as its stored
# JSON text.
_TASK_ROW_SYNC_EXTRAS = (
    "session_id",
    "session_source",
    "state_reason",
    "expectations",
    "started_at",
)


def _task_to_entry(task: dict, conn: sqlite3.Connection) -> dict:
    """Serialize a bloon task to a Valt entry dict.

    Archived tasks are synced as normal entries with status=archived.
    is_deleted is reserved for true hard deletes only.
    Comments are excluded from sync content for v1 because comment IDs
    are local autoincrement integers that collide across devices.

    source_id is the task UUID, never the friendly id. Friendly ids come from
    a per-project counter guarded by the SQLite writer lock, which is per-file
    and so per-machine: two machines offline mint the same id for unrelated
    tasks, and Valt upserts by source_id last-writer-wins. Keying on the UUID
    is what stops one machine's task silently overwriting the other's.
    """
    task_dict = task_to_dict(task)
    task_dict.update({key: task.get(key) for key in _TASK_ROW_SYNC_EXTRAS})
    task_uuid = task["uuid"]
    task_dict["uuid"] = task_uuid
    parent_id, parent_uuid = _outgoing_parent(conn, task)
    task_dict["parent_id"] = parent_id
    task_dict["parent_uuid"] = parent_uuid
    content = json.dumps(task_dict, default=str)

    metadata = {
        "project": task["project"],
        "status": task["status"],
        "priority": task["priority"],
        "friendly_id": task["id"],
    }
    if parent_id:
        metadata["parent_id"] = parent_id

    return {
        "producer": PRODUCER,
        "kind": KIND,
        "source_id": task_uuid,
        "schema_version": SCHEMA_VERSION,
        "content": content,
        "metadata": metadata,
        "is_deleted": False,
    }


def _outgoing_parent(conn: sqlite3.Connection, task: dict) -> tuple[str | None, str | None]:
    """The parent link to publish for a task: friendly id plus parent uuid.

    The friendly id is a label that can name a different task on the receiver,
    so the parent's uuid travels with it and receivers resolve by uuid first.
    Older receivers ignore the extra key and keep resolving by friendly id.

    A child whose link is still deferred here (``cloud_pending_parents``) has
    no local parent_id, but it does have a parent. Publishing NULL would erase
    that link for every peer on the next edit, so the deferred link is sent.
    """
    parent_id = task.get("parent_id")
    if parent_id:
        row = conn.execute("SELECT uuid FROM tasks WHERE id = ?", (parent_id,)).fetchone()
        return parent_id, (row["uuid"] if row and row["uuid"] else None)
    has_pending = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'cloud_pending_parents'"
    ).fetchone()
    if has_pending and task.get("uuid"):
        row = conn.execute(
            "SELECT parent_id, parent_uuid FROM cloud_pending_parents WHERE task_uuid = ?",
            (task["uuid"],),
        ).fetchone()
        if row:
            return row["parent_id"], row["parent_uuid"]
    return None, None


def _entry_to_task_dict(entry) -> dict | None:
    """Leniently deserialize a Valt SyncEntry for read-only previews and scans.

    Pull paths that change local state use _decode_remote_tasks instead.
    """
    if entry.is_deleted:
        return None
    try:
        return json.loads(entry.content)
    except (ValueError, TypeError, RecursionError):
        return None


class InvalidRemoteTaskError(ValueError):
    """A fetched non-tombstone task entry does not meet the task contract."""


def _decode_remote_tasks(entries: list) -> list[dict | None]:
    """Strictly decode every non-tombstone entry before any of them is applied.

    Both pull paths call this before mutating anything, so one malformed entry
    stops the pull with the cursor, bootstrap state and push guard untouched
    and no orphan reconciliation driven by an invalid fetched set. A corrected
    entry then applies on retry. Returns one payload per entry, None for a
    tombstone.
    """
    decoded: list[dict | None] = []
    for entry in entries:
        if not _is_remote_uuid(entry.source_id):
            raise InvalidRemoteTaskError(
                f"remote task source_id {entry.source_id!r} must be a UUID"
            )
        if entry.is_deleted:
            decoded.append(None)
            continue
        try:
            task_dict = json.loads(entry.content)
        except (ValueError, TypeError, RecursionError) as e:
            # ValueError covers the decoder's refusal of an oversized integer,
            # which is not a JSONDecodeError.
            raise InvalidRemoteTaskError(
                f"remote task {entry.source_id} has invalid task content: not valid JSON"
            ) from e
        try:
            _validate_remote_task_payload(task_dict)
            if task_dict.get("uuid") not in (None, entry.source_id):
                raise ValueError("field 'uuid' must match the source ID")
            if task_dict.get("parent_uuid") == entry.source_id:
                raise ValueError("field 'parent' names the task as its own parent")
        except ValueError as e:
            raise InvalidRemoteTaskError(
                f"remote task {entry.source_id} has invalid task content: {e}"
            ) from e
        decoded.append(task_dict)
    return decoded


def _parent_links(conn: sqlite3.Connection) -> dict[str, str]:
    """The stored hierarchy, as child uuid to parent uuid."""
    return {
        row["uuid"]: row["parent_uuid"]
        for row in conn.execute(
            """SELECT t.uuid, p.uuid AS parent_uuid
                 FROM tasks t JOIN tasks p ON p.id = t.parent_id"""
        )
    }


def _reject_new_parent_cycles(conn: sqlite3.Connection, before: dict[str, str]) -> None:
    """Refuse an applied batch whose parent links close a cycle.

    Reads the rows the open transaction is about to commit, so skipped older
    versions, display-id collisions and deferred links count exactly as they
    were applied. Only a cycle through a link that changed is refused; a
    pre-existing local cycle is not this batch's doing.
    """
    parents = _parent_links(conn)
    for start, parent in parents.items():
        if before.get(start) == parent:
            continue
        seen: set[str] = set()
        node: str | None = parent
        while node and node not in seen:
            if node == start:
                raise InvalidRemoteTaskError(
                    f"remote task {start} has invalid task content: its parent links form a cycle"
                )
            seen.add(node)
            node = parents.get(node)


_PULL_REQUIRED = "pull_required"


def _decode_remote_batch(conn: sqlite3.Connection, entries: list) -> list[dict | None]:
    """Decode and validate a fetched batch before it is applied.

    A rejected batch persists a pull requirement. Validation leaves the push
    guard as it was, so this is what keeps a manual or automatic push from
    sending stale local rows over the newer remote versions that were not
    read. Only a successful pull clears it.
    """
    try:
        return _decode_remote_tasks(entries)
    except InvalidRemoteTaskError:
        _set_cloud_state(conn, _PULL_REQUIRED, "true")
        raise


@contextmanager
def _pull_batch(conn: sqlite3.Connection) -> Iterator[None]:
    """Apply a decoded batch under the push guard, then check its hierarchy.

    Pushes stay blocked until the caller records a completed pull. The parent
    links are checked under the writer lock, before commit. A refused batch
    ends like one refused by _decode_remote_batch: nothing applied, the guard
    as it was and a pull required.
    """
    blocked = _get_cloud_state(conn, "auto_sync_push_blocked")
    _set_cloud_state(conn, "auto_sync_push_blocked", "true")
    try:
        with _task_batch(conn):
            before = _parent_links(conn)
            yield
            _reject_new_parent_cycles(conn, before)
    except InvalidRemoteTaskError:
        _set_cloud_state(conn, _PULL_REQUIRED, "true")
        _set_cloud_state(conn, "auto_sync_push_blocked", blocked or "false")
        raise


def _pull_required(conn: sqlite3.Connection) -> bool:
    return _get_cloud_state(conn, _PULL_REQUIRED) == "true"


class ParentLink(TypedDict):
    """Where a pulled task's parent link goes: now, or deferred."""

    parent_id: str | None  # link to write into tasks.parent_id now
    pending_id: str | None  # deferred link, by the sender's friendly id
    pending_uuid: str | None  # deferred link's parent uuid, when known


def _contested_incoming_uuids(conn: sqlite3.Connection, task_id: str) -> set[str]:
    """Incoming uuids of live recorded collisions on ``task_id``.

    Non-empty means a pulled row that names ``task_id`` most likely means the
    remote task skipped at that id, not the local task that holds it here.
    Reads cloud_state directly: this runs mid-write, and the cloud_state
    helpers run DDL that would commit the caller's open transaction.
    """
    try:
        row = conn.execute("SELECT value FROM cloud_state WHERE key = 'id_collisions'").fetchone()
    except sqlite3.OperationalError:
        return set()
    try:
        items = json.loads(row["value"]) if row else []
    except (json.JSONDecodeError, TypeError):
        return set()
    holder = conn.execute("SELECT uuid FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if holder is None:
        return set()
    found: set[str] = set()
    for rec in items if isinstance(items, list) else []:
        if not isinstance(rec, dict) or rec.get("id") != task_id:
            continue
        incoming_uuid = rec.get("incoming_uuid")
        if not isinstance(incoming_uuid, str) or incoming_uuid == holder["uuid"]:
            continue
        incoming = conn.execute("SELECT id FROM tasks WHERE uuid = ?", (incoming_uuid,)).fetchone()
        if (incoming["id"] if incoming else None) != rec.get("rename_source_id"):
            continue  # already converged here under another id
        found.add(incoming_uuid)
    return found


def _parent_link_for_remote_task(conn: sqlite3.Connection, task_dict: dict) -> ParentLink:
    """Return the immediately safe parent and any link that must be deferred.

    Valt orders changes by server sequence, not task hierarchy. A child can
    therefore arrive in an earlier page than a parent created in the same
    remote backlog. Keep foreign-key enforcement enabled and insert the child
    temporarily at the root; the intended link is journaled by the caller and
    restored once the parent appears.

    The sender's parent_id is its friendly id, which may name a different task
    here. A payload carrying ``parent_uuid`` is resolved by uuid alone. An
    older payload is resolved by friendly id, except when that id is a
    recorded display-id collision: then the sender meant the remote task that
    was skipped at that id, so the link waits for it rather than attaching the
    child to the unrelated local task that holds the label.
    """
    parent_id = task_dict.get("parent_id") or None
    parent_uuid = task_dict.get("parent_uuid") or None
    if not parent_id and not parent_uuid:
        return {"parent_id": None, "pending_id": None, "pending_uuid": None}
    if parent_uuid:
        row = conn.execute("SELECT id FROM tasks WHERE uuid = ?", (parent_uuid,)).fetchone()
        if row:
            return {"parent_id": row["id"], "pending_id": None, "pending_uuid": None}
        return {
            "parent_id": None,
            "pending_id": parent_id or parent_uuid,
            "pending_uuid": parent_uuid,
        }
    contested = _contested_incoming_uuids(conn, parent_id)
    if contested:
        only = next(iter(contested)) if len(contested) == 1 else None
        return {"parent_id": None, "pending_id": parent_id, "pending_uuid": only}
    if conn.execute("SELECT 1 FROM tasks WHERE id = ?", (parent_id,)).fetchone():
        return {"parent_id": parent_id, "pending_id": None, "pending_uuid": None}
    return {"parent_id": None, "pending_id": parent_id, "pending_uuid": None}


def _set_pending_parent(
    conn: sqlite3.Connection,
    task_uuid: str,
    parent_id: str | None,
    parent_uuid: str | None = None,
) -> None:
    """Record or clear a remote parent link as part of the current write."""
    if parent_id:
        conn.execute(
            "INSERT OR REPLACE INTO cloud_pending_parents (task_uuid, parent_id, parent_uuid) "
            "VALUES (?, ?, ?)",
            (task_uuid, parent_id, parent_uuid),
        )
    else:
        conn.execute(
            "DELETE FROM cloud_pending_parents WHERE task_uuid = ?",
            (task_uuid,),
        )


def _set_parent(conn: sqlite3.Connection, task_uuid: str, parent_id: str | None) -> None:
    """Change only a pulled row's parent link, keeping its timestamp.

    The database trigger stamps ordinary edits. This is remote replay, so the
    timestamp is restored; otherwise the row is mistaken for a local edit.
    """
    row = conn.execute("SELECT updated_at FROM tasks WHERE uuid = ?", (task_uuid,)).fetchone()
    conn.execute("UPDATE tasks SET parent_id = ? WHERE uuid = ?", (parent_id, task_uuid))
    conn.execute(
        "UPDATE tasks SET updated_at = ? WHERE uuid = ? AND updated_at IS NOT ?",
        (row["updated_at"], task_uuid, row["updated_at"]),
    )


def _resolve_pending_parent_links(conn: sqlite3.Connection, *, commit: bool = True) -> int:
    """Restore deferred links whose parent rows have reached this machine.

    A link with a parent uuid resolves to whatever friendly id that task has
    here. One without resolves by friendly id, but never while that id is a
    live recorded collision: the label then names the wrong task.
    """
    by_uuid = conn.execute(
        """SELECT pending.task_uuid, parent.id AS parent_id
             FROM cloud_pending_parents pending
             JOIN tasks child ON child.uuid = pending.task_uuid
             JOIN tasks parent ON parent.uuid = pending.parent_uuid
            WHERE pending.parent_uuid IS NOT NULL"""
    ).fetchall()
    by_id = [
        row
        for row in conn.execute(
            """SELECT pending.task_uuid, pending.parent_id
                 FROM cloud_pending_parents pending
                 JOIN tasks child ON child.uuid = pending.task_uuid
                 JOIN tasks parent ON parent.id = pending.parent_id
                WHERE pending.parent_uuid IS NULL"""
        ).fetchall()
        if not _contested_incoming_uuids(conn, row["parent_id"])
    ]
    rows = [*by_uuid, *by_id]
    for row in rows:
        _set_parent(conn, row["task_uuid"], row["parent_id"])
        conn.execute(
            "DELETE FROM cloud_pending_parents WHERE task_uuid = ?",
            (row["task_uuid"],),
        )
    conn.execute(
        """DELETE FROM cloud_pending_parents
            WHERE NOT EXISTS (
                SELECT 1 FROM tasks
                 WHERE tasks.uuid = cloud_pending_parents.task_uuid
            )"""
    )
    if commit:
        _commit(conn)
    return len(rows)


def _apply_remote_tombstone(
    conn: sqlite3.Connection, local: sqlite3.Row, tombstoned: set[str]
) -> list[str]:
    """Delete a task for a remote tombstone without losing unsent descendants.

    Deleting the row cascades to its subtree, comments and attachment links.
    The sender journals a tombstone for every descendant it deleted, so a
    descendant without one in this batch is work the sender never saw (created
    or moved here). It is detached to the root, and the detachment is recorded
    for a later push (see _record_detachment). Returns the worktree roots
    whose focus pointed into the deleted subtree.
    """
    deleted_ids = {local["id"]}
    frontier = [local["id"]]
    detached: list[str] = []
    while frontier:
        parent_id = frontier.pop()
        for child in conn.execute(
            "SELECT id, uuid FROM tasks WHERE parent_id = ?", (parent_id,)
        ).fetchall():
            if child["id"] in deleted_ids:
                continue  # a pre-existing cycle
            if child["uuid"] in tombstoned:
                deleted_ids.add(child["id"])
                frontier.append(child["id"])
            else:
                detached.append(child["uuid"])
    for task_uuid in detached:
        _set_parent(conn, task_uuid, None)
        _record_detachment(conn, task_uuid)
    roots = [row["worktree_root"] for row in list_focus(conn) if row["task_id"] in deleted_ids]
    conn.executemany("DELETE FROM focus WHERE task_id = ?", [(i,) for i in deleted_ids])
    conn.execute("DELETE FROM tasks WHERE uuid = ?", (local["uuid"],))
    _set_pending_parent(conn, local["uuid"], None)
    return roots


def _refresh_focus_caches(conn: sqlite3.Connection, roots: Iterable[str]) -> None:
    """Reflect focus a pull changed into the shell caches, after commit."""
    for root in dict.fromkeys(roots):
        refresh_focus_cache(conn, root)


@contextmanager
def _remote_write(conn: sqlite3.Connection) -> Iterator[None]:
    """Suppress content journaling for a write, inside or outside a task batch."""
    if not _in_batch(conn):
        with cloud_content.applying_remote(conn):
            yield
        return
    conn.execute("INSERT OR IGNORE INTO sync_apply_guard (active) VALUES (1)")
    yield
    conn.execute("DELETE FROM sync_apply_guard")


# ---------------------------------------------------------------------------
# Automatic command-boundary sync
# ---------------------------------------------------------------------------

_AUTO_SYNC_ACTIVE = False
_AUTO_PULL_INTERVAL_SECONDS = 60
_AUTO_BACKOFF_MAX_SECONDS = 300
_AUTO_PUSH_MAX_ENTRIES = 100


def _auto_now() -> datetime:
    """Clock seam for deterministic automatic-sync tests."""
    return datetime.now()


def _push_watermark_boundary(now: datetime) -> str:
    """Match the millisecond precision of the updated_at database trigger."""
    return now.isoformat(timespec="milliseconds")


def _format_relative_datetime(value: str, now: datetime | None = None) -> str:
    """Render an ISO timestamp as a compact human-readable age."""
    if value in {"never", "none", ""}:
        return value
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value

    if now is None:
        now = datetime.now(timestamp.tzinfo) if timestamp.tzinfo else datetime.now()
    elif timestamp.tzinfo and not now.tzinfo:
        now = now.replace(tzinfo=timestamp.tzinfo)
    elif now.tzinfo and not timestamp.tzinfo:
        timestamp = timestamp.replace(tzinfo=now.tzinfo)

    delta_seconds = (timestamp - now).total_seconds()
    future = delta_seconds > 0
    seconds = int(abs(delta_seconds))
    if seconds < 1:
        return "just now"

    units = (
        (365 * 24 * 60 * 60, "year"),
        (30 * 24 * 60 * 60, "month"),
        (7 * 24 * 60 * 60, "week"),
        (24 * 60 * 60, "day"),
        (60 * 60, "hour"),
        (60, "minute"),
        (1, "second"),
    )
    for unit_seconds, label in units:
        if seconds >= unit_seconds:
            count = seconds // unit_seconds
            phrase = f"{count} {label}{'' if count == 1 else 's'}"
            return f"in {phrase}" if future else f"{phrase} ago"
    return "just now"


def automatic_sync_status(
    conn: sqlite3.Connection | None = None,
) -> tuple[bool, str]:
    """Return whether this invocation may auto-sync, and why."""
    override = os.environ.get("BLOON_AUTO_SYNC")
    if override == "0":
        return False, "disabled by BLOON_AUTO_SYNC=0"
    if os.environ.get("BLOON_DB_PATH") and override != "1":
        return False, "disabled for overridden database"
    config = _load_cloud_config()
    if not config:
        return False, "cloud is not configured"
    if not config.get("api_key") or not config.get("server_url"):
        return False, "cloud configuration is invalid"
    if importlib.util.find_spec("fcntl") is None:
        return False, "automatic sync is unsupported on this platform"
    if conn is not None and _get_cloud_state(conn, "bootstrapped") != "true":
        return False, "awaiting initial 'bloon cloud pull'"
    return True, "configured"


def _auto_state_time(conn: sqlite3.Connection, key: str) -> datetime | None:
    value = _get_cloud_state(conn, key)
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _auto_lock_path() -> Path:
    """Use a per-database lock so unrelated isolated DBs do not contend."""
    from bloon.config import get_db_path

    state_root = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    lock_dir = state_root / "bloon"
    lock_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(lock_dir, 0o700)
    except OSError:
        pass
    digest = hashlib.sha256(str(get_db_path().resolve()).encode()).hexdigest()[:16]
    return lock_dir / f"cloud-sync-{digest}.lock"


@contextmanager
def _automatic_sync_lock() -> Iterator[bool]:
    """Acquire the interprocess sync lock without ever waiting."""
    try:
        import fcntl
    except ImportError:
        yield False
        return

    handle = None
    acquired = False
    try:
        path = _auto_lock_path()
        handle = path.open("a+")
        os.chmod(path, 0o600)
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except BlockingIOError:
            pass
    except OSError:
        yield False
        return
    try:
        yield acquired
    finally:
        if acquired and handle is not None:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        if handle is not None:
            handle.close()


def _auto_backoff_active(conn: sqlite3.Connection, phase: str) -> bool:
    next_retry = _auto_state_time(conn, f"auto_sync_{phase}_next_retry_at")
    return next_retry is not None and _auto_now() < next_retry


def _record_auto_failure(conn: sqlite3.Connection, phase: str, exc: BaseException) -> None:
    now = _auto_now()
    raw_count = _get_cloud_state(conn, f"auto_sync_{phase}_retry_count") or "0"
    try:
        retry_count = int(raw_count) + 1
    except ValueError:
        retry_count = 1
    delay = min(_AUTO_BACKOFF_MAX_SECONDS, 5 * (2 ** (retry_count - 1)))
    message = " ".join(str(exc).split())[:500] or type(exc).__name__
    _set_cloud_state(conn, "auto_sync_last_failure_at", now.isoformat())
    _set_cloud_state(conn, "auto_sync_last_failure_phase", phase)
    _set_cloud_state(conn, "auto_sync_last_error", message)
    _set_cloud_state(conn, f"auto_sync_{phase}_retry_count", str(retry_count))
    _set_cloud_state(
        conn,
        f"auto_sync_{phase}_next_retry_at",
        (now + timedelta(seconds=delay)).isoformat(),
    )


def _record_auto_success(conn: sqlite3.Connection, phase: str) -> None:
    _set_cloud_state(conn, "auto_sync_last_success_at", _auto_now().isoformat())
    _set_cloud_state(conn, f"auto_sync_{phase}_retry_count", "0")
    _set_cloud_state(conn, f"auto_sync_{phase}_next_retry_at", "")
    if _get_cloud_state(conn, "auto_sync_last_failure_phase") == phase:
        _set_cloud_state(conn, "auto_sync_last_error", "")
        _set_cloud_state(conn, "auto_sync_last_failure_phase", "")


def _record_id_collision(
    conn: sqlite3.Connection, task_dict: dict, incoming_uuid: str, original_id: str | None = None
) -> None:
    """Durably note a display-id collision skipped during pull.

    A refused row (its friendly id already names a different task here) is never
    inserted, so its payload would be lost once the cursor advances past it.
    Record enough for `bloon cloud status` and `bloon cloud reconcile` to
    surface it: the contested id, both uuids, and the incoming title. The list
    is de-duplicated by (id, incoming_uuid) so repeated pulls do not add duplicates.
    """
    incoming_id = task_dict.get("id")
    local = conn.execute("SELECT uuid FROM tasks WHERE id = ?", (incoming_id,)).fetchone()
    local_uuid = local["uuid"] if local else None

    items = _load_id_collision_records(conn)
    key = (incoming_id, incoming_uuid)
    if not original_id or original_id == incoming_id:
        # A newer remote snapshot at the normalized id can supersede the
        # payload while the older id still needs a redirect after recovery.
        original_id = next(
            (
                it.get("original_id")
                for it in items
                if (it.get("id"), it.get("incoming_uuid")) == key
            ),
            None,
        )
    items = [it for it in items if (it.get("id"), it.get("incoming_uuid")) != key]
    items.append(
        {
            "id": incoming_id,
            "incoming_uuid": incoming_uuid,
            "local_uuid": local_uuid,
            "incoming_title": task_dict.get("title"),
            # Persist the full payload: once the pull cursor advances past a
            # skipped row, this record is the ONLY durable copy of it. Without
            # it the incoming task cannot be re-inserted after reconcile frees
            # the id, and the fleet never converges (an ordinary pull starts
            # after the skipped change and cannot replay it).
            "incoming_task": task_dict,
            **({"original_id": original_id} if original_id else {}),
            "seen_at": _auto_now().isoformat(),
        }
    )
    # No eviction cap: these records are recovery state for rows already skipped
    # behind the cursor. Dropping the oldest to bound the list would permanently
    # lose the ability to converge that task. Records are removed only once
    # resolved (see _replay_resolved_id_collisions / reconcile).
    _set_cloud_state(conn, "id_collisions", json.dumps(items))


def _replay_rename_registrations(
    conn: sqlite3.Connection, records: list[dict], routes: ProjectRenameRoutes
) -> set[tuple[str, str]]:
    """Advance local registrations, preserving their checkout metadata."""
    sources: dict[tuple[str, str], set[tuple[str, str]]] = {}
    for record in records:
        source = record["old_name"], record["old_prefix"]
        if routes[source] != source:
            sources.setdefault(routes[source], set()).add(source)

    blocked = set()
    for (name, prefix), history in sources.items():
        rows = conn.execute("SELECT * FROM projects WHERE name = ? OR prefix = ?", (name, prefix))
        conflict = next(
            (row for row in rows if (row["name"], row["prefix"]) not in history | {(name, prefix)}),
            None,
        )
        if conflict:
            local = json.dumps(dict(conflict))
            remote = json.dumps({"name": name, "prefix": prefix})
            conn.execute(
                """INSERT INTO cloud_conflicts
                       (task_id, local_snapshot, remote_snapshot, resolution)
                   SELECT ?, ?, ?, 'project_rename_registration_conflict'
                   WHERE NOT EXISTS (
                       SELECT 1 FROM cloud_conflicts
                       WHERE local_snapshot = ? AND remote_snapshot = ?
                         AND resolution = 'project_rename_registration_conflict')""",
                (name, local, remote, local, remote),
            )
            blocked.add((name, prefix))
            continue

        target = conn.execute(
            "SELECT * FROM projects WHERE name = ? AND prefix = ?", (name, prefix)
        ).fetchone()
        # A newer record can arrive first and register the destination before
        # this machine learns how its original registration connects to it.
        previous = [
            row
            for old_name, old_prefix in sorted(history - {(name, prefix)})
            if (
                row := conn.execute(
                    "SELECT * FROM projects WHERE name = ? AND prefix = ?", (old_name, old_prefix)
                ).fetchone()
            )
        ]
        floor = (
            max(
                record["max_seq"]
                for record in records
                if (record["old_name"], record["old_prefix"]) in history
            )
            + 1
        )
        if not target and not previous:
            conn.execute(
                "INSERT INTO projects (name, prefix, next_seq) VALUES (?, ?, ?)",
                (name, prefix, floor),
            )
        elif previous:
            keeper = target or previous.pop(0)
            metadata = next((row for row in [keeper, *previous] if row["path"]), keeper)
            next_seq = max(floor, *(row["next_seq"] or 1 for row in [keeper, *previous]))
            conn.executemany(
                "DELETE FROM projects WHERE name = ?", [(row["name"],) for row in previous]
            )
            conn.execute(
                """UPDATE projects SET name = ?, prefix = ?, next_seq = ?,
                       path = ?, has_project_config = ? WHERE name = ?""",
                (
                    name,
                    prefix,
                    next_seq,
                    metadata["path"],
                    metadata["has_project_config"],
                    keeper["name"],
                ),
            )
        elif (target["next_seq"] or 1) < floor:
            conn.execute("UPDATE projects SET next_seq = ? WHERE name = ?", (floor, name))
    return blocked


def _active_project_rename_routes(
    conn: sqlite3.Connection, records: list[dict]
) -> ProjectRenameRoutes:
    routes = project_rename_routes(records)
    if not routes:
        return routes
    registrations = {
        (row["name"], row["prefix"]): row["created_at"]
        for row in conn.execute("SELECT name, prefix, created_at FROM projects")
    }
    exact_sources = {(record["old_name"], record["old_prefix"]) for record in records}
    for registered in registrations.keys() - exact_sources:
        # A mixed pair is only a heuristic for a partially applied rename.
        # An exact registration can legitimately own tasks under that pair.
        routes.pop(registered, None)
    for record in records:
        source = record["old_name"], record["old_prefix"]
        created = registrations.get(source)
        if (
            not record["reserved"]
            and record["old_prefix"] != record["new_prefix"]
            and created
            and created.replace(" ", "T", 1) > record["renamed_at"].replace(" ", "T", 1)
            and routes[source] in registrations
            and routes[source] != source
        ):
            # The released name/prefix pair has been registered again, after
            # the rename, alongside the destination. Its tasks are independent.
            routes[source] = source
    return routes


def _replay_project_renames(conn: sqlite3.Connection) -> set[str]:
    """Replay rename history inside the echo-suppressed content transaction."""
    records = get_project_renames(conn)
    if not records:
        return set()
    routes = _active_project_rename_routes(conn, records)
    blocked = _replay_rename_registrations(conn, records, routes)
    moves: list[tuple[str, str]] = []
    project_updates = []
    aliases: set[tuple[str, str]] = set()
    collisions = _load_id_collision_records(conn)
    previous_collisions = {
        (item["id"], item["incoming_uuid"]): item
        for item in collisions
        if item.get("rename_source_id")
    }
    current_collisions = [item for item in collisions if not item.get("rename_source_id")]
    reserved: set[tuple[tuple[str, str], str]] = set()
    for record in records:
        source = record["old_name"], record["old_prefix"]
        final = routes[source]
        if record["reserved"] and source[1] != final[1]:
            reserved.add((final, source[1]))

    claimed: dict[str, str] = {}
    rows = conn.execute("SELECT id, uuid, title, project FROM tasks ORDER BY id").fetchall()
    taken = {row["id"]: row["uuid"] for row in rows}
    for row in rows:
        task_id = row["id"]
        parsed = parse_friendly_id(task_id)
        if not parsed:
            continue
        prefix, seq = parsed
        project = row["project"]
        final = routes.get((project, prefix), (project, prefix))
        name, new_prefix = final
        new_id = task_id if prefix == new_prefix else f"{new_prefix}-{seq}"
        if new_id != task_id and (new_id in taken or new_id in claimed):
            previous = previous_collisions.get((new_id, row["uuid"]), {})
            current_collisions.append(
                {
                    "id": new_id,
                    "local_uuid": taken.get(new_id) or claimed.get(new_id),
                    "incoming_uuid": row["uuid"],
                    "incoming_title": row["title"],
                    "rename_source_id": task_id,
                    "rename_project": name,
                    "seen_at": previous.get("seen_at") or _auto_now().isoformat(),
                }
            )
            continue
        if final in blocked:
            continue
        if task_id != new_id:
            moves.append((task_id, new_id))
            claimed[new_id] = row["uuid"]
            if (final, prefix) in reserved:
                aliases.add((task_id, new_id))
        if name != project:
            project_updates.append((name, row["uuid"]))

    moved_ids = {old for old, _ in moves}
    roots = (
        {row["worktree_root"] for row in list_focus(conn) if row["task_id"] in moved_ids}
        if moves
        else set()
    )
    # An identity rewrite keeps every task's original push eligibility,
    # including tasks in other projects whose references are rewritten.
    if moves or project_updates:
        with preserve_task_updated_at(conn):
            if moves:
                conn.execute("PRAGMA defer_foreign_keys = ON")
                rekey_task_ids(conn, moves)
                # The rest of the pull shares this transaction.
                conn.execute("PRAGMA defer_foreign_keys = OFF")
                conn.executemany(
                    """UPDATE cloud_pending_parents SET parent_id = ?
                         WHERE parent_id = ? AND (parent_uuid IS NULL OR parent_uuid = ?)""",
                    [(new, old, taken[old]) for old, new in moves],
                )
            conn.executemany("UPDATE tasks SET project = ? WHERE uuid = ?", project_updates)
    conn.executemany(
        """INSERT OR IGNORE INTO task_aliases (old_id, new_id)
           SELECT ?, ? WHERE NOT EXISTS (SELECT 1 FROM tasks WHERE id = ?)
                         AND NOT EXISTS (
                           SELECT 1 FROM cloud_pending_content WHERE source_id = ?)""",
        [(old, new, old, f"alias:{old}") for old, new in sorted(aliases)],
    )
    conn.execute("DELETE FROM task_aliases WHERE old_id = new_id")
    if current_collisions != collisions:
        conn.execute(
            "INSERT OR REPLACE INTO cloud_state (key, value) VALUES ('id_collisions', ?)",
            (json.dumps(current_collisions),),
        )
    _resolve_pending_parent_links(conn, commit=False)
    return roots


def _replay_stored_project_renames(conn: sqlite3.Connection) -> set[str]:
    """Heal records stored by an older version, and retry any refused task IDs.

    Returns the worktree roots whose focus cache to refresh after commit.
    """
    if not conn.execute("SELECT 1 FROM project_renames LIMIT 1").fetchone():
        return set()
    with _remote_write(conn):
        return _replay_project_renames(conn)


def _replay_resolved_id_collisions(conn: sqlite3.Connection) -> int:
    """Re-insert skipped collision rows whose contested id has become free.

    A row skipped during a pull sits behind the advanced cursor, so an ordinary
    pull cannot bring it back. Once the collision is resolved (this machine's
    task moved off the id, e.g. by reconcile on another machine, so the id is
    now free or already holds the incoming uuid), replay the persisted payload
    so the fleet converges. Returns the number of rows re-inserted. Runs before
    each pull; a no-op when nothing is replayable.
    """
    replayed = 0
    for rec in list(_load_id_collision_records(conn)):
        if rec.get("rename_source_id"):
            continue  # the rename replays the live task, including local edits
        incoming_id = rec.get("id")
        incoming_uuid = rec.get("incoming_uuid")
        if not incoming_id or not incoming_uuid:
            continue
        # Already converged: the incoming task exists locally under its uuid.
        if conn.execute("SELECT 1 FROM tasks WHERE uuid = ?", (incoming_uuid,)).fetchone():
            _remove_id_collision_record(conn, incoming_id, incoming_uuid)
            continue
        task_dict = rec.get("incoming_task")
        if not isinstance(task_dict, dict):
            continue  # legacy metadata-only record: needs --rescan to recover
        taken = conn.execute("SELECT uuid FROM tasks WHERE id = ?", (incoming_id,)).fetchone()
        if taken is not None and taken["uuid"] != incoming_uuid:
            continue  # id still held by a different local task; not yet resolved
        # A malformed stored payload must NOT wedge pull (replay runs at the
        # start of every automatic pull). Skip it on a payload/validation error
        # and leave it for manual reconcile. Operational errors (SQLite, disk)
        # are NOT swallowed: they are genuine failures that should surface and
        # retry, not be hidden.
        try:
            _validate_remote_task_payload(task_dict)
        except ValueError:
            continue
        if _insert_collision_task(conn, rec):
            _remove_id_collision_record(conn, incoming_id, incoming_uuid)
            replayed += 1
    return replayed


def _automatic_pull_once(conn: sqlite3.Connection) -> tuple[int, bool]:
    """Pull one page; return (applied rows, reconciliation complete)."""
    cursor = int(_get_cloud_state(conn, "sync_cursor") or "0")
    client = _get_automatic_valt_client()
    with client:
        page = client.sync.pull(
            cursor=cursor,
            limit=100,
            producers=[PRODUCER],
            kinds=[KIND],
        )
    entries = page.entries
    final_cursor = page.next_cursor

    decoded = _decode_remote_batch(conn, entries)
    conn.execute("PRAGMA foreign_keys = ON")
    tombstoned = {entry.source_id for entry in entries if entry.is_deleted}
    applied = 0
    complete = not page.has_more
    with _pull_batch(conn):
        _replay_resolved_id_collisions(conn)
        roots = list(_replay_stored_project_renames(conn))
        routes = _active_project_rename_routes(conn, get_project_renames(conn))
        for entry, task_dict in zip(entries, decoded, strict=True):
            task_uuid = entry.source_id
            local = conn.execute("SELECT * FROM tasks WHERE uuid = ?", (task_uuid,)).fetchone()
            if entry.is_deleted:
                # A tombstone supersedes any stored collision snapshot for this uuid,
                # even when the task is absent locally, so a deleted task can never be
                # resurrected by a later replay/reconcile of a pre-deletion snapshot.
                _remove_id_collision_records_for_uuid(conn, task_uuid)
                cloud_content.record_task_tombstones(conn, [task_uuid])
                if local:
                    roots.extend(_apply_remote_tombstone(conn, local, tombstoned))
                    applied += 1
                continue
            assert task_dict is not None  # decoded above; only tombstones are None
            original_id = task_dict.get("id")
            task_dict = _normalize_renamed_task(conn, task_dict, routes)
            if local:
                task_id = local["id"]
                _remember_late_rename_alias(conn, original_id, task_dict, task_id)
                if not _remote_is_newer(local, task_dict):
                    continue
                if _has_local_changes(conn, task_id):
                    _log_conflict(conn, task_id, dict(local), task_dict)
                _apply_remote_task(conn, task_id, task_dict)
                applied += 1
            elif _insert_remote_task(conn, task_dict, task_uuid):
                _remember_late_rename_alias(conn, original_id, task_dict, task_dict["id"])
                applied += 1
            else:
                # Save the snapshot for reconciliation and let the pull finish.
                # A recoverable display-id collision should not hold up the cursor
                # or uploads of other tasks.
                _record_id_collision(conn, task_dict, task_uuid, original_id)

        _resolve_pending_parent_links(conn)

        now = _auto_now().isoformat()
        _set_cloud_state(conn, "sync_cursor", str(final_cursor))
        _set_cloud_state(conn, "last_pull_at", now)
        _set_cloud_state(conn, "bootstrapped", "true")
        if complete:
            _publish_detachments(conn)
            _set_cloud_state(conn, "auto_sync_last_pull_at", now)
            _set_cloud_state(conn, "auto_sync_push_blocked", "false")
            _set_cloud_state(conn, _PULL_REQUIRED, "false")
    _refresh_focus_caches(conn, roots)
    return applied, complete


def _automatic_push_once(conn: sqlite3.Connection) -> int:
    """Push all pending task rows/tombstones once, without sleeps or retries."""
    # Captured before selection: an edit landing between the query and this
    # stamp would otherwise sit below the new watermark without being sent.
    push_started_at = _push_watermark_boundary(_auto_now())
    watermark = _get_cloud_state(conn, "push_watermark")
    _ensure_remote_applied(conn)
    tasks = conn.execute(
        f"SELECT * FROM tasks WHERE {_LOCALLY_CHANGED} ORDER BY updated_at", (watermark,)
    ).fetchall()
    pending_deletes = _get_pending_deletes(conn)
    delete_set = set(pending_deletes)
    tasks = [task for task in tasks if task["uuid"] not in delete_set]
    if not tasks and not pending_deletes:
        return 0

    rows, stamped = _outgoing_rows(conn, tasks, push_started_at)
    entries = [_task_to_entry(row, conn) for row in rows]
    entries.extend(
        {
            "producer": PRODUCER,
            "kind": KIND,
            "source_id": task_uuid,
            "schema_version": SCHEMA_VERSION,
            "content": "{}",
            "metadata": None,
            "is_deleted": True,
        }
        for task_uuid in pending_deletes
    )

    if len(entries) > _AUTO_PUSH_MAX_ENTRIES:
        raise RuntimeError(
            f"automatic backlog is {len(entries)} entries; run "
            "'bloon cloud push' for paced recovery"
        )

    Entry = _require_valt("Entry")
    client = _get_automatic_valt_client()
    with client:
        for offset in range(0, len(entries), 100):
            client.sync.push(entries=[Entry(**e) for e in entries[offset : offset + 100]])

    _clear_deletes(conn, pending_deletes)
    _mark_pushed(conn, push_started_at)
    _settle_pushed_rows(conn, rows, stamped)
    _set_cloud_state(conn, "last_push_at", _auto_now().isoformat())
    return len(entries)


def _has_pending_auto_push(conn: sqlite3.Connection) -> bool:
    """Check pending work locally without creating a Valt client."""
    if _get_pending_deletes(conn):
        return True
    watermark = _get_cloud_state(conn, "push_watermark")
    _ensure_remote_applied(conn)
    row = conn.execute(f"SELECT 1 FROM tasks WHERE {_LOCALLY_CHANGED} LIMIT 1", (watermark,))
    return row.fetchone() is not None


def _run_automatic_sync(phase: str) -> None:
    """Run one fail-open automatic phase at an ordinary command boundary."""
    global _AUTO_SYNC_ACTIVE

    enabled, _ = automatic_sync_status()
    if not enabled or _AUTO_SYNC_ACTIVE:
        return
    _AUTO_SYNC_ACTIVE = True
    try:
        with _automatic_sync_lock() as acquired:
            if not acquired:
                return
            conn = get_db()
            _ensure_cloud_tables(conn)
            if _get_cloud_state(conn, "bootstrapped") != "true":
                return
            if _auto_backoff_active(conn, phase):
                return
            if phase == "pull":
                last_pull = _auto_state_time(conn, "auto_sync_last_pull_at")
                if (
                    last_pull is not None
                    and (_auto_now() - last_pull).total_seconds() < _AUTO_PULL_INTERVAL_SECONDS
                ):
                    # Task rows are fresh enough, but a content catch-up keeps
                    # going on every command so held-back pushes are released
                    # in a bounded number of commands, not one page a minute.
                    if cloud_content.catching_up(conn):
                        _automatic_content_phase(conn, "content_pull")
                    return
            else:
                # A malformed page leaves the push guard intact, but a pull awaiting
                # retry still takes precedence over an automatic push.
                if (
                    _get_cloud_state(conn, "auto_sync_push_blocked") == "true"
                    or _pull_required(conn)
                    or _get_cloud_state(conn, "auto_sync_pull_next_retry_at")
                ):
                    return
                if not _has_pending_auto_push(conn):
                    _automatic_content_phase(conn, "content_push")
                    return
            _set_cloud_state(conn, "auto_sync_last_attempt_at", _auto_now().isoformat())
            _set_cloud_state(
                conn,
                f"auto_sync_{phase}_last_attempt_at",
                _auto_now().isoformat(),
            )
            task_phase_ok = False
            try:
                if phase == "pull":
                    _automatic_pull_once(conn)
                    _record_auto_success(conn, phase)
                elif _automatic_push_once(conn):
                    _record_auto_success(conn, phase)
                task_phase_ok = True
            except (Exception, SystemExit) as exc:
                # Nothing of a failed phase may ride along with its failure metadata.
                if conn.in_transaction:
                    conn.rollback()
                if phase == "pull" and not isinstance(exc, InvalidRemoteTaskError):
                    _set_cloud_state(conn, "auto_sync_push_blocked", "true")
                _record_auto_failure(conn, phase, exc)
                _warn_auto_failure(exc)
            if phase == "push" or task_phase_ok:
                _automatic_content_phase(conn, f"content_{phase}")
    finally:
        _AUTO_SYNC_ACTIVE = False


def _sync_json_output() -> bool:
    ctx = click.get_current_context(silent=True)
    return bool(ctx and ctx.meta.get("bloon.json_output"))


def _warn_auto_failure(exc: BaseException) -> None:
    if _sync_json_output():
        return  # Recovery details are recorded in cloud status.
    click.secho(
        "Warning: automatic Valt sync failed; local Bloon work "
        f"was preserved ({' '.join(str(exc).split())[:160]}). "
        "Use 'bloon cloud status' for recovery details.",
        fg="yellow",
        err=True,
    )


def _automatic_content_phase(conn: sqlite3.Connection, phase: str) -> None:
    """Pull or push content kinds after the task phase.

    Separate backoff keys: a content backlog that needs the paced manual push
    must not delay task-row sync. Inactive until content sync is bootstrapped
    by an explicit 'bloon cloud pull'.
    """
    from bloon.config import get_db_path

    if not cloud_content.is_bootstrapped(conn) or _auto_backoff_active(conn, phase):
        return
    if phase == "content_push" and not cloud_content.has_pending_auto_push(conn):
        return
    try:
        if phase == "content_pull":
            cloud_content.automatic_pull(conn, _get_automatic_valt_client, get_db_path())
        else:
            cloud_content.push_outbox(
                conn,
                _get_automatic_valt_client,
                _require_valt("Entry"),
                get_db_path(),
                auto=True,
            )
        _record_auto_success(conn, phase)
    except (Exception, SystemExit) as exc:
        _record_auto_failure(conn, phase, exc)
        _warn_auto_failure(exc)


def auto_sync_before(command: str) -> None:
    """Best-effort pre-command pull for an eligible ordinary command."""
    _run_automatic_sync("pull")


def auto_sync_after(command: str) -> None:
    """Best-effort post-success push for an eligible ordinary command."""
    _run_automatic_sync("push")


# ---------------------------------------------------------------------------
# Command group
# ---------------------------------------------------------------------------


@main.group()
def cloud():
    """Cloud sync via Valt."""
    pass


# ---------------------------------------------------------------------------
# bloon cloud setup
# ---------------------------------------------------------------------------


def _is_plaintext_remote(server_url: str) -> bool:
    """True when the URL is plain http to a host other than this machine."""
    parts = urlsplit(server_url)
    if parts.scheme.lower() != "http":
        return False
    host = (parts.hostname or "").lower()
    if host in {"localhost", "localhost.localdomain"}:
        return False
    try:
        return not ipaddress.ip_address(host).is_loopback
    except ValueError:
        return True


@cloud.command()
@click.option("--server-url", prompt="Valt server URL", help="Valt server URL")
@click.option("--api-key", prompt="API key", hide_input=True, help="Valt API key")
def setup(server_url: str, api_key: str) -> None:
    """Configure cloud sync (server URL + API key)."""
    server_url = server_url.rstrip("/")
    if _is_plaintext_remote(server_url):
        error_console.print(
            "[yellow]Warning: this server URL uses plain http, so the API key and task "
            "data travel unencrypted. Use https for any server not on this machine.[/yellow]"
        )

    Valt = _require_valt("Valt")
    ValtError = _require_valt("ValtError")

    try:
        with Valt(api_key=api_key, base_url=server_url) as client:
            # Validate with an authenticated endpoint, not just health
            status = client.sync.status()
            ver = client.health().version
            console.print(
                f"[green]Connected to Valt {ver} ({status.total_entries} entries)[/green]"
            )
    except ValtError as e:
        error_console.print(f"[red]Connection failed: {e}[/red]")
        raise SystemExit(1)

    _save_cloud_config({"server_url": server_url, "api_key": api_key})
    console.print(f"[green]Cloud config saved to {CLOUD_CONFIG_PATH}[/green]")


# ---------------------------------------------------------------------------
# bloon cloud push
# ---------------------------------------------------------------------------


@cloud.command()
@click.option("-p", "--project", default=None, help="Filter by project")
@click.option("--all", "push_all", is_flag=True, help="Push all tasks including done")
@click.option("--dry-run", is_flag=True, help="Show what would be pushed without pushing")
def push(project: str | None, push_all: bool, dry_run: bool):
    """Push local tasks to Valt."""
    _push(get_db(), project=project, push_all=push_all, dry_run=dry_run)


@contextmanager
def project_rename_pull_guard(conn: sqlite3.Connection, *, json_output: bool) -> Iterator[None]:
    """Keep sync serialized from reconciliation through the rename commit."""
    if not automatic_sync_status()[0]:
        yield
        return
    with _automatic_sync_lock() as acquired:
        if not acquired:
            raise click.ClickException("Cloud sync is in progress. Retry the rename shortly.")
        try:
            _pull(conn, full=False)
        except click.ClickException:
            raise
        except Exception as e:
            fail(f"Cloud reconciliation failed: {e}", json_output=json_output)
        yield


def push_after_project_rename(conn: sqlite3.Connection, *, json_output: bool) -> None:
    """Drain a committed rename with the same paced push as the cloud command."""
    if not automatic_sync_status()[0]:
        return
    reason = None
    needs_pull = False
    try:
        with _automatic_sync_lock() as acquired:
            if acquired:
                with redirect_stdout(sys.stderr) if json_output else nullcontext():
                    _ensure_cloud_tables(conn)
                    needs_pull = (
                        _get_cloud_state(conn, "auto_sync_push_blocked") == "true"
                        or _pull_required(conn)
                        or not cloud_content.is_bootstrapped(conn)
                        or bool(cloud_content.waiting_for_pull(conn))
                    )
                    _push(conn)
                if cloud_content.outbox_count(conn):
                    reason = "some content is still pending"
                    needs_pull = not cloud_content.is_bootstrapped(conn) or bool(
                        cloud_content.waiting_for_pull(conn)
                    )
            else:
                reason = "another sync is in progress"
    except KeyboardInterrupt:
        reason = "interrupted"
        raise
    except (Exception, SystemExit) as exc:
        reason = str(exc) if not isinstance(exc, SystemExit) or isinstance(exc.code, str) else ""
    finally:
        if reason is not None:
            detail = f" ({reason})" if reason else ""
            recovery = "'bloon cloud pull', then " if needs_pull else ""
            click.secho(
                f"Warning: project rename saved locally. Cloud push did not finish{detail}. "
                f"Run {recovery}'bloon cloud push' to retry.",
                fg="yellow",
                err=True,
            )


def _push(
    conn: sqlite3.Connection,
    *,
    project: str | None = None,
    push_all: bool = False,
    dry_run: bool = False,
) -> None:
    _ensure_cloud_tables(conn)

    # Enforce the push block for the MANUAL path too, not just automatic sync.
    # reconcile inserts recorded snapshots and blocks push so a newer remote
    # version is pulled first; if manual push ignored the block it could send a
    # stale snapshot over the newer remote row (both keyed by the same uuid).
    # A successful pull clears the block. Checked before any network work.
    if not dry_run and _get_cloud_state(conn, "auto_sync_push_blocked") == "true":
        error_console.print(
            "[yellow]Push is blocked until a successful 'bloon cloud pull' "
            "completes (e.g. after 'bloon cloud reconcile'). Pull first, then "
            "push.[/yellow]"
        )
        raise SystemExit(1)
    # A rejected pull left newer remote versions unread. Pushing now, even
    # with --all, could overwrite them with stale local rows of the same uuid.
    if not dry_run and _pull_required(conn):
        error_console.print(
            "[yellow]Push is blocked: the last pull rejected remote task content. "
            "Run 'bloon cloud pull' until it succeeds, then push.[/yellow]"
        )
        raise SystemExit(1)

    # Recorded before selection so a concurrent edit cannot slip between the
    # query and the completion stamp. See where it is committed below.
    push_started_at = _push_watermark_boundary(datetime.now())

    has_bootstrapped = _get_cloud_state(conn, "bootstrapped") == "true"

    if not has_bootstrapped:
        # Safe bootstrap: probe with pull(limit=1) to detect ANY remote
        # bloon data including tombstones (status() only counts live entries)
        try:
            client = _get_valt_client()
            with client:
                probe = client.sync.pull(
                    cursor=0,
                    limit=1,
                    producers=[PRODUCER],
                    kinds=[KIND],
                )
            if probe.entries:
                error_console.print(
                    "[yellow]Remote already has bloon data. Run "
                    "'bloon cloud pull' first so this machine adopts it "
                    "before pushing.[/yellow]"
                )
                raise SystemExit(1)
        except SystemExit:
            raise
        except Exception as e:
            error_console.print(f"[red]Cannot verify remote state: {e}[/red]")
            raise SystemExit(1)

        # Initial sync: push ALL tasks (including done/archived)
        tasks = list_tasks(conn, project=project, include_done=True, include_archived=True)
        if tasks:
            console.print(f"[dim]Initial sync: pushing all {len(tasks)} tasks[/dim]")
    elif push_all:
        tasks = list_tasks(conn, project=project, include_done=True, include_archived=True)
    else:
        # Everything touched since the last successful push, whatever its
        # status. Selecting only open tasks (the old behaviour) meant closing
        # a task never reached Valt, because a done task drops out of
        # list_tasks() and the dirty set that was supposed to carry it was
        # never populated.
        watermark = _get_cloud_state(conn, "push_watermark")
        rows = conn.execute(
            f"SELECT * FROM tasks WHERE {_LOCALLY_CHANGED} ORDER BY updated_at", (watermark,)
        ).fetchall()
        tasks = [r for r in rows if not project or r["project"] == project]

    # Tombstones are independent work. A delete-only database still needs a
    # push even when there are no updated task rows.
    pending_deletes = _get_pending_deletes(conn)
    if not tasks and not pending_deletes:
        console.print("[dim]No tasks to push.[/dim]")
        _manual_content_push(conn, dry_run)
        return

    # Collect pending delete tombstones first to enforce exclusivity:
    # a task must not appear as both a regular entry and a tombstone
    delete_set = set(pending_deletes)

    # Exclude deleted tasks from regular entries
    tasks = [t for t in tasks if t["uuid"] not in delete_set]
    outgoing, stamped = _outgoing_rows(conn, tasks, push_started_at)
    entries = [_task_to_entry(row, conn) for row in outgoing]
    delete_entries = [
        {
            "producer": PRODUCER,
            "kind": KIND,
            "source_id": tid,
            "schema_version": SCHEMA_VERSION,
            "content": "{}",
            "metadata": None,
            "is_deleted": True,
        }
        for tid in pending_deletes
    ]

    if dry_run:
        total = len(entries) + len(delete_entries)
        console.print(f"[dim]Would push {total} entries[/dim]")
        for e in entries[:10]:
            console.print(f"  {e['source_id']}: {json.loads(e['content']).get('title', '?')}")
        for de in delete_entries[:5]:
            console.print(f"  [DELETE] {de['source_id']}")
        remaining = total - min(len(entries), 10) - min(len(delete_entries), 5)
        if remaining > 0:
            console.print(f"  ... and {remaining} more")
        _manual_content_push(conn, dry_run)
        return

    client = _get_valt_client()

    total_created = 0
    total_updated = 0
    total_skipped = 0
    total_deleted = 0
    batch_size = 100

    try:
        Entry = _require_valt("Entry")
        all_entries = entries + delete_entries
        batches = [all_entries[i : i + batch_size] for i in range(0, len(all_entries), batch_size)]
        with client:
            for n, batch in enumerate(batches):
                # The server allows a burst of 60 push requests and then refills
                # one per second. A full push is far more batches than that, so
                # firing them back to back trips the limiter partway through.
                # Worse, the server raises its 429 inside a TaskGroup, so it
                # escapes as a 500 and the push looks like an unexplained server
                # fault rather than throttling. Pace to the refill rate after the
                # burst, and back off rather than hammering.
                if n >= _PUSH_BURST:
                    time.sleep(_PUSH_INTERVAL)
                entry_objects = [Entry(**e) for e in batch]
                for attempt in range(_PUSH_MAX_RETRIES):
                    try:
                        result = client.sync.push(entries=entry_objects)
                        break
                    except Exception as exc:
                        throttled = "429" in str(exc) or "500" in str(exc)
                        if not throttled or attempt == _PUSH_MAX_RETRIES - 1:
                            raise
                        backoff = _PUSH_INTERVAL * (2 ** (attempt + 1))
                        console.print(
                            f"[dim]batch {n + 1}/{len(batches)} throttled; "
                            f"retrying in {backoff:.0f}s[/dim]"
                        )
                        time.sleep(backoff)
                total_created += result.created
                total_updated += result.updated
                total_skipped += result.skipped
                total_deleted += result.deleted

        _clear_deletes(conn, pending_deletes)
        # Two separate facts, deliberately not one key: last_push_at is when a
        # push last ran (for humans), push_watermark is what the next push
        # selects against. The watermark is the time recorded BEFORE selection,
        # never wall-clock-now on completion: a large push is many round trips,
        # and anything edited while it ran would otherwise land before the
        # completion stamp and never be selected again. A project-scoped push
        # did not send every pending row, so it records only what it sent.
        if project:
            _mark_rows_pushed(conn, outgoing)
        else:
            _mark_pushed(conn, push_started_at)
        _settle_pushed_rows(conn, outgoing, stamped)
        _set_cloud_state(conn, "last_push_at", datetime.now().isoformat())
        # The paced manual push is the documented recovery for a backlog the
        # automatic path refused, so it also clears that path's error and backoff.
        _record_auto_success(conn, "push")
        if not has_bootstrapped:
            _set_cloud_state(conn, "bootstrapped", "true")

        parts = [f"{total_created} created", f"{total_updated} updated"]
        parts.append(f"{total_skipped} unchanged")
        if total_deleted:
            parts.append(f"{total_deleted} deleted")
        console.print(f"[green]Pushed {len(all_entries)} entries: {', '.join(parts)}[/green]")
    except Exception as e:
        error_console.print(f"[red]Push failed: {e}[/red]")
        raise SystemExit(1)
    _manual_content_push(conn, dry_run)


def _manual_content_push(conn: sqlite3.Connection, dry_run: bool) -> None:
    """Drain the content outbox with paced batches."""
    from bloon.config import get_db_path

    pending = cloud_content.outbox_count(conn)
    if not cloud_content.is_bootstrapped(conn):
        if pending:
            console.print(
                f"[dim]{pending} content change(s) wait for content sync; run "
                "'bloon cloud pull' to enable it.[/dim]"
            )
        return
    if not pending:
        return
    if dry_run:
        console.print(f"[dim]Would push {pending} content change(s)[/dim]")
        return
    if not cloud_content.has_pending_auto_push(conn):
        # Everything queued belongs to a stream still catching up (or waits
        # on a deferred remote version); pushing it could erase newer remote
        # versions that have not been read yet.
        error_console.print(
            f"[yellow]{pending} content change(s) wait until 'bloon cloud pull' completes.[/yellow]"
        )
        raise SystemExit(1)
    try:
        stats = cloud_content.push_outbox(
            conn,
            _get_valt_client,
            _require_valt("Entry"),
            get_db_path(),
            auto=False,
            progress=lambda msg: console.print(f"[dim]{msg}[/dim]"),
        )
    except SystemExit:
        raise
    except Exception as e:
        error_console.print(f"[red]Content push failed: {e}[/red]")
        raise SystemExit(1)
    _set_cloud_state(conn, "content_last_push_at", datetime.now().isoformat())
    console.print(
        f"[green]Pushed {stats['entries']} content entries: {stats['created']} created, "
        f"{stats['updated']} updated, {stats['skipped']} unchanged, "
        f"{stats['deleted']} deleted[/green]"
    )
    if stats["unpushable"]:
        console.print(
            f"[yellow]{stats['unpushable']} content row(s) could not be pushed from this "
            "machine (for example an external attachment file is missing).[/yellow]"
        )
    if stats["waiting_for_pull"]:
        console.print(
            f"[yellow]{stats['waiting_for_pull']} content change(s) wait until "
            "'bloon cloud pull' completes.[/yellow]"
        )


# ---------------------------------------------------------------------------
# bloon cloud pull
# ---------------------------------------------------------------------------


@cloud.command()
@click.option(
    "--full",
    is_flag=True,
    help="Full resync from cursor=0 (rebuilds local from remote)",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Show what would be pulled without applying",
)
def pull(full: bool, dry_run: bool):
    """Pull remote changes from Valt.

    --full rebuilds local state: pulls everything from cursor=0 and removes
    local tasks that are absent from the remote.
    """
    if full and os.environ.get("BLOON_ALLOW_FULL_PULL") != "1":
        error_console.print(
            "[red]'pull --full' deletes every local task absent from the "
            "remote. Its guard for locally-changed tasks was inert until "
            "schema v20, so this has been unsafe. Take a backup, then set "
            "BLOON_ALLOW_FULL_PULL=1 to proceed.[/red]"
        )
        raise SystemExit(1)

    if dry_run:
        _preview_pull(full=full)
    else:
        _pull(get_db(), full=full)


def _preview_pull(*, full: bool) -> None:
    from bloon.config import get_db_path
    from bloon.view.payload import readonly_snapshot

    path = get_db_path(create_parent=False)
    cursor = 0
    if not full and path.exists():
        with readonly_snapshot(path) as conn:
            if conn.execute("SELECT 1 FROM sqlite_schema WHERE name = 'cloud_state'").fetchone():
                state = conn.execute(
                    "SELECT value FROM cloud_state WHERE key = 'sync_cursor'"
                ).fetchone()
                if state:
                    cursor = int(state["value"])

    entries, _ = _fetch_remote_tasks(cursor)
    if not entries:
        console.print("[dim]No new task changes.[/dim]")
        return
    console.print(f"[dim]Would apply {len(entries)} entries[/dim]")
    for entry in entries[:10]:
        action = "DELETE" if entry.is_deleted else "UPSERT"
        task = _entry_to_task_dict(entry)
        title = task.get("title", "?") if isinstance(task, dict) else "?"
        console.print(f"  [{action}] {entry.source_id}: {title}")
    if len(entries) > 10:
        console.print(f"  ... and {len(entries) - 10} more")


def _fetch_remote_tasks(cursor: int) -> tuple[list, int]:
    client = _get_valt_client()

    try:
        with client:
            return client.sync.pull_all(
                cursor=cursor,
                producers=[PRODUCER],
                kinds=[KIND],
            )
    except Exception as e:
        try:
            stale_cursor = isinstance(e, _require_valt("ValtStaleCursorError"))
        except SystemExit:
            stale_cursor = False
        if stale_cursor:
            raise click.ClickException(
                "Cursor is stale. Re-sync with 'bloon cloud pull --full' "
                "(destructive; see its warning)."
            ) from e
        raise click.ClickException(f"Pull failed: {e}") from e


def _pull(conn: sqlite3.Connection, *, full: bool) -> None:
    try:
        _pull_tasks_and_content(conn, full=full)
    except InvalidRemoteTaskError as e:
        raise click.ClickException(
            f"Pull stopped: {e}. No task rows were applied. "
            "Pull again once the remote entry is corrected."
        ) from e


def _pull_tasks_and_content(conn: sqlite3.Connection, *, full: bool) -> None:
    _ensure_cloud_tables(conn)
    quiet = _sync_json_output()
    # Python's sqlite3 leaves foreign keys OFF, so the ON DELETE CASCADE on
    # child rows does not fire unless it is turned on for this connection.
    conn.execute("PRAGMA foreign_keys = ON")

    # An empty new peer has no local task edits to upload. Establish its
    # boundary before network I/O so imported history is not all pending,
    # while edits made during the pull remain eligible. Keep this boundary
    # across network failures; leave state intact when a batch is invalid.
    watermark = None
    if (
        _get_cloud_state(conn, "push_watermark") is None
        and _get_cloud_state(conn, "sync_cursor") in (None, "0")
        and conn.execute("SELECT 1 FROM tasks LIMIT 1").fetchone() is None
        and not _get_pending_deletes(conn)
    ):
        watermark = _push_watermark_boundary(_auto_now())

    cursor = 0 if full else int(_get_cloud_state(conn, "sync_cursor") or "0")
    try:
        entries, final_cursor = _fetch_remote_tasks(cursor)
    except (Exception, SystemExit):
        if watermark is not None:
            _set_cloud_state(conn, "push_watermark", watermark)
        _set_cloud_state(conn, "auto_sync_push_blocked", "true")
        raise
    decoded = _decode_remote_batch(conn, entries)

    applied = 0
    deleted = 0
    skipped = 0
    conflicts = 0
    # Printed after commit: a refused batch must not claim it changed anything.
    warnings: list[str] = []
    removed = None
    remote_uuids: set[str] = set()
    tombstoned = {entry.source_id for entry in entries if entry.is_deleted}

    # One transaction from the first row to the advanced cursor: a failure
    # anywhere leaves none of this batch applied.
    with _pull_batch(conn):
        if watermark is not None:
            _set_cloud_state(conn, "push_watermark", watermark)
        _replay_resolved_id_collisions(conn)
        roots = list(_replay_stored_project_renames(conn))
        routes = _active_project_rename_routes(conn, get_project_renames(conn))
        for entry, task_dict in zip(entries, decoded, strict=True):
            # source_id is a UUID. Resolve identity by UUID only: the friendly id
            # carried in the payload belongs to the machine that wrote it and may
            # already name a different task here.
            task_uuid = entry.source_id
            remote_uuids.add(task_uuid)
            local = conn.execute("SELECT * FROM tasks WHERE uuid = ?", (task_uuid,)).fetchone()

            if entry.is_deleted:
                # A tombstone supersedes any stored collision snapshot for this uuid
                # (see _remove_id_collision_records_for_uuid) so a deleted task is
                # never resurrected by a later replay/reconcile.
                _remove_id_collision_records_for_uuid(conn, task_uuid)
                cloud_content.record_task_tombstones(conn, [task_uuid])
                if local:
                    roots.extend(_apply_remote_tombstone(conn, local, tombstoned))
                    deleted += 1
                continue

            assert task_dict is not None  # decoded above; only tombstones are None
            original_id = task_dict.get("id")
            task_dict = _normalize_renamed_task(conn, task_dict, routes)

            if local:
                task_id = local["id"]
                _remember_late_rename_alias(conn, original_id, task_dict, task_id)
                # A remote row older than ours is not an update. Applying it
                # anyway (the previous behaviour: remote always won, regardless of
                # age) also rewrote updated_at backwards, after which the row read
                # as unchanged and was never pushed again. That silently discarded
                # the newer local edit.
                if not _remote_is_newer(local, task_dict):
                    skipped += 1
                    continue
                if _has_local_changes(conn, task_id):
                    conflicts += 1
                    _log_conflict(conn, task_id, dict(local), task_dict)
                    if not quiet:
                        warnings.append(
                            f"[yellow]Conflict on {task_id}: "
                            f"server version wins (local saved to conflicts, "
                            f"see 'bloon cloud conflicts')[/yellow]"
                        )
                _apply_remote_task(conn, task_id, task_dict)
                applied += 1
            elif _insert_remote_task(conn, task_dict, task_uuid):
                _remember_late_rename_alias(conn, original_id, task_dict, task_dict["id"])
                applied += 1
            else:
                # Display-id collision (see _automatic_pull_once). Record it so
                # `bloon cloud reconcile` and status see collisions regardless of
                # which pull path encountered them, then skip and continue.
                _record_id_collision(conn, task_dict, task_uuid, original_id)
                skipped += 1

        _resolve_pending_parent_links(conn)
        _publish_detachments(conn)

        # Full rebuild: remove local tasks absent from remote. Locally-changed
        # orphans are preserved to the conflict log first. This guard was inert
        # under the old design because it keyed off a table nothing wrote to, so
        # --full would have deleted every local-only task without a trace.
        if full and remote_uuids:
            local_rows = conn.execute("SELECT * FROM tasks").fetchall()
            orphans = [r["id"] for r in local_rows if r["uuid"] not in remote_uuids]
            if orphans:
                boundary = _get_cloud_state(conn, "push_watermark")
                changed = {
                    row["id"]
                    for row in conn.execute(
                        f"SELECT id FROM tasks WHERE {_LOCALLY_CHANGED}", (boundary,)
                    )
                }
                changed_orphans = [oid for oid in orphans if oid in changed]
                for oid in changed_orphans:
                    task = get_task(conn, oid)
                    if task:
                        _log_conflict(
                            conn,
                            oid,
                            dict(task),
                            {"_reason": "local-only task removed by --full"},
                        )
                        warnings.append(
                            f"[yellow]Preserving locally-changed task {oid} "
                            "to conflict log[/yellow]"
                        )

                placeholders = ",".join("?" for _ in orphans)
                conn.execute(
                    f"DELETE FROM tasks WHERE id IN ({placeholders})",
                    list(orphans),
                )
                safe = len(orphans) - len(changed_orphans)
                msg_parts = []
                if safe:
                    msg_parts.append(f"{safe} unchanged")
                if changed_orphans:
                    msg_parts.append(f"{len(changed_orphans)} changed (saved to conflicts)")
                removed = (
                    f"[dim]Removed {len(orphans)} local-only tasks: {', '.join(msg_parts)}[/dim]"
                )

        _complete_manual_task_pull(conn, final_cursor)
    _refresh_focus_caches(conn, roots)
    for warning in warnings:
        error_console.print(warning)
    if removed:
        console.print(removed)
    if not entries:
        if not quiet:
            console.print("[dim]No new changes.[/dim]")
        _manual_content_pull(conn, full, cursor)
        return

    parts = [f"{applied} applied"]
    if deleted:
        parts.append(f"{deleted} deleted")
    if skipped:
        parts.append(f"{skipped} skipped")
    if conflicts:
        parts.append(f"{conflicts} conflicts (server wins)")

    if not quiet:
        console.print(f"[green]Pulled {len(entries)} entries: {', '.join(parts)}[/green]")
    _manual_content_pull(conn, full, cursor)


def _complete_manual_task_pull(conn: sqlite3.Connection, cursor: int) -> None:
    _set_cloud_state(conn, "sync_cursor", str(cursor))
    _set_cloud_state(conn, "last_pull_at", datetime.now().isoformat())
    _set_cloud_state(conn, "bootstrapped", "true")
    _set_cloud_state(conn, "auto_sync_push_blocked", "false")
    _set_cloud_state(conn, _PULL_REQUIRED, "false")
    if _get_cloud_state(conn, "auto_sync_pull_next_retry_at"):
        _record_auto_success(conn, "pull")


def _manual_content_pull(conn: sqlite3.Connection, full: bool, task_start_cursor: int) -> None:
    """Pull comments, refs, links, aliases and attachments to the end."""
    from bloon.config import get_db_path

    conn.execute("PRAGMA foreign_keys = ON")
    try:
        client = _get_valt_client()
        with client:
            stats = cloud_content.manual_pull(
                conn,
                client,
                get_db_path(),
                full=full,
                task_start_cursor=task_start_cursor,
            )
    except click.ClickException:
        raise
    except Exception as e:
        raise click.ClickException(f"Content pull failed: {e}") from e
    if _sync_json_output():
        return
    applied = stats.get(cloud_content.APPLIED, 0) + stats.get("pending_applied", 0)
    parts = [f"{applied} applied"]
    for label, key in (
        ("unchanged", cloud_content.SKIPPED),
        ("deferred", cloud_content.DEFERRED),
        ("dropped (task deleted)", cloud_content.DROPPED),
        ("invalid", cloud_content.INVALID),
    ):
        if stats.get(key):
            parts.append(f"{stats[key]} {label}")
    console.print(f"[green]Pulled content: {', '.join(parts)}[/green]")


def _normalize_renamed_task(
    conn: sqlite3.Connection, task: dict, routes: ProjectRenameRoutes
) -> dict:
    """Translate a stale sender's task and structural references on arrival."""
    if not routes or not all(isinstance(task.get(key), str) for key in ("id", "project")):
        return task
    project = task["project"]

    def destination(task_id: str) -> tuple[str, str]:
        parsed = parse_friendly_id(task_id)
        if not parsed:
            return project, task_id
        prefix, seq = parsed
        name, new_prefix = routes.get((project, prefix), (project, prefix))
        return name, task_id if prefix == new_prefix else f"{new_prefix}-{seq}"

    def reference(task_id: str) -> str:
        if conn.execute("SELECT 1 FROM tasks WHERE id = ?", (task_id,)).fetchone():
            return task_id
        return resolve_task_alias(conn, task_id) or destination(task_id)[1]

    name, task_id = destination(task["id"])
    if (name, task_id) != (project, task["id"]) and not conn.execute(
        "SELECT 1 FROM projects WHERE name = ? AND prefix = ?",
        (name, task_id.partition("-")[0]),
    ).fetchone():
        return task  # registration conflict: replay will retry after it is cleared
    normalized = {**task, "project": name, "id": task_id}
    if isinstance(task.get("parent_id"), str) and not task.get("parent_uuid"):
        normalized["parent_id"] = reference(task["parent_id"])
    blockers = task.get("blocked_by")
    if isinstance(blockers, list) and all(isinstance(blocker, str) for blocker in blockers):
        normalized["blocked_by"] = [reference(blocker) for blocker in blockers]
    return normalized


def _remember_late_rename_alias(
    conn: sqlite3.Connection,
    old_id: str | None,
    task: dict,
    local_id: str,
    *,
    applying_remote: bool = False,
) -> None:
    """Keep a reserved old id working even for a task created after the rename."""
    if not old_id or old_id == task["id"] or task["id"] != local_id:
        return
    prefix = old_id.partition("-")[0]
    reservation = get_prefix_reservation(conn, prefix)
    if reservation and reservation["project"] == task["project"]:
        with nullcontext() if applying_remote else _remote_write(conn):
            conn.execute(
                """INSERT OR IGNORE INTO task_aliases (old_id, new_id)
                   SELECT ?, ? WHERE NOT EXISTS (SELECT 1 FROM tasks WHERE id = ?)""",
                (old_id, local_id, old_id),
            )


def _insert_collision_task(conn: sqlite3.Connection, record: CollisionRecord) -> bool:
    """Recover a skipped payload and restore its reserved redirect on insertion."""
    task = record["incoming_task"]
    assert task is not None  # replay and reconcile validate the payload first
    with _remote_write(conn):
        if not _insert_remote_task(conn, task, record["incoming_uuid"], commit=False):
            return False
        _remember_late_rename_alias(
            conn, record.get("original_id"), task, task["id"], applying_remote=True
        )
        return True


def _apply_remote_task(conn: sqlite3.Connection, task_id: str, task_dict: dict) -> None:
    """Update a local task with remote data."""
    local = conn.execute("SELECT uuid FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if not local:
        raise RuntimeError(f"local task {task_id} disappeared during sync")
    task_uuid = local["uuid"]
    link = _parent_link_for_remote_task(conn, task_dict)
    fields = {
        "title": task_dict.get("title"),
        "project": task_dict.get("project"),
        "status": task_dict.get("status", "open"),
        "priority": task_dict.get("priority", 2),
        "due": task_dict.get("due"),
        "defer": task_dict.get("defer"),
        "owner": task_dict.get("owner"),
        "tags": (",".join(task_dict["tags"]) if task_dict.get("tags") else None),
        "blocked_by": (",".join(task_dict["blocked_by"]) if task_dict.get("blocked_by") else None),
        "parent_id": link["parent_id"],
        "description": task_dict.get("description"),
        "done_when": task_dict.get("done_when"),
        "updated_at": task_dict.get("updated_at", datetime.now().isoformat()),
        "completed_at": task_dict.get("completed_at"),
    }

    fields.update({key: task_dict.get(key) for key in CLAIM_FIELDS})
    # Only apply extras the payload carries: an entry pushed by an older client
    # omits them, and must not null out values this machine already holds.
    for key in _TASK_ROW_SYNC_EXTRAS:
        if key in task_dict:
            value = task_dict[key]
            if key == "expectations" and isinstance(value, dict):
                value = json.dumps(value)
            fields[key] = value
    set_clause = ", ".join(f"{k} = ?" for k in fields)
    values = list(fields.values()) + [task_id]
    conn.execute(f"UPDATE tasks SET {set_clause} WHERE id = ?", values)
    _set_pending_parent(conn, task_uuid, link["pending_id"], link["pending_uuid"])
    conn.execute("DELETE FROM cloud_detachments WHERE task_uuid = ?", (task_uuid,))
    _record_remote_applied(conn, task_uuid, task_dict.get("parent_uuid") or None)
    _commit(conn)


_REQUIRED_REMOTE_FIELDS = ("id", "title", "project")

_REMOTE_TEXT_FIELDS = (
    *_REQUIRED_REMOTE_FIELDS,
    "owner",
    "description",
    "done_when",
    "session_id",
    "session_source",
    "state_reason",
    "created_in_session",
    "claimed_machine",
    "claimed_session",
    "claimed_agent",
)
_REMOTE_TIMESTAMP_FIELDS = ("created_at", "updated_at", "completed_at", "started_at", "claimed_at")
_REMOTE_TASK_STATUSES = ("open", "in_progress", "done", "archived", "closed")


def _is_remote_text(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        value.encode()
    except UnicodeEncodeError:
        return False
    return True


def _is_remote_uuid(value: object) -> bool:
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def _stored_list_round_trip(items: list[str]) -> list[str]:
    """What a list field reads back as after local comma-joined storage."""
    stored = ",".join(items) if items else None
    return stored.split(",") if stored else []


def _validate_remote_task_payload(task_dict: object) -> None:
    """Validate the fields consumed by sync before inserting or updating rows."""
    if not isinstance(task_dict, dict):
        raise ValueError("remote task payload is not an object")
    for field in _REQUIRED_REMOTE_FIELDS:
        if not task_dict.get(field):
            raise ValueError(f"remote task payload missing required field {field!r}")
    for field in _REMOTE_TEXT_FIELDS:
        value = task_dict.get(field)
        if value is not None and not _is_remote_text(value):
            raise ValueError(f"field {field!r} must be a string")
    for field in ("id", "parent_id"):
        value = task_dict.get(field)
        if value is not None:
            if not isinstance(value, str) or value != value.strip() or not is_valid_id(value):
                raise ValueError(f"field {field!r} must be a Bloon task ID")
            # Reject sequences that cannot be parsed when applying a project rename.
            try:
                parsed = parse_friendly_id(value)
            except ValueError as e:
                raise ValueError(f"field {field!r} has an invalid task sequence") from e
            # The allocator shares this bound, so no peer can mint an id refused here.
            if parsed and parsed[1] > MAX_TASK_SEQUENCE:
                raise ValueError(
                    f"field {field!r} has a task sequence above the supported "
                    f"maximum {MAX_TASK_SEQUENCE}"
                )
    for field in ("uuid", "parent_uuid"):
        value = task_dict.get(field)
        if value is not None and not _is_remote_uuid(value):
            raise ValueError(f"field {field!r} must be a UUID")
    if (task_dict.get("parent_id") and task_dict.get("parent_id") == task_dict["id"]) or (
        task_dict.get("parent_uuid") and task_dict.get("parent_uuid") == task_dict.get("uuid")
    ):
        raise ValueError("field 'parent' names the task as its own parent")

    if task_dict.get("status", "open") not in _REMOTE_TASK_STATUSES:
        raise ValueError("field 'status' must be a valid task status")
    priority = task_dict.get("priority", 2)
    if type(priority) is not int or not 0 <= priority <= 3:
        raise ValueError("field 'priority' must be an integer from 0 to 3")

    for field in ("tags", "blocked_by"):
        value = task_dict.get(field)
        if value is not None and not (
            isinstance(value, list) and all(_is_remote_text(item) for item in value)
        ):
            raise ValueError(f"field {field!r} must be a list of strings")
        # Stored comma-joined; a value that would not read back identically
        # (an item containing a comma, or an empty item) is not this list.
        if value and _stored_list_round_trip(value) != value:
            raise ValueError(f"field {field!r} has items that cannot be stored as given")

    # Omission means "now"; an explicit null would reach a NOT NULL column.
    if "updated_at" in task_dict and task_dict["updated_at"] is None:
        raise ValueError("field 'updated_at' must be an ISO timestamp, not null")
    for field in ("due", "defer", *_REMOTE_TIMESTAMP_FIELDS):
        value = task_dict.get(field)
        if value is None:
            continue
        try:
            if not _is_remote_text(value):
                raise ValueError("expected a string")
            if field in ("due", "defer"):
                datetime.strptime(value, "%Y-%m-%d")
            else:
                datetime.fromisoformat(value)
                if _sync_instant(value) is None:
                    raise ValueError("outside the supported range")
        except (TypeError, ValueError) as e:
            kind = "date" if field in ("due", "defer") else "timestamp"
            raise ValueError(f"field {field!r} must be an ISO {kind}") from e

    expectations = task_dict.get("expectations")
    if isinstance(expectations, str):
        try:
            if not _is_remote_text(expectations):
                raise ValueError("expected valid UTF-8 text")
            expectations = json.loads(expectations)
        except (ValueError, RecursionError) as e:
            raise ValueError("field 'expectations' must contain a JSON object") from e
    if task_dict.get("expectations") is not None and not isinstance(expectations, dict):
        raise ValueError("field 'expectations' must contain a JSON object")


def _insert_remote_task(
    conn: sqlite3.Connection, task_dict: dict, task_uuid: str, *, commit: bool = True
) -> bool:
    """Insert a task arriving from a remote machine. Returns True if inserted.

    The incoming friendly id is kept as-is. It is tempting to remint it locally
    when it is already taken, but parent_id, blocked_by and free-text bodies all
    reference friendly ids: renaming the task here would leave those pointing at
    whatever happens to hold that id locally, which is a real but unrelated task.
    That fails open, producing a plausible wrong edge rather than an error.

    Machines are therefore given disjoint friendly-id ranges so an imported id
    cannot collide. If one does anyway, that invariant is broken and the right
    response is to refuse the row loudly, not to paper over it.

    Raises ValueError on a payload that does not meet the insertion contract, so
    malformed content is a hard failure (genuine invalid content) rather than a
    silently-skipped collision.
    """
    _validate_remote_task_payload(task_dict)
    incoming_id = task_dict["id"]
    taken = conn.execute("SELECT uuid FROM tasks WHERE id = ?", (incoming_id,)).fetchone()
    if taken and taken["uuid"] != task_uuid:
        if not _sync_json_output():
            error_console.print(
                f"[red]Refusing {incoming_id}: that id already names a different "
                f"task here (local uuid {taken['uuid']}, incoming {task_uuid}). "
                f"The machines' id ranges have overlapped; reconcile before "
                f"syncing further.[/red]"
            )
        return False

    link = _parent_link_for_remote_task(conn, task_dict)

    cur = conn.execute(
        """INSERT OR IGNORE INTO tasks
           (id, uuid, title, project, status, priority, due, defer, owner,
            tags, blocked_by, parent_id, description, done_when,
            session_id, session_source, state_reason, expectations,
            created_in_session, created_at, updated_at, completed_at,
            started_at, claimed_machine, claimed_session, claimed_agent, claimed_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                   ?, ?, ?, ?, ?, ?, ?)""",
        (
            incoming_id,
            task_uuid,
            task_dict["title"],
            task_dict["project"],
            task_dict.get("status", "open"),
            task_dict.get("priority", 2),
            task_dict.get("due"),
            task_dict.get("defer"),
            task_dict.get("owner"),
            ",".join(task_dict["tags"]) if task_dict.get("tags") else None,
            (",".join(task_dict["blocked_by"]) if task_dict.get("blocked_by") else None),
            link["parent_id"],
            task_dict.get("description"),
            task_dict.get("done_when"),
            task_dict.get("session_id"),
            task_dict.get("session_source"),
            task_dict.get("state_reason"),
            (
                json.dumps(task_dict["expectations"])
                if isinstance(task_dict.get("expectations"), dict)
                else task_dict.get("expectations")
            ),
            task_dict.get("created_in_session"),
            task_dict.get("created_at", datetime.now().isoformat()),
            task_dict.get("updated_at", datetime.now().isoformat()),
            task_dict.get("completed_at"),
            task_dict.get("started_at"),
            *(task_dict.get(key) for key in CLAIM_FIELDS),
        ),
    )
    # INSERT OR IGNORE is a no-op when the uuid already exists locally (uuid is
    # UNIQUE), e.g. the task was already inserted under a renumbered id. Report
    # whether a row was actually inserted rather than unconditionally claiming
    # success, so callers do not treat a uniqueness-ignore as a fresh insert.
    inserted = cur.rowcount > 0
    if inserted:
        _set_pending_parent(conn, task_uuid, link["pending_id"], link["pending_uuid"])
        _record_remote_applied(conn, task_uuid, task_dict.get("parent_uuid") or None)
    if commit:
        _commit(conn)
    return inserted


# ---------------------------------------------------------------------------
# bloon cloud status
# ---------------------------------------------------------------------------


def _load_id_collision_records(conn: sqlite3.Connection) -> list[CollisionRecord]:
    """Parse the recorded display-id collisions from cloud_state."""
    row = conn.execute("SELECT value FROM cloud_state WHERE key = 'id_collisions'").fetchone()
    raw = row["value"] if row else None
    try:
        items = json.loads(raw) if raw else []
    except (json.JSONDecodeError, TypeError):
        return []
    return [it for it in items if isinstance(it, dict)]


def _detect_id_collisions(conn: sqlite3.Connection) -> list[CollisionRecord]:
    """Return live display-id collisions, validated against current local state.

    Sourced from the records that resilient pulls write (see
    _record_id_collision). Each is confirmed still-live: the contested friendly
    id must still name a local task whose uuid differs from the incoming one.
    Stale records (row deleted, already renumbered, or since resolved) are
    dropped. Both sides' uuid and title are returned so the operator can decide.
    """
    live: list[dict] = []
    seen: set[tuple] = set()
    for rec in _load_id_collision_records(conn):
        incoming_id = rec.get("id")
        incoming_uuid = rec.get("incoming_uuid")
        if not incoming_id or not incoming_uuid:
            continue
        key = (incoming_id, incoming_uuid)
        if key in seen:
            continue
        # Already converged: the incoming task now exists locally under its uuid
        # (e.g. a later pull inserted it under a renumbered id). The collision is
        # resolved even if the old contested id is still occupied, so reconcile
        # must not renumber the local task on the strength of a stale record.
        incoming = conn.execute("SELECT id FROM tasks WHERE uuid = ?", (incoming_uuid,)).fetchone()
        if (incoming["id"] if incoming else None) != rec.get("rename_source_id"):
            continue
        local = conn.execute(
            "SELECT id, uuid, title FROM tasks WHERE id = ?", (incoming_id,)
        ).fetchone()
        if local is None or local["uuid"] == incoming_uuid:
            continue  # stale: nothing local holds this id, or it is the same task
        seen.add(key)
        live.append(
            {
                "id": incoming_id,
                "local_uuid": local["uuid"],
                "local_title": local["title"],
                "incoming_uuid": incoming_uuid,
                "incoming_title": rec.get("incoming_title"),
                "incoming_task": rec.get("incoming_task"),
                **{
                    key: rec[key]
                    for key in ("rename_source_id", "rename_project", "original_id")
                    if key in rec
                },
            }
        )
    return live


def _rescan_id_collisions(conn: sqlite3.Connection) -> list[CollisionRecord]:
    """Authoritatively find collisions by scanning the full remote corpus.

    Record-based detection only sees collisions a resilient pull has already
    skipped-and-recorded, so it misses divergence that predates this code or has
    not been re-encountered since. This pulls every remote task row (read-only:
    it does not advance the sync cursor or apply anything) and reports each
    incoming friendly id that a different local uuid already holds. Both sides'
    uuid and title are returned.
    """
    entries, _cursor = _fetch_remote_tasks(0)

    found: list[dict] = []
    seen: set[tuple] = set()
    routes = _active_project_rename_routes(conn, get_project_renames(conn))
    for entry in entries:
        if getattr(entry, "is_deleted", False):
            continue
        task_dict = _entry_to_task_dict(entry)
        if not task_dict:
            continue
        original_id = task_dict.get("id")
        task_dict = _normalize_renamed_task(conn, task_dict, routes)
        incoming_id = task_dict.get("id")
        incoming_uuid = entry.source_id
        if not incoming_id or not incoming_uuid:
            continue
        # Already converged: the incoming task exists locally under its uuid
        # (e.g. it was reconciled here to a new id and only the remote's old
        # snapshot is awaiting the renumber push). Skip it so --rescan does not
        # renumber the local task on a collision that is already resolved. Same
        # rule as _detect_id_collisions.
        if conn.execute("SELECT 1 FROM tasks WHERE uuid = ?", (incoming_uuid,)).fetchone():
            continue
        local = conn.execute(
            "SELECT id, uuid, title FROM tasks WHERE id = ?", (incoming_id,)
        ).fetchone()
        if local is None or local["uuid"] == incoming_uuid:
            continue
        key = (incoming_id, incoming_uuid)
        if key in seen:
            continue
        seen.add(key)
        found.append(
            {
                "id": incoming_id,
                "local_uuid": local["uuid"],
                "local_title": local["title"],
                "incoming_uuid": incoming_uuid,
                "incoming_title": task_dict.get("title"),
                "incoming_task": task_dict,
                **({"original_id": original_id} if original_id != incoming_id else {}),
            }
        )
    return found


def _next_free_id(conn: sqlite3.Connection, prefix: str, reserved: set[str]) -> str:
    """Lowest free ``{prefix}-{seq}`` for the project, skipping reserved ids.

    ``reserved`` holds ids already planned this run plus every incoming contested
    id, so a renumber never lands on an id another collision is about to claim.
    Starts from max(highest existing numeric id, the project's next_seq) + 1, so
    a renumber never reuses the id of a deleted task.
    """
    digit_start = len(prefix) + 2
    seq_expr = f"CAST(SUBSTR(id, {digit_start}) AS INTEGER)"
    row = conn.execute(
        f"SELECT MAX({seq_expr}) FROM tasks WHERE id LIKE ? AND SUBSTR(id, ?) GLOB '[0-9]*'",
        (f"{prefix}-%", digit_start),
    ).fetchone()
    max_existing = row[0] or 0

    proj = conn.execute("SELECT next_seq FROM projects WHERE prefix = ?", (prefix,)).fetchone()
    stored_seq = proj["next_seq"] if proj is not None else 1
    seq = max(max_existing + 1, stored_seq)

    while True:
        try:
            check_task_sequence(prefix, seq)
        except ValueError as e:
            raise click.ClickException(str(e)) from e
        candidate = f"{prefix}-{seq}"
        if candidate not in reserved and (
            conn.execute("SELECT 1 FROM tasks WHERE id = ?", (candidate,)).fetchone() is None
        ):
            return candidate
        seq += 1


def _reference_origin(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    parent_field: bool,
    local_uuid: str,
    local_was_pulled: bool,
) -> tuple[str, str]:
    """Which task a referencing row means by the contested id.

    Returns ``(verdict, reason)`` where verdict is ``local`` (the reference
    follows the renumbered local task), ``incoming`` (it means the remote task
    that takes the contested id, so it keeps it) or ``ambiguous`` (kept, and
    reported). ``row`` carries the referencing task's uuid and updated_at.

    The evidence is ``cloud_remote_applied``: a row that still matches it is
    exactly as a pull wrote it, so its references are the sender's. A sender
    that published the parent's uuid settles parent links outright.
    """
    rec = conn.execute(
        "SELECT updated_at, parent_uuid FROM cloud_remote_applied WHERE task_uuid = ?",
        (row["uuid"],),
    ).fetchone()
    if rec is None:
        return "local", "written on this machine"
    as_pulled = rec["updated_at"] == row["updated_at"]
    if parent_field and as_pulled and rec["parent_uuid"]:
        if rec["parent_uuid"] == local_uuid:
            return "local", "sender named the local task's uuid"
        return "incoming", "sender named the incoming task's uuid"
    if not as_pulled:
        return "ambiguous", "pulled, then edited on this machine"
    if local_was_pulled:
        return "ambiguous", "pulled, and the local task itself also arrived by pull"
    return "incoming", "as pulled from the colliding machine"


def _classify_collision_references(
    conn: sqlite3.Connection, contested_id: str, local_uuid: str
) -> dict[str, list[dict]]:
    """Sort every reference to ``contested_id`` by the task it means.

    Renumbering the local side used to rewrite every reference on every row,
    so rows pulled from the colliding machine, which mean the incoming task,
    were dragged onto the renumbered local task. See
    docs/conflict-reconciliation.md for the rule.
    """
    out: dict[str, list[dict]] = {"local": [], "incoming": [], "ambiguous": []}
    local_was_pulled = (
        conn.execute(
            "SELECT 1 FROM cloud_remote_applied WHERE task_uuid = ?", (local_uuid,)
        ).fetchone()
        is not None
    )
    token = task_id_token_pattern(contested_id)
    like = "%" + contested_id.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"

    def add(row: sqlite3.Row, field: str, *, comment_id: int | None = None) -> None:
        if row["uuid"] == local_uuid:
            verdict, reason = "local", "the renumbered task itself"
        else:
            verdict, reason = _reference_origin(
                conn,
                row,
                parent_field=field == "parent_id",
                local_uuid=local_uuid,
                local_was_pulled=local_was_pulled,
            )
        item: dict = {"task_id": row["id"], "task_uuid": row["uuid"], "field": field}
        if comment_id is not None:
            item["comment_id"] = comment_id
            dirty = conn.execute(
                "SELECT 1 FROM sync_outbox o JOIN task_comments c ON c.sync_id = o.key "
                "WHERE o.kind = 'comment' AND c.id = ?",
                (comment_id,),
            ).fetchone()
            if dirty:
                verdict, reason = "local", "comment written on this machine, not yet pushed"
            else:
                reason = f"comment on a task {reason}"
        item["reason"] = reason
        out[verdict].append(item)

    for row in conn.execute(
        "SELECT id, uuid, updated_at FROM tasks WHERE parent_id = ? ORDER BY id", (contested_id,)
    ):
        add(row, "parent_id")
    for row in conn.execute(
        "SELECT id, uuid, updated_at, blocked_by FROM tasks "
        "WHERE blocked_by LIKE ? ESCAPE '\\' ORDER BY id",
        (like,),
    ).fetchall():
        if contested_id in [b.strip() for b in row["blocked_by"].split(",")]:
            add(row, "blocked_by")
    for col in ("description", "done_when"):
        for row in conn.execute(
            f"SELECT id, uuid, updated_at, {col} AS val FROM tasks "
            f"WHERE {col} LIKE ? ESCAPE '\\' ORDER BY id",
            (like,),
        ).fetchall():
            if row["val"] and token.search(row["val"]):
                add(row, col)
    for row in conn.execute(
        "SELECT c.id AS comment_id, c.body, t.id, t.uuid, t.updated_at "
        "FROM task_comments c JOIN tasks t ON t.id = c.task_id "
        "WHERE c.body LIKE ? ESCAPE '\\' ORDER BY c.id",
        (like,),
    ).fetchall():
        if row["body"] and token.search(row["body"]):
            add(row, "comment", comment_id=row["comment_id"])
    return out


def _detach_parent_links(
    conn: sqlite3.Connection, items: list[dict], contested_id: str, incoming_uuid: str
) -> None:
    """Move kept parent links into the pending journal, aimed at the incoming task.

    The rows mean the incoming task, which is inserted at the contested id
    right after the renumber. Deferring them through cloud_pending_parents
    (by uuid) instead of leaving a dangling id means the link lands on the
    incoming task whatever id it ends up holding. Each row keeps its
    updated_at so it still reads as pulled, not as a local edit to push.
    """
    for item in items:
        if item["field"] != "parent_id":
            continue
        if not conn.execute("SELECT 1 FROM tasks WHERE uuid = ?", (item["task_uuid"],)).fetchone():
            continue
        _set_parent(conn, item["task_uuid"], None)
        _set_pending_parent(conn, item["task_uuid"], contested_id, incoming_uuid)
    conn.commit()


def _keep_references(conn: sqlite3.Connection, items: list[dict]) -> KeepReferences:
    """The renumber exemptions for references kept at the contested id."""
    blocked: set[str] = set()
    text: set[tuple[str, str]] = set()
    comments: set[int] = set()
    for item in items:
        current = conn.execute(
            "SELECT id FROM tasks WHERE uuid = ?", (item["task_uuid"],)
        ).fetchone()
        if current is None:
            continue
        if item["field"] == "blocked_by":
            blocked.add(current["id"])
        elif item["field"] in ("description", "done_when"):
            text.add((current["id"], item["field"]))
        elif item["field"] == "comment":
            comments.add(item["comment_id"])
    return KeepReferences(frozenset(blocked), frozenset(text), frozenset(comments))


def _plan_reconcile(conn: sqlite3.Connection, rescan: bool = False) -> list[CollisionRecord]:
    """Pair each live collision with a free id to move the local side to.

    With ``rescan``, collisions come from an authoritative remote pull-scan;
    otherwise from the records resilient pulls have written.
    """
    collisions = _detect_id_collisions(conn)
    if rescan:
        persisted = {(item["id"], item["incoming_uuid"]): item for item in collisions}
        collisions = [item for item in collisions if item.get("rename_source_id")]
        for item in _rescan_id_collisions(conn):
            prior = persisted.get((item["id"], item["incoming_uuid"]), {})
            collisions.append({**prior, **item})

    # N-way guard: if two different remote uuids both claim one local id, the
    # plan would try to renumber that id twice. The first renumber commits and
    # the second fails (the id is gone), leaving a partial reconcile. Refuse
    # before any write; a deterministic N-way winner policy is separate work.
    claims: dict[str, set[str]] = {}
    for c in collisions:
        claims.setdefault(c["id"], set()).add(c["incoming_uuid"])
    ambiguous = sorted(cid for cid, uuids in claims.items() if len(uuids) > 1)
    if ambiguous:
        raise click.ClickException(
            f"multiple remote tasks claim the same friendly id "
            f"({', '.join(ambiguous)}); refusing partial reconcile. "
            f"Resolve these N-way collisions manually."
        )

    reserved: set[str] = {c["id"] for c in collisions}  # never reuse a contested id
    plan: list[CollisionRecord] = []
    for c in collisions:
        prefix = c["id"].rsplit("-", 1)[0]
        new_id = _next_free_id(conn, prefix, reserved)
        reserved.add(new_id)
        references = _classify_collision_references(conn, c["id"], c["local_uuid"] or "")
        plan.append({**c, "new_id": new_id, "references": references})
    return plan


def _remove_id_collision_record(
    conn: sqlite3.Connection, incoming_id: str, incoming_uuid: str
) -> None:
    """Drop a resolved collision from the recorded list."""
    items = _load_id_collision_records(conn)
    items = [
        it
        for it in items
        if (it.get("id"), it.get("incoming_uuid")) != (incoming_id, incoming_uuid)
    ]
    _set_cloud_state(conn, "id_collisions", json.dumps(items))


def _remove_id_collision_records_for_uuid(conn: sqlite3.Connection, incoming_uuid: str) -> None:
    """Invalidate every stored collision snapshot for a uuid, on any tombstone.

    A collision record durably retains the remote payload for replay after the
    cursor advances. If that uuid is later deleted remotely, its tombstone can
    arrive while the task is absent locally; without this the pre-deletion
    snapshot would linger and reconcile/replay could reinsert it, resurrecting a
    task the fleet deleted. A tombstone therefore supersedes the snapshot
    regardless of whether the task currently exists locally.
    """
    items = _load_id_collision_records(conn)
    kept = [it for it in items if it.get("incoming_uuid") != incoming_uuid]
    if len(kept) != len(items):
        _set_cloud_state(conn, "id_collisions", json.dumps(kept))


def _backup_db_before_reconcile() -> Path:
    """Snapshot the shared bloon DB before any reconcile write (governance gate).

    Uses the SQLite backup API so the copy is consistent even against a live
    database. Returns the backup path for the operator record.
    """
    from bloon.config import get_db_path

    src = get_db_path()
    backups = src.parent / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = backups / f"{src.stem}-pre-reconcile-{ts}{src.suffix or '.db'}"
    with sqlite3.connect(src) as source, sqlite3.connect(dest) as target:
        source.backup(target)
    return dest


def _print_reference_plan(item: CollisionRecord) -> None:
    """Say which references to a contested id move and which stay."""
    refs = item.get("references") or {"local": [], "incoming": [], "ambiguous": []}
    console.print(
        f"{item['id']}: {len(refs['local'])} reference(s) follow the local task to "
        f"{item['new_id']}, {len(refs['incoming'])} stay with the incoming task, "
        f"{len(refs['ambiguous'])} ambiguous"
    )
    for ref in refs["ambiguous"]:
        where = ref["field"]
        if ref.get("comment_id") is not None:
            where = f"comment {ref['comment_id']}"
        console.print(
            f"  [yellow]ambiguous[/yellow] {ref['task_id']} {where}: {ref['reason']}; "
            f"kept at {item['id']}"
        )


@cloud.command()
@click.option("--apply", "apply_changes", is_flag=True, help="Write changes (default: dry-run).")
@click.option("--yes", is_flag=True, help="Skip the confirmation prompt (requires --apply).")
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output.")
@click.option(
    "--rescan",
    is_flag=True,
    help="Scan the full remote corpus for collisions (authoritative; needs network).",
)
def reconcile(apply_changes: bool, yes: bool, as_json: bool, rescan: bool) -> None:
    """List and heal cross-machine display-id collisions.

    A display-id collision is one friendly id naming a different task on two
    machines (different uuids). This lists each collision with both sides' uuid
    and title, then, with --apply, renumbers the LOCAL side to a free id in this
    machine's band so the incoming task can take the contested id. The uuid is
    kept canonical. References (parent_id, blocked_by, free text) written on
    this machine follow the renumbered task; references pulled from the
    colliding machine mean the incoming task and keep the id. References whose
    origin cannot be told are kept and listed as ambiguous for review.
    Dry-run by default; --apply backs up the shared DB and prompts before
    writing.

    By default collisions come from what resilient pulls have already recorded.
    Use --rescan to pull the full remote corpus and find collisions that predate
    that recording or have not been re-encountered since (read-only scan).
    """
    conn = get_db()
    _ensure_cloud_tables(conn)

    plan = _plan_reconcile(conn, rescan=rescan)

    # The full incoming_task payload is recovery data, not display data; keep it
    # out of JSON/table output.
    def _display(items: list[CollisionRecord]) -> list[dict]:
        return [{k: v for k, v in it.items() if k != "incoming_task"} for it in items]

    if as_json and not apply_changes:
        console.print(json.dumps({"collisions": _display(plan), "applied": False}, indent=2))
        return

    if not plan:
        if not as_json:
            console.print("[green]No display-id collisions to reconcile.[/green]")
        else:
            console.print(json.dumps({"collisions": [], "applied": False}, indent=2))
        return

    if not as_json:
        table = Table(title=f"Display-ID Collisions ({len(plan)})")
        table.add_column("Contested ID", style="bold")
        table.add_column("Local (uuid / title)")
        table.add_column("Incoming (uuid / title)")
        table.add_column("Local renumbers to", style="cyan")
        for item in plan:
            table.add_row(
                item["id"],
                f"{item['local_uuid'][:8]} / {item['local_title'] or '?'}",
                f"{item['incoming_uuid'][:8]} / {item['incoming_title'] or '?'}",
                item["new_id"],
            )
        console.print(table)
        for item in plan:
            _print_reference_plan(item)

    if not apply_changes:
        console.print(
            "[dim]Dry run. Re-run with --apply to renumber the local side "
            "(a DB backup is taken first). uuid stays canonical.[/dim]"
        )
        return

    # Healing needs the incoming payload to re-insert the row once its id is
    # freed. Legacy metadata-only records (recorded before the payload was
    # persisted) cannot converge; require --rescan to rediscover them in full.
    if any(
        not item.get("rename_source_id") and not isinstance(item.get("incoming_task"), dict)
        for item in plan
    ):
        raise click.ClickException(
            "one or more collisions lack the incoming payload needed to "
            "converge; rerun with --rescan before --apply"
        )

    # Validate every payload before backup/mutation: a malformed payload (e.g. a
    # legacy or corrupted record missing title/project) must fail closed here,
    # never after renumber_task_atomic has already committed the local rename,
    # which would leave a partial reconcile.
    for item in plan:
        if item.get("rename_source_id"):
            prefix = item["id"].partition("-")[0]
            if not conn.execute(
                "SELECT 1 FROM projects WHERE name = ? AND prefix = ?",
                (item["rename_project"], prefix),
            ).fetchone():
                raise click.ClickException(
                    f"rename destination for {item['id']} has a project registration conflict. "
                    "See 'bloon cloud conflicts'."
                )
            continue  # replay uses the live row; there is no snapshot to insert
        try:
            _validate_remote_task_payload(item["incoming_task"])
        except ValueError as exc:
            raise click.ClickException(
                f"collision for {item['id']} has an uninsertable incoming "
                f"payload ({exc}); refusing to reconcile it"
            ) from exc

    if not yes:
        if as_json:
            fail("--apply with --json requires --yes (cannot prompt).", json_output=True)
        if not confirm_or_fail(
            f"Renumber {len(plan)} local task(s) in the shared fleet DB?", "--yes"
        ):
            console.print("Aborted. No changes written.")
            return

    backup_path = _backup_db_before_reconcile()
    if not as_json:
        console.print(f"[green]Backup written: {backup_path}[/green]")

    # Block automatic push for the whole operation and LEAVE it blocked. The
    # inserted incoming rows are the snapshots recorded when the collision was
    # first seen; a row may have been edited remotely since (a newer version
    # beyond the local cursor). Blocking push forces the operator through a pull
    # first, which applies any newer remote version over the snapshot before
    # anything is pushed, so reconcile can never push a stale row over a newer
    # remote one (both are keyed by the same uuid on the server).
    _set_cloud_state(conn, "auto_sync_push_blocked", "true")
    conn.commit()

    from bloon.db import renumber_task_atomic

    conn.execute("PRAGMA foreign_keys = ON")
    results = []
    for item in plan:
        # 1. References that mean the incoming task keep the contested id:
        #    parent links wait in the pending journal for the incoming task,
        #    and the renumber leaves the rest alone.
        refs = item["references"]
        kept = refs["incoming"] + refs["ambiguous"]
        _detach_parent_links(conn, kept, item["id"], item["incoming_uuid"])
        # 2. Move the local task off the contested id (frees the id, uuid kept).
        renumber_task_atomic(conn, item["id"], item["new_id"], _keep_references(conn, kept))
        # 3. Insert the incoming task under the now-free id so the fleet
        #    converges immediately, instead of hoping a later pull replays a row
        #    that is already behind the cursor.
        if item.get("rename_source_id"):
            _refresh_focus_caches(conn, _replay_stored_project_renames(conn))
            row = conn.execute("SELECT uuid FROM tasks WHERE id = ?", (item["id"],)).fetchone()
            inserted = bool(row and row["uuid"] == item["incoming_uuid"])
        else:
            inserted = _insert_collision_task(conn, item)
        # 4. Advance next_seq past the id we just minted, so it is never reused.
        prefix, seq = item["new_id"].rsplit("-", 1)
        conn.execute(
            "UPDATE projects SET next_seq = MAX(next_seq, ?) WHERE prefix = ?",
            (int(seq) + 1, prefix),
        )
        # 5. Drop the record only once the incoming row is safely local.
        if inserted:
            _remove_id_collision_record(conn, item["id"], item["incoming_uuid"])
        conn.commit()
        results.append(
            {
                "old_id": item["id"],
                "new_id": item["new_id"],
                "incoming_inserted": inserted,
                "references_followed": len(refs["local"]),
                "references_kept": len(refs["incoming"]),
                "ambiguous": refs["ambiguous"],
            }
        )

    _resolve_pending_parent_links(conn)
    if any(item.get("rename_source_id") for item in plan):
        from bloon.config import get_db_path

        cloud_content.retry_pending(conn, get_db_path(), {})
    conn.commit()

    if as_json:
        console.print(
            json.dumps(
                {"applied": True, "backup": str(backup_path), "results": results},
                indent=2,
            )
        )
    else:
        console.print(f"[green]Renumbered {len(results)} local task(s).[/green]")
        if any(r["ambiguous"] for r in results):
            console.print(
                "[yellow]Ambiguous references were left on the contested id (the "
                "incoming task). Check each one listed above and point it at the "
                "renumbered id if it meant the local task.[/yellow]"
            )
        console.print(
            "[yellow]Automatic push is blocked until you pull. Run, in order:[/yellow]\n"
            "  bloon cloud pull   # applies any newer remote version over the "
            "inserted snapshot\n"
            "  bloon cloud push   # propagates the renumbers to the fleet"
        )


@cloud.command()
@click.option("--dry-run", is_flag=True, help="Count what would be uploaded; change nothing.")
@click.option(
    "--kind",
    "kinds",
    multiple=True,
    type=click.Choice(list(cloud_content._BACKFILL_SQL)),
    help="Limit to one content kind (repeatable).",
)
def backfill(dry_run: bool, kinds: tuple[str, ...]) -> None:
    """Upload existing comments, refs, links, aliases and attachments.

    Content written before content sync existed is never queued implicitly, so
    an upgrade cannot trigger a surprise bulk upload. Run this once per machine
    after 'bloon cloud pull'. It is paced to Valt's rate limits, resumable, and
    idempotent: rows Valt already holds unchanged are skipped.
    """
    conn = get_db()
    _ensure_cloud_tables(conn)
    counts = cloud_content.backfill_counts(conn)
    table = Table(title="Content Backfill" + (" (dry run)" if dry_run else ""))
    table.add_column("Kind", style="bold")
    table.add_column("Rows", justify="right")
    for kind in cloud_content._BACKFILL_SQL:
        if not kinds or kind in kinds:
            table.add_row(kind, str(counts[kind]))
    console.print(table)
    console.print(f"[dim]Attachment bytes on this machine: {counts['attachment_bytes']}[/dim]")
    if dry_run:
        return
    if not _load_cloud_config():
        error_console.print("[red]Cloud not configured. Run 'bloon cloud setup' first.[/red]")
        raise SystemExit(1)
    if not cloud_content.is_bootstrapped(conn):
        error_console.print(
            "[yellow]Run 'bloon cloud pull' first so this machine adopts remote "
            "content before uploading its own.[/yellow]"
        )
        raise SystemExit(1)
    queued = cloud_content.enqueue_backfill(conn, kinds or None)
    console.print(f"[dim]Queued {queued} new content row(s) for upload[/dim]")
    _manual_content_push(conn, dry_run=False)
    _set_cloud_state(conn, "content_backfilled_at", datetime.now().isoformat())


@cloud.command()
def status():
    """Show cloud sync status."""
    conn = get_db()
    _ensure_cloud_tables(conn)

    config = _load_cloud_config()
    if not config:
        error_console.print("[red]Cloud not configured. Run 'bloon cloud setup' first.[/red]")
        raise SystemExit(1)

    sync_cursor = _get_cloud_state(conn, "sync_cursor") or "0"
    last_push = _get_cloud_state(conn, "last_push_at") or "never"
    last_pull = _get_cloud_state(conn, "last_pull_at") or "never"
    auto_enabled, auto_reason = automatic_sync_status(conn)
    auto_attempt = _get_cloud_state(conn, "auto_sync_last_attempt_at") or "never"
    auto_success = _get_cloud_state(conn, "auto_sync_last_success_at") or "never"
    auto_failure = _get_cloud_state(conn, "auto_sync_last_failure_at") or "never"
    auto_failure_phase = _get_cloud_state(conn, "auto_sync_last_failure_phase") or "none"
    auto_error = _get_cloud_state(conn, "auto_sync_last_error") or "none"
    pull_retries = _get_cloud_state(conn, "auto_sync_pull_retry_count") or "0"
    push_retries = _get_cloud_state(conn, "auto_sync_push_retry_count") or "0"
    pull_next_retry = _get_cloud_state(conn, "auto_sync_pull_next_retry_at") or "none"
    push_next_retry = _get_cloud_state(conn, "auto_sync_push_next_retry_at") or "none"
    push_blocked = _get_cloud_state(conn, "auto_sync_push_blocked") == "true"
    pull_required = _pull_required(conn)
    status_now = _auto_now()

    local_count = conn.execute(
        "SELECT COUNT(*) as cnt FROM tasks WHERE status != 'archived'"
    ).fetchone()["cnt"]

    watermark = _get_cloud_state(conn, "push_watermark")
    _ensure_remote_applied(conn)
    pending_count = conn.execute(
        f"SELECT COUNT(*) as cnt FROM tasks WHERE {_LOCALLY_CHANGED}", (watermark,)
    ).fetchone()["cnt"]

    pending_deletes = len(_get_pending_deletes(conn))
    pending_total = pending_count + pending_deletes

    conflict_count = conn.execute("SELECT COUNT(*) as cnt FROM cloud_conflicts").fetchone()["cnt"]

    # Count LIVE collisions (validated against current local state), not raw
    # records: a resolved/stale record must not keep warning the operator while
    # they are deciding whether reconciliation is complete.
    id_collisions = _detect_id_collisions(conn)

    table = Table(title="Cloud Sync Status")
    table.add_column("Property", style="bold")
    table.add_column("Value")

    table.add_row("Server", config.get("server_url", "?"))
    table.add_row("Sync Cursor", sync_cursor)
    table.add_row("Last Push", _format_relative_datetime(last_push, status_now))
    table.add_row("Last Pull", _format_relative_datetime(last_pull, status_now))
    table.add_row(
        "Automatic Sync",
        f"{'enabled' if auto_enabled else 'disabled'} ({auto_reason})",
    )
    table.add_row("Last Auto Attempt", _format_relative_datetime(auto_attempt, status_now))
    table.add_row("Last Auto Success", _format_relative_datetime(auto_success, status_now))
    table.add_row("Last Auto Failure", _format_relative_datetime(auto_failure, status_now))
    table.add_row("Last Failure Phase", auto_failure_phase)
    table.add_row("Last Auto Error", auto_error)
    table.add_row(
        "Pull Retry",
        f"{pull_retries} (next: {_format_relative_datetime(pull_next_retry, status_now)})",
    )
    table.add_row(
        "Push Retry",
        f"{push_retries} (next: {_format_relative_datetime(push_next_retry, status_now)})",
    )
    table.add_row(
        "Automatic Push Safety",
        "blocked until a pull succeeds (last pull rejected remote content)"
        if pull_required
        else "blocked until pull completes"
        if push_blocked
        else "ready",
    )
    table.add_row("Local Tasks", str(local_count))
    table.add_row("Pending Rows", str(pending_count))
    table.add_row("Pending Deletes", str(pending_deletes))
    table.add_row("Pending (unpushed)", str(pending_total))
    table.add_row("Conflicts Logged", str(conflict_count))
    if id_collisions:
        table.add_row(
            "Display-ID Collisions",
            f"[yellow]{len(id_collisions)} (run 'bloon cloud reconcile')[/yellow]",
        )
    for label, value in cloud_content.status_rows(
        conn, lambda value: _format_relative_datetime(value, status_now)
    ):
        table.add_row(label, value)

    console.print(table)

    # Remote status
    try:
        client = _get_valt_client()
        with client:
            remote_status = client.sync.status()

        remote_table = Table(title="Remote Status")
        remote_table.add_column("Property", style="bold")
        remote_table.add_column("Value")

        bloon_entries = remote_status.entries_by_producer.get("bloon", 0)
        remote_table.add_row("Bloon Entries", str(bloon_entries))
        remote_table.add_row("Total Entries", str(remote_status.total_entries))
        remote_table.add_row("Highest Seq", str(remote_status.highest_change_seq))
        backlog_label, backlog_value, suggest_pull = cloud_content.backlog_row(
            conn, remote_status.highest_change_seq
        )
        remote_table.add_row(
            backlog_label, f"[yellow]{backlog_value}[/yellow]" if suggest_pull else backlog_value
        )

        console.print()
        console.print(remote_table)

        behind = remote_status.highest_change_seq - int(sync_cursor)
        if behind > 0:
            console.print(
                f"\n[yellow]Behind by {behind} change(s). Run 'bloon cloud pull' to sync.[/yellow]"
            )
        elif pending_total > 0:
            console.print(
                f"\n[yellow]{pending_total} unpushed change(s). "
                f"Run 'bloon cloud push' to sync.[/yellow]"
            )
        else:
            console.print("\n[green]Up to date.[/green]")

    except Exception as e:
        error_console.print(f"\n[dim]Could not reach remote: {e}[/dim]")


# ---------------------------------------------------------------------------
# bloon cloud conflicts
# ---------------------------------------------------------------------------


@cloud.command()
@click.option("-n", "--limit", default=20, help="How many to show")
@click.option("--full", "show_full", is_flag=True, help="Show both snapshots")
def conflicts(limit: int, show_full: bool):
    """Show conflicts where a remote version overwrote a local edit."""
    conn = get_db()
    _ensure_cloud_tables(conn)

    rows = conn.execute(
        "SELECT * FROM cloud_conflicts ORDER BY resolved_at DESC LIMIT ?",
        (limit,),
    ).fetchall()
    if not rows:
        console.print("[dim]No conflicts recorded.[/dim]")
        return

    total = conn.execute("SELECT COUNT(*) as cnt FROM cloud_conflicts").fetchone()["cnt"]

    table = Table(title=f"Sync Conflicts (showing {len(rows)} of {total})")
    table.add_column("Task", style="bold")
    table.add_column("When")
    table.add_column("Resolution")
    table.add_column("Local title that was overwritten")
    for r in rows:
        try:
            local = json.loads(r["local_snapshot"])
        except (json.JSONDecodeError, TypeError):
            local = {}
        table.add_row(
            r["task_id"],
            str(r["resolved_at"]),
            r["resolution"] or "server_wins",
            str(local.get("title", "?"))[:60],
        )
    console.print(table)

    if show_full:
        for r in rows:
            console.print(f"\n[bold]{r['task_id']}[/bold] @ {r['resolved_at']}")
            console.print("[dim]local:[/dim]")
            console.print(r["local_snapshot"])
            console.print("[dim]remote (applied):[/dim]")
            console.print(r["remote_snapshot"])
    else:
        console.print("\n[dim]Use --full to see the overwritten local versions.[/dim]")
