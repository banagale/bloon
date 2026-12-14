"""Valt sync for task content beyond the task row.

The task row has synced since the Valt cutover; nothing else did, so a machine
rebuilt from Valt lost every comment, reference, link, alias and attachment.
This module carries them as their own Valt kinds:

==================  ==========================================  ================
kind                source_id                                   identity
==================  ==========================================  ================
comment             ``comment:<sync_id>``                       comment sync_id
ref                 ``ref:<sha256(key)[:40]>``                  task uuid, type,
                                                                value
link                ``link:<sha256(key)[:40]>``                 source uuid,
                                                                target uuid, type
task_attachment     ``task_attachment:<sha256(key)[:40]>``      task uuid, hash
alias               ``alias:<old_id>``                          old friendly id
project_rename      ``project_rename:<sync_id>``                rename sync_id
attachment          ``attachment:<hash>``                       content SHA-256
attachment_chunk    ``attachment_chunk:<hash>:<index>``         hash, index
==================  ==========================================  ================

Valt keys entries by (producer, source_id) across kinds, so every content
source_id carries a kind prefix; task rows keep their bare UUID.

Content travels on two streams with their own cursors, separate from the task
cursor. A machine upgrading from a task-only client starts them at 0 and so
receives content pushed by peers while it was still on the old version, which
a shared cursor would already have skipped. Blobs are pulled before rows and
in small pages because one blob entry can approach 1 MB.

Local changes are recorded by database triggers in ``sync_outbox`` (see
``bloon.db.SYNC_TRIGGERS``). Existing history is never enqueued implicitly:
``bloon cloud backfill`` uploads it, paced and idempotently.

Attachment bytes are hex encoded. Valt computes a full-text ``tsvector`` over
every entry's content; base64's ``+`` and ``/`` would split a blob into tens of
thousands of junk lexemes and can exceed Postgres' 1 MB tsvector limit, while
a hex run is one over-long token that Postgres skips. Bytes above
``CHUNK_BYTES`` travel as chunk entries so each entry stays under Valt's 1 MB
content limit. External files above the configured cap are recorded as
machine-local: peers learn the attachment exists and show it as missing.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import tempfile
import time
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import MAXYEAR, MINYEAR, UTC, datetime
from pathlib import Path
from typing import Any

from bloon.db import (
    MAX_TASK_SEQUENCE,
    _decompress_attachment_content,
    alias_reason,
    get_files_dir,
    get_prefix_reservation,
    list_focus,
    preserve_task_updated_at,
    rekey_task_ids,
)
from bloon.ids import normalize_prefix, parse_friendly_id

PRODUCER = "bloon"
TASK_KIND = "task"
CONTENT_SCHEMA_VERSION = 1

COMMENT = "comment"
REF = "ref"
LINK = "link"
ALIAS = "alias"
PROJECT_RENAME = "project_rename"
TASK_ATTACHMENT = "task_attachment"
ATTACHMENT = "attachment"
CHUNK = "attachment_chunk"

ROW_KINDS = (COMMENT, REF, LINK, ALIAS, TASK_ATTACHMENT, PROJECT_RENAME)
BLOB_KINDS = (ATTACHMENT, CHUNK)
US = "\x1f"


@dataclass(frozen=True)
class Stream:
    name: str
    cursor_key: str
    kinds: tuple[str, ...]
    page_limit: int
    # Automatic sync runs inside ordinary commands with a 3 second client
    # timeout, so it takes small pages: two blob entries are at most ~1.5 MB.
    auto_page_limit: int


STREAMS = (
    Stream("blobs", "content_cursor_blobs", BLOB_KINDS, 16, 2),
    Stream("rows", "content_cursor_rows", ROW_KINDS, 250, 100),
)
BLOBS, ROWS = STREAMS
STREAM_LABELS = {
    "blobs": "attachments",
    "rows": "comments, refs, links, aliases and project renames",
}

# Automatic catch-up. A command keeps pulling pages until this much wall-clock
# time has passed, so a peer behind a large backfill catches up in tens of
# commands rather than thousands. Every stream still gets at least one page.
# Rows go first: they are cheap and unblock most local changes.
AUTO_PULL_BUDGET_SECONDS = 2.0
AUTO_STREAM_ORDER = (ROWS, BLOBS)
# Automatic pages start at auto_page_limit and grow toward page_limit while the
# entries are small, aiming at about this many content bytes per page.
AUTO_PAGE_TARGET_BYTES = 1_500_000
# 'bloon cloud status' suggests an explicit pull past this many remote changes.
CATCHUP_SUGGEST_PULL_CHANGES = 1000
LEGACY_BLOCK_KEY = "content_push_blocked"
CATCHUP_SINCE_KEY = "content_catchup_since"

# Raw bytes per entry. Hex doubles it: 768 KiB plus a small JSON envelope stays
# under Valt's 1,048,576-character content limit.
CHUNK_BYTES = 384 * 1024
DEFAULT_MAX_SYNCED_ATTACHMENT_BYTES = 64 * 1024 * 1024
MAX_ATTACHMENT_ENV = "BLOON_SYNC_MAX_ATTACHMENT_BYTES"

PUSH_BATCH_ENTRIES = 100
PUSH_BATCH_BYTES = 4 * 1024 * 1024
AUTO_PUSH_MAX_ENTRIES = 100
# Automatic pushes leave bigger attachments for the paced manual push rather
# than risk the short automatic timeout on every command. They stay queued and
# 'bloon cloud status' counts them.
AUTO_PUSH_MAX_BLOB_BYTES = 512 * 1024
AUTO_PUSH_MAX_BYTES = 1024 * 1024

# Valt's per-IP token buckets: push 60 burst then 1/s, pull 120 burst then 2/s.
PUSH_BURST = 55
PUSH_INTERVAL = 1.1
PULL_BURST = 100
PULL_INTERVAL = 0.55
MAX_RETRIES = 5

APPLIED = "applied"
SKIPPED = "skipped"
DEFERRED = "deferred"
DROPPED = "dropped"
INVALID = "invalid"

_HASH_RE = re.compile(r"^[0-9a-f]{64}$")

# Seams for tests: pacing sleeps and the catch-up clock go through these.
_sleep: Callable[[float], None] = time.sleep
_monotonic: Callable[[], float] = time.monotonic


# ---------------------------------------------------------------------------
# State and tables
# ---------------------------------------------------------------------------


def ensure_content_tables(conn: sqlite3.Connection) -> None:
    """Create the pull-side bookkeeping tables. Called with the cloud tables."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS cloud_pending_content (
            source_id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            content TEXT NOT NULL,
            is_deleted INTEGER NOT NULL DEFAULT 0,
            reason TEXT,
            seen_at TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS cloud_task_tombstones (
            task_uuid TEXT PRIMARY KEY,
            seen_at TEXT DEFAULT (datetime('now'))
        );
    """)


def _get_state(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM cloud_state WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def _set_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO cloud_state (key, value) VALUES (?, ?)", (key, value))
    conn.commit()


def is_bootstrapped(conn: sqlite3.Connection) -> bool:
    return _get_state(conn, "content_bootstrapped") == "true"


# Push safety. Valt keeps one row per source_id and a push replaces it
# unconditionally, so pushing a key whose newer remote version is still in the
# unpulled tail would erase that version with no record anywhere. The block is
# per stream: the two streams carry disjoint kinds, so a key can only be
# superseded by entries on its own stream, and a caught-up rows stream lets
# comments, refs, links and aliases push while attachments are still behind.


def _block_key(stream: Stream) -> str:
    return f"content_push_blocked_{stream.name}"


def blocked_streams(conn: sqlite3.Connection) -> list[Stream]:
    """Streams whose local changes must wait for a pull to reach the end."""
    # A database last written by a single-flag client may be mid catch-up.
    legacy = _get_state(conn, LEGACY_BLOCK_KEY) == "true"
    return [s for s in STREAMS if legacy or _get_state(conn, _block_key(s)) == "true"]


def catching_up(conn: sqlite3.Connection) -> bool:
    return is_bootstrapped(conn) and bool(blocked_streams(conn))


def _block_all(conn: sqlite3.Connection) -> None:
    for stream in STREAMS:
        conn.execute(
            "INSERT OR REPLACE INTO cloud_state (key, value) VALUES (?, 'true')",
            (_block_key(stream),),
        )
    conn.execute("DELETE FROM cloud_state WHERE key = ?", (LEGACY_BLOCK_KEY,))
    conn.commit()


def _unblock(conn: sqlite3.Connection, stream: Stream) -> None:
    _set_state(conn, _block_key(stream), "false")


def record_task_tombstones(conn: sqlite3.Connection, task_uuids: Iterable[str]) -> None:
    """Remember deleted task UUIDs so content for them is dropped. No commit."""
    conn.executemany(
        "INSERT OR IGNORE INTO cloud_task_tombstones (task_uuid) VALUES (?)",
        [(u,) for u in task_uuids if u],
    )


def max_attachment_bytes() -> int:
    raw = os.environ.get(MAX_ATTACHMENT_ENV)
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    return DEFAULT_MAX_SYNCED_ATTACHMENT_BYTES


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------


def source_id_for(kind: str, key: str) -> str:
    if kind == COMMENT:
        return f"comment:{key}"
    if kind == ATTACHMENT:
        return f"attachment:{key}"
    if kind == PROJECT_RENAME:
        return f"project_rename:{key}"
    if kind == ALIAS and len(key) <= 200:
        return f"alias:{key}"
    digest = hashlib.sha256(key.encode()).hexdigest()[:40]
    return f"{kind}:{digest}"


def _task_id(conn: sqlite3.Connection, task_uuid: object) -> str | None:
    if not isinstance(task_uuid, str) or not task_uuid:
        return None
    row = conn.execute("SELECT id FROM tasks WHERE uuid = ?", (task_uuid,)).fetchone()
    return row[0] if row else None


def _task_gone(conn: sqlite3.Connection, task_uuid: object) -> bool:
    if not isinstance(task_uuid, str) or not task_uuid:
        return True
    if conn.execute(
        "SELECT 1 FROM cloud_task_tombstones WHERE task_uuid = ?", (task_uuid,)
    ).fetchone():
        return True
    return (
        conn.execute("SELECT 1 FROM cloud_deletes WHERE task_uuid = ?", (task_uuid,)).fetchone()
        is not None
    )


def _missing_task(conn: sqlite3.Connection, task_uuid: object) -> str:
    """A task that will never arrive drops the row; one still in flight defers it."""
    return DROPPED if _task_gone(conn, task_uuid) else DEFERRED


def _is_dirty(conn: sqlite3.Connection, kind: str, key: str) -> bool:
    return (
        conn.execute("SELECT 1 FROM sync_outbox WHERE kind = ? AND key = ?", (kind, key)).fetchone()
        is not None
    )


def _clear_dirty(conn: sqlite3.Connection, kind: str, key: str) -> None:
    conn.execute("DELETE FROM sync_outbox WHERE kind = ? AND key = ?", (kind, key))


def _log_conflict(
    conn: sqlite3.Connection,
    owner: str,
    kind: str,
    local: dict,
    remote: dict,
    resolution: str,
) -> None:
    conn.execute(
        "INSERT INTO cloud_conflicts (task_id, local_snapshot, remote_snapshot, resolution) "
        "VALUES (?, ?, ?, ?)",
        (
            owner,
            json.dumps({"kind": kind, **local}, default=str),
            json.dumps({"kind": kind, **remote}, default=str),
            resolution,
        ),
    )


def _preserve_overwrite(
    conn: sqlite3.Connection, owner: str, kind: str, local: dict, remote: dict
) -> None:
    """Keep a local row a remote version is about to replace, until backfill.

    Before this machine's own backfill its history is not in the outbox, so a
    differing remote row wins without counting as a local edit. Shared history
    edited separately on two machines would otherwise lose one side silently;
    this keeps that side in cloud_conflicts.
    """
    if _get_state(conn, "content_backfilled_at"):
        return
    _log_conflict(conn, owner, kind, local, remote, "server_wins_before_backfill")


# ---------------------------------------------------------------------------
# Timestamps
#
# The database stores local time without an offset, which names a different
# instant on a computer in another time zone. Entries therefore carry UTC
# instants, converted on the way out and back to local time on the way in.
# ---------------------------------------------------------------------------

_TIME_FIELDS = ("created_at", "updated_at", "added_at", "moved_at", "renamed_at", "reserved_at")


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None


def sync_instant(value: object) -> datetime | None:
    """Read a stored or remote timestamp as a UTC instant.

    A Z or UTC offset names its instant. Naive values follow how they were
    written: the updated_at trigger and Python's isoformat write local time
    with a 'T' separator, while the column default CURRENT_TIMESTAMP writes
    UTC with a space separator. Returns None for anything unreadable, and for
    the first and last year of the calendar, which some time zones cannot
    convert. It never raises: SQLite aborts the whole query when
    bloon_at_or_after does.
    """
    parsed = _parse_time(value)
    if parsed is None:
        return None
    if not parsed.tzinfo and str(value).strip()[10:11] == " ":
        parsed = parsed.replace(tzinfo=UTC)
    try:
        instant = parsed.astimezone(UTC)
    except (ValueError, OverflowError, OSError):
        return None
    return instant if MINYEAR < instant.year < MAXYEAR else None


def _precision(value: object) -> str:
    """The isoformat timespec that keeps as many fraction digits as the text has."""
    fraction = re.search(r"\.(\d+)", str(value))
    if fraction is None:
        return "seconds"
    return "milliseconds" if len(fraction[1]) <= 3 else "microseconds"


def wire_time(value: object) -> str | None:
    """A stored timestamp as the UTC instant to send, or None if unreadable."""
    instant = sync_instant(value)
    return instant.isoformat(timespec=_precision(value)) if instant else None


def local_time(value: Any, *, utc: bool = False) -> Any:
    """A received timestamp in stored form; one without an offset is unchanged.

    That is local time with a 'T', or with ``utc`` the CURRENT_TIMESTAMP form
    of the columns that use that default.
    """
    parsed, instant = _parse_time(value), sync_instant(value)
    if instant is None or parsed is None or not parsed.tzinfo:
        return value
    if utc:
        return instant.replace(tzinfo=None).isoformat(" ", _precision(value))
    return instant.astimezone().replace(tzinfo=None).isoformat(timespec=_precision(value))


def _same_row(current: tuple | None, remote: tuple | None, *times: int) -> bool:
    """Whether two rows match, reading the columns at ``times`` as instants."""
    if current is None or remote is None:
        return current is remote
    return all(
        a == b
        or (i in times and sync_instant(a) is not None and sync_instant(a) == sync_instant(b))
        for i, (a, b) in enumerate(zip(current, remote, strict=True))
    )


# ---------------------------------------------------------------------------
# Serialization (local row -> Valt entries)
# ---------------------------------------------------------------------------


def _entry(
    kind: str,
    source_id: str,
    content: dict,
    *,
    deleted: bool = False,
    metadata: dict | None = None,
) -> dict:
    times = {key: wire_time(content[key]) or content[key] for key in _TIME_FIELDS if key in content}
    return {
        "producer": PRODUCER,
        "kind": kind,
        "source_id": source_id,
        "schema_version": CONTENT_SCHEMA_VERSION,
        # Sorted keys keep identical rows byte-identical, so Valt's
        # content-hash check skips re-pushes and backfills of unchanged rows.
        "content": json.dumps({**content, **times}, sort_keys=True, default=str),
        "metadata": metadata,
        "is_deleted": deleted,
    }


def serialize(
    conn: sqlite3.Connection, kind: str, key: str, db_path: Path
) -> tuple[list[dict], str | None]:
    """Entries for one outbox key, or ([], reason) when it cannot be pushed."""
    sid = source_id_for(kind, key)
    if kind == COMMENT:
        row = conn.execute(
            """SELECT c.sync_id, c.body, c.created_at, c.updated_at,
                      t.uuid AS task_uuid, t.id AS task_id
                 FROM task_comments c JOIN tasks t ON t.id = c.task_id
                WHERE c.sync_id = ?""",
            (key,),
        ).fetchone()
        if row is None:
            return [_entry(kind, sid, {"sync_id": key}, deleted=True)], None
        content = {
            "sync_id": row["sync_id"],
            "task_uuid": row["task_uuid"],
            "body": row["body"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        return [_entry(kind, sid, content, metadata={"task_id": row["task_id"]})], None

    if kind == REF:
        parts = key.split(US, 2)
        if len(parts) != 3:
            return [], "malformed key"
        task_uuid, ref_type, ref_value = parts
        ident = {"task_uuid": task_uuid, "ref_type": ref_type, "ref_value": ref_value}
        row = conn.execute(
            """SELECT r.label, r.description, t.id AS task_id
                 FROM task_refs r JOIN tasks t ON t.id = r.task_id
                WHERE t.uuid = ? AND r.ref_type = ? AND r.ref_value = ?""",
            parts,
        ).fetchone()
        if row is None:
            return [_entry(kind, sid, ident, deleted=True)], None
        content = {**ident, "label": row["label"], "description": row["description"]}
        return [_entry(kind, sid, content, metadata={"task_id": row["task_id"]})], None

    if kind == LINK:
        parts = key.split(US)
        if len(parts) != 3:
            return [], "malformed key"
        source_uuid, target_uuid, link_type = parts
        ident = {
            "source_task_uuid": source_uuid,
            "target_task_uuid": target_uuid,
            "link_type": link_type,
        }
        row = conn.execute(
            """SELECT l.created_at, s.id AS source_id FROM task_links l
                 JOIN tasks s ON s.id = l.source_task_id
                 JOIN tasks t ON t.id = l.target_task_id
                WHERE s.uuid = ? AND t.uuid = ? AND l.link_type = ?""",
            parts,
        ).fetchone()
        if row is None:
            return [_entry(kind, sid, ident, deleted=True)], None
        content = {**ident, "created_at": row["created_at"]}
        return [_entry(kind, sid, content, metadata={"task_id": row["source_id"]})], None

    if kind == TASK_ATTACHMENT:
        parts = key.split(US)
        if len(parts) != 2:
            return [], "malformed key"
        task_uuid, file_hash = parts
        ident = {"task_uuid": task_uuid, "hash": file_hash}
        row = conn.execute(
            """SELECT a.label, a.filename, a.mime_type, a.added_at, t.id AS task_id
                 FROM task_attachments a JOIN tasks t ON t.id = a.task_id
                WHERE t.uuid = ? AND a.hash = ?""",
            parts,
        ).fetchone()
        if row is None:
            return [_entry(kind, sid, ident, deleted=True)], None
        content = {
            **ident,
            "label": row["label"],
            "filename": row["filename"],
            "mime_type": row["mime_type"],
            "added_at": row["added_at"],
        }
        return [_entry(kind, sid, content, metadata={"task_id": row["task_id"]})], None

    if kind == ALIAS:
        row = conn.execute("SELECT * FROM task_aliases WHERE old_id = ?", (key,)).fetchone()
        if row is None:
            return [_entry(kind, sid, {"old_id": key}, deleted=True)], None
        target = conn.execute(
            "SELECT uuid, project FROM tasks WHERE id = ?", (row["new_id"],)
        ).fetchone()
        content = {
            "old_id": row["old_id"],
            "new_id": row["new_id"],
            "new_task_uuid": target["uuid"] if target else None,
            "move_project": (
                target["project"]
                if target and alias_reason(conn, row["old_id"], row["new_id"]) == "moved"
                else None
            ),
            "moved_at": row["moved_at"],
            "session_id": row["session_id"],
        }
        return [_entry(kind, sid, content)], None

    if kind == PROJECT_RENAME:
        row = conn.execute("SELECT * FROM project_renames WHERE sync_id = ?", (key,)).fetchone()
        if row is None:
            return [_entry(kind, sid, {"sync_id": key}, deleted=True)], None
        content = {col: row[col] for col in PROJECT_RENAME_COLUMNS}
        return [_entry(kind, sid, content)], None

    if kind == ATTACHMENT:
        return _attachment_entries(conn, key, db_path)

    return [], f"unknown kind {kind}"


def _attachment_entries(
    conn: sqlite3.Connection, file_hash: str, db_path: Path
) -> tuple[list[dict], str | None]:
    sid = source_id_for(ATTACHMENT, file_hash)
    row = conn.execute(
        "SELECT hash, content, external_path, size, compression FROM attachments WHERE hash = ?",
        (file_hash,),
    ).fetchone()
    if row is None:
        return [_entry(ATTACHMENT, sid, {"hash": file_hash}, deleted=True)], None

    size = row["size"]
    if row["content"] is not None:
        storage = "inline"
        stored = bytes(row["content"])
        compression = row["compression"] or "none"
    else:
        storage = "external"
        compression = "none"
        if size > max_attachment_bytes():
            manifest = {
                "hash": file_hash,
                "size": size,
                "storage": "external",
                "machine_local": True,
            }
            return [_entry(ATTACHMENT, sid, manifest)], None
        path = get_files_dir(db_path, create=False) / row["external_path"]
        if not path.is_file():
            return [], "external file missing"
        stored = path.read_bytes()

    manifest: dict[str, Any] = {
        "hash": file_hash,
        "size": size,
        "storage": storage,
        "compression": compression,
        "encoding": "hex",
        "chunk_bytes": CHUNK_BYTES,
    }
    if len(stored) <= CHUNK_BYTES:
        manifest.update({"chunks": 0, "data": stored.hex()})
        return [_entry(ATTACHMENT, sid, manifest)], None

    count = math.ceil(len(stored) / CHUNK_BYTES)
    manifest.update({"chunks": count, "data": None})
    entries = [
        _entry(
            CHUNK,
            f"{CHUNK}:{file_hash}:{index}",
            {
                "hash": file_hash,
                "index": index,
                "data": stored[index * CHUNK_BYTES : (index + 1) * CHUNK_BYTES].hex(),
            },
        )
        for index in range(count)
    ]
    # Chunks first: a peer that sees the manifest can usually assemble at once.
    entries.append(_entry(ATTACHMENT, sid, manifest))
    return entries, None


# ---------------------------------------------------------------------------
# Application (Valt entry -> local row)
# ---------------------------------------------------------------------------


def apply_entry(
    conn: sqlite3.Connection,
    kind: str,
    source_id: str,
    content: str | None,
    is_deleted: bool,
    db_path: Path,
    *,
    move_focus_roots: set[str] | None = None,
) -> str:
    """Apply one pulled content entry inside the caller's guarded transaction."""
    try:
        payload = json.loads(content) if content else {}
    except (ValueError, TypeError, RecursionError):
        return INVALID
    if not isinstance(payload, dict):
        return INVALID
    for key in _TIME_FIELDS:
        if key in payload:
            payload[key] = local_time(payload[key], utc=kind in (LINK, ALIAS))
    try:
        if kind == ALIAS:
            return _apply_alias(conn, payload, bool(is_deleted), move_focus_roots)
        handler = _APPLIERS.get(kind)
        if handler is None:
            return INVALID
        return handler(conn, source_id, payload, bool(is_deleted), db_path)
    except (KeyError, TypeError, ValueError):
        return INVALID


def _apply_comment(
    conn: sqlite3.Connection, source_id: str, c: dict, deleted: bool, _db: Path
) -> str:
    sync_id = c.get("sync_id") or source_id.split(":", 1)[1]
    if deleted:
        cur = conn.execute("DELETE FROM task_comments WHERE sync_id = ?", (sync_id,))
        _clear_dirty(conn, COMMENT, sync_id)
        return APPLIED if cur.rowcount else SKIPPED
    body = c["body"]
    if not isinstance(body, str):
        raise TypeError("comment body must be a string")
    task_id = _task_id(conn, c.get("task_uuid"))
    if task_id is None:
        return _missing_task(conn, c.get("task_uuid"))
    created_at = c.get("created_at")
    updated_at = c.get("updated_at")
    local = conn.execute("SELECT * FROM task_comments WHERE sync_id = ?", (sync_id,)).fetchone()
    if local is None:
        conn.execute(
            "INSERT INTO task_comments (task_id, body, created_at, sync_id, updated_at) "
            "VALUES (?, ?, COALESCE(?, CURRENT_TIMESTAMP), ?, ?)",
            (task_id, body, created_at, sync_id, updated_at),
        )
        return APPLIED
    current = (local["task_id"], local["body"], local["created_at"], local["updated_at"])
    if _same_row(current, (task_id, body, created_at, updated_at), 2, 3):
        return SKIPPED
    if _is_dirty(conn, COMMENT, sync_id):
        local_ts = sync_instant(local["updated_at"] or local["created_at"])
        remote_ts = sync_instant(updated_at or created_at)
        snapshot = {"sync_id": sync_id, "body": local["body"], "updated_at": local["updated_at"]}
        if local_ts and (remote_ts is None or local_ts > remote_ts):
            _log_conflict(conn, task_id, COMMENT, snapshot, c, "local_wins")
            return SKIPPED
        _log_conflict(conn, task_id, COMMENT, snapshot, c, "server_wins")
    else:
        _preserve_overwrite(conn, task_id, COMMENT, dict(local), c)
    conn.execute(
        "UPDATE task_comments SET task_id = ?, body = ?, created_at = ?, updated_at = ? "
        "WHERE sync_id = ?",
        (task_id, body, created_at, updated_at, sync_id),
    )
    _clear_dirty(conn, COMMENT, sync_id)
    return APPLIED


def _apply_ref(conn: sqlite3.Connection, _sid: str, c: dict, deleted: bool, _db: Path) -> str:
    task_uuid, ref_type, ref_value = c["task_uuid"], c["ref_type"], c["ref_value"]
    if not all(isinstance(v, str) for v in (task_uuid, ref_type, ref_value)):
        raise TypeError("ref identity must be strings")
    key = US.join((task_uuid, ref_type, ref_value))
    task_id = _task_id(conn, task_uuid)
    if task_id is None:
        return SKIPPED if deleted else _missing_task(conn, task_uuid)
    local = conn.execute(
        "SELECT label, description FROM task_refs "
        "WHERE task_id = ? AND ref_type = ? AND ref_value = ?",
        (task_id, ref_type, ref_value),
    ).fetchone()
    remote = None if deleted else (c.get("label"), c.get("description"))
    current = None if local is None else (local["label"], local["description"])
    if remote == current:
        return SKIPPED
    if _is_dirty(conn, REF, key):
        # Set-like rows carry no edit time. The pending local push is the
        # later write on this machine, so it wins; the remote is kept on record.
        _log_conflict(conn, task_id, REF, {"row": current, **c}, {"row": remote, **c}, "local_wins")
        return SKIPPED
    if current is not None:
        _preserve_overwrite(conn, task_id, REF, {"row": current, **c}, {"row": remote, **c})
    if deleted:
        conn.execute(
            "DELETE FROM task_refs WHERE task_id = ? AND ref_type = ? AND ref_value = ?",
            (task_id, ref_type, ref_value),
        )
    else:
        conn.execute(
            "INSERT OR REPLACE INTO task_refs (task_id, ref_type, ref_value, label, description) "
            "VALUES (?, ?, ?, ?, ?)",
            (task_id, ref_type, ref_value, c.get("label"), c.get("description")),
        )
    return APPLIED


def _apply_link(conn: sqlite3.Connection, _sid: str, c: dict, deleted: bool, _db: Path) -> str:
    su, tu, link_type = c["source_task_uuid"], c["target_task_uuid"], c["link_type"]
    if not all(isinstance(v, str) for v in (su, tu, link_type)):
        raise TypeError("link identity must be strings")
    key = US.join((su, tu, link_type))
    source_id = _task_id(conn, su)
    target_id = _task_id(conn, tu)
    if source_id is None or target_id is None:
        if deleted:
            return SKIPPED
        if _task_gone(conn, su) or _task_gone(conn, tu):
            return DROPPED
        return DEFERRED
    local = conn.execute(
        "SELECT id, created_at FROM task_links "
        "WHERE source_task_id = ? AND target_task_id = ? AND link_type = ?",
        (source_id, target_id, link_type),
    ).fetchone()
    if deleted:
        if local is None:
            return SKIPPED
        if _is_dirty(conn, LINK, key):
            _log_conflict(conn, source_id, LINK, dict(c), {"deleted": True, **c}, "local_wins")
            return SKIPPED
        _preserve_overwrite(conn, source_id, LINK, dict(c), {"deleted": True, **c})
        conn.execute("DELETE FROM task_links WHERE id = ?", (local["id"],))
        return APPLIED
    created_at = c.get("created_at")
    if local is None:
        conn.execute(
            "INSERT OR IGNORE INTO task_links "
            "(source_task_id, target_task_id, link_type, created_at) "
            "VALUES (?, ?, ?, COALESCE(?, CURRENT_TIMESTAMP))",
            (source_id, target_id, link_type, created_at),
        )
        return APPLIED
    unchanged = _same_row((local["created_at"],), (created_at,), 0)
    if unchanged or created_at is None or _is_dirty(conn, LINK, key):
        return SKIPPED
    conn.execute("UPDATE task_links SET created_at = ? WHERE id = ?", (created_at, local["id"]))
    return APPLIED


def _apply_task_attachment(
    conn: sqlite3.Connection, _sid: str, c: dict, deleted: bool, _db: Path
) -> str:
    task_uuid, file_hash = c["task_uuid"], c["hash"]
    if not isinstance(task_uuid, str) or not isinstance(file_hash, str):
        raise TypeError("attachment link identity must be strings")
    key = US.join((task_uuid, file_hash))
    task_id = _task_id(conn, task_uuid)
    if task_id is None:
        return SKIPPED if deleted else _missing_task(conn, task_uuid)
    local = conn.execute(
        "SELECT label, filename, mime_type, added_at FROM task_attachments "
        "WHERE task_id = ? AND hash = ?",
        (task_id, file_hash),
    ).fetchone()
    remote = (
        None
        if deleted
        else (c.get("label"), c.get("filename"), c.get("mime_type"), c.get("added_at"))
    )
    current = None if local is None else tuple(local)
    if _same_row(current, remote, 3):
        return SKIPPED
    if _is_dirty(conn, TASK_ATTACHMENT, key):
        _log_conflict(
            conn,
            task_id,
            TASK_ATTACHMENT,
            {"row": current, **c},
            {"row": remote, **c},
            "local_wins",
        )
        return SKIPPED
    if current is not None:
        _preserve_overwrite(
            conn, task_id, TASK_ATTACHMENT, {"row": current, **c}, {"row": remote, **c}
        )
    if deleted:
        conn.execute(
            "DELETE FROM task_attachments WHERE task_id = ? AND hash = ?", (task_id, file_hash)
        )
        return APPLIED
    if not conn.execute("SELECT 1 FROM attachments WHERE hash = ?", (file_hash,)).fetchone():
        return DEFERRED  # the blob is still in flight
    conn.execute(
        "INSERT OR REPLACE INTO task_attachments "
        "(task_id, hash, label, filename, mime_type, added_at) VALUES (?, ?, ?, ?, ?, ?)",
        (task_id, file_hash, *remote),
    )
    return APPLIED


def _pending_move_project(conn: sqlite3.Connection, c: dict, holder: sqlite3.Row) -> str | None:
    """Find a safe destination for an alias whose UUID still holds the old id."""
    source = parse_friendly_id(c["old_id"])
    target = parse_friendly_id(c["new_id"])
    if not source or not target or get_prefix_reservation(conn, source[0]):
        return None
    if "move_project" in c:
        project = c["move_project"]
        if not isinstance(project, str) or not project:
            return None  # an explicitly identified rename waits for rename replay
    else:
        if _get_state(conn, "auto_sync_push_blocked") == "true" or ROWS in blocked_streams(conn):
            return None
        # Legacy aliases carry no operation or project. The task stream has
        # supplied the project, and pending rename records have been replayed.
        project = holder["project"]
    registrations = conn.execute(
        "SELECT name, prefix FROM projects WHERE name = ? OR prefix = ?", (project, target[0])
    )
    if any((row["name"], row["prefix"]) != (project, target[0]) for row in registrations):
        return None
    if conn.execute(
        "SELECT id FROM tasks WHERE id = ? "
        "UNION ALL SELECT old_id FROM task_aliases WHERE old_id = ?",
        (c["new_id"], c["new_id"]),
    ).fetchone():
        return None
    return project


def _apply_alias(
    conn: sqlite3.Connection, c: dict, deleted: bool, move_focus_roots: set[str] | None
) -> str:
    old_id = c["old_id"]
    if not isinstance(old_id, str) or not old_id:
        raise TypeError("alias old_id must be a string")
    local = conn.execute(
        "SELECT new_id, moved_at, session_id FROM task_aliases WHERE old_id = ?", (old_id,)
    ).fetchone()
    move_project = None
    if deleted:
        remote = None
    else:
        advertised_id = c["new_id"]
        if not isinstance(advertised_id, str) or not advertised_id:
            raise TypeError("alias new_id must be a string")
        task_uuid = c.get("new_task_uuid")
        holder = conn.execute("SELECT uuid, project FROM tasks WHERE id = ?", (old_id,)).fetchone()
        if holder and (not task_uuid or holder["uuid"] != task_uuid):
            _log_conflict(conn, old_id, ALIAS, dict(holder), c, "alias_source_occupied")
            return SKIPPED
        new_id = _task_id(conn, task_uuid) if task_uuid else advertised_id
        if new_id is None:
            return _missing_task(conn, task_uuid)
        if new_id == old_id:
            if advertised_id == old_id:
                return SKIPPED
            # Retry after the content page so a project rename record has a
            # chance to re-key the task before processing an ordinary move.
            if holder is None or move_focus_roots is None:
                return DEFERRED
            move_project = _pending_move_project(conn, c, holder)
            if move_project is None:
                return DEFERRED
            new_id = advertised_id
        remote = (new_id, c.get("moved_at"), c.get("session_id"))
    current = None if local is None else tuple(local)
    unchanged = _same_row(current, remote, 1)
    if unchanged and move_project is None:
        return SKIPPED
    if _is_dirty(conn, ALIAS, old_id):
        _log_conflict(
            conn, old_id, ALIAS, {"row": current, **c}, {"row": remote, **c}, "local_wins"
        )
        return SKIPPED
    if move_project is not None:
        assert move_focus_roots is not None
        move_focus_roots.update(
            row["worktree_root"] for row in list_focus(conn) if row["task_id"] == old_id
        )
        conn.execute("PRAGMA defer_foreign_keys = ON")
        with preserve_task_updated_at(conn):
            rekey_task_ids(conn, [(old_id, new_id)])
            conn.execute("UPDATE tasks SET project = ? WHERE id = ?", (move_project, new_id))
            conn.execute(
                """UPDATE cloud_pending_parents SET parent_id = ?
                   WHERE parent_id = ? AND (parent_uuid IS NULL OR parent_uuid = ?)""",
                (new_id, old_id, task_uuid),
            )
    if current is not None and not unchanged:
        _preserve_overwrite(conn, old_id, ALIAS, {"row": current, **c}, {"row": remote, **c})
    if remote is None:
        conn.execute("DELETE FROM task_aliases WHERE old_id = ?", (old_id,))
    else:
        conn.execute(
            "INSERT OR REPLACE INTO task_aliases (old_id, new_id, moved_at, session_id) "
            "VALUES (?, ?, COALESCE(?, datetime('now')), ?)",
            (old_id, *remote),
        )
    return APPLIED


PROJECT_RENAME_COLUMNS = (
    "sync_id",
    "project",
    "old_name",
    "new_name",
    "old_prefix",
    "new_prefix",
    "max_seq",
    "reserved",
    "renamed_at",
    "reserved_at",
    "session_id",
)


def _apply_project_rename(
    conn: sqlite3.Connection, _sid: str, c: dict, deleted: bool, _db: Path
) -> str:
    """A rename record and its prefix reservation, keyed by sync_id."""
    sync_id = c["sync_id"]
    if not isinstance(sync_id, str) or not sync_id:
        raise TypeError("project rename sync_id must be a string")
    cols = ", ".join(PROJECT_RENAME_COLUMNS)
    local = conn.execute(
        f"SELECT {cols} FROM project_renames WHERE sync_id = ?", (sync_id,)
    ).fetchone()
    current = None if local is None else tuple(local)
    if deleted:
        remote = None
    else:
        for col in ("project", "old_name", "new_name", "old_prefix", "new_prefix", "renamed_at"):
            if not isinstance(c.get(col), str) or not c[col]:
                raise TypeError(f"project rename {col} must be a string")
        for col in ("old_prefix", "new_prefix"):
            if normalize_prefix(c[col]) != c[col]:
                raise ValueError(f"project rename {col} must be lowercase")
        remote = tuple(
            int(c.get(col) or 0) if col in ("max_seq", "reserved") else c.get(col)
            for col in PROJECT_RENAME_COLUMNS
        )
        if int(c.get("max_seq") or 0) > MAX_TASK_SEQUENCE:
            raise ValueError("project rename max_seq is above the supported task sequence")
    times = [PROJECT_RENAME_COLUMNS.index(col) for col in ("renamed_at", "reserved_at")]
    if _same_row(current, remote, *times):
        return SKIPPED
    if _is_dirty(conn, PROJECT_RENAME, sync_id):
        _log_conflict(
            conn,
            sync_id,
            PROJECT_RENAME,
            {"row": current, **c},
            {"row": remote, **c},
            "local_wins",
        )
        return SKIPPED
    if current is not None:
        _preserve_overwrite(
            conn, sync_id, PROJECT_RENAME, {"row": current, **c}, {"row": remote, **c}
        )
    if remote is None:
        conn.execute("DELETE FROM project_renames WHERE sync_id = ?", (sync_id,))
    else:
        placeholders = ", ".join("?" for _ in PROJECT_RENAME_COLUMNS)
        conn.execute(
            f"INSERT OR REPLACE INTO project_renames ({cols}) VALUES ({placeholders})", remote
        )
    return APPLIED


def _chunk_ids(file_hash: str, count: int) -> list[str]:
    return [f"{CHUNK}:{file_hash}:{i}" for i in range(count)]


def _drop_pending_chunks(conn: sqlite3.Connection, file_hash: str) -> None:
    conn.execute(
        "DELETE FROM cloud_pending_content WHERE kind = ? AND source_id LIKE ?",
        (CHUNK, f"{CHUNK}:{file_hash}:%"),
    )


def _apply_attachment(
    conn: sqlite3.Connection, source_id: str, c: dict, deleted: bool, db_path: Path
) -> str:
    file_hash = c.get("hash") or source_id.split(":", 1)[1]
    if not isinstance(file_hash, str) or not _HASH_RE.match(file_hash):
        raise ValueError("attachment hash must be a sha256 hex digest")
    local = conn.execute(
        "SELECT external_path FROM attachments WHERE hash = ?", (file_hash,)
    ).fetchone()
    if deleted:
        _drop_pending_chunks(conn, file_hash)
        if local is None:
            return SKIPPED
        if conn.execute("SELECT 1 FROM task_attachments WHERE hash = ?", (file_hash,)).fetchone():
            return SKIPPED  # still linked here; keep the bytes
        conn.execute("DELETE FROM attachments WHERE hash = ?", (file_hash,))
        if local["external_path"]:
            path = get_files_dir(db_path, create=False) / local["external_path"]
            try:
                path.unlink()
            except OSError:
                pass
        return APPLIED
    if local is not None:
        _drop_pending_chunks(conn, file_hash)
        return SKIPPED

    size = int(c["size"])
    if c.get("machine_local"):
        # The peer kept the bytes on purpose. Record the attachment so its
        # task links apply and it reads as "missing" rather than vanishing.
        conn.execute(
            "INSERT INTO attachments (hash, external_path, size) VALUES (?, ?, ?)",
            (file_hash, file_hash, size),
        )
        return APPLIED

    count = int(c.get("chunks") or 0)
    if count == 0:
        stored = bytes.fromhex(c["data"])
    else:
        ids = _chunk_ids(file_hash, count)
        placeholders = ",".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT source_id, content FROM cloud_pending_content "
            f"WHERE source_id IN ({placeholders})",
            ids,
        ).fetchall()
        if len(rows) < count:
            return DEFERRED
        by_id = {r[0]: json.loads(r[1]) for r in rows}
        stored = b"".join(bytes.fromhex(by_id[i]["data"]) for i in ids)

    compression = c.get("compression") or "none"
    storage = c.get("storage")
    try:
        decoded = _decompress_attachment_content(stored, compression, size)
    except Exception:
        _drop_pending_chunks(conn, file_hash)
        return INVALID
    if hashlib.sha256(decoded).hexdigest() != file_hash:
        _drop_pending_chunks(conn, file_hash)
        return INVALID

    if storage == "inline":
        conn.execute(
            "INSERT INTO attachments (hash, content, size, compression) VALUES (?, ?, ?, ?)",
            (file_hash, stored, size, compression),
        )
    elif storage == "external":
        files_dir = get_files_dir(db_path)
        fd, tmp = tempfile.mkstemp(dir=files_dir, prefix=f"{file_hash}.tmp.")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(decoded)
            os.replace(tmp, files_dir / file_hash)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        conn.execute(
            "INSERT INTO attachments (hash, external_path, size) VALUES (?, ?, ?)",
            (file_hash, file_hash, size),
        )
    else:
        return INVALID
    _drop_pending_chunks(conn, file_hash)
    return APPLIED


def _apply_chunk(conn: sqlite3.Connection, _sid: str, c: dict, deleted: bool, _db: Path) -> str:
    file_hash = c.get("hash")
    if deleted:
        return SKIPPED
    if not isinstance(file_hash, str) or not _HASH_RE.match(file_hash):
        raise ValueError("chunk hash must be a sha256 hex digest")
    if conn.execute("SELECT 1 FROM attachments WHERE hash = ?", (file_hash,)).fetchone():
        return SKIPPED
    return DEFERRED  # held in cloud_pending_content until its manifest assembles


_APPLIERS: dict[str, Callable[[sqlite3.Connection, str, dict, bool, Path], str]] = {
    COMMENT: _apply_comment,
    REF: _apply_ref,
    LINK: _apply_link,
    TASK_ATTACHMENT: _apply_task_attachment,
    PROJECT_RENAME: _apply_project_rename,
    ATTACHMENT: _apply_attachment,
    CHUNK: _apply_chunk,
}


@contextmanager
def applying_remote(conn: sqlite3.Connection):
    """One transaction in which content writes are not journaled for push."""
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT OR IGNORE INTO sync_apply_guard (active) VALUES (1)")
    try:
        yield
        conn.execute("DELETE FROM sync_apply_guard")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def _apply_entries(
    conn: sqlite3.Connection,
    entries: Iterable[Any],
    kinds: tuple[str, ...],
    db_path: Path,
    stats: dict[str, int],
) -> None:
    from bloon.cli.cloud import _replay_project_renames
    from bloon.cli.common import refresh_focus_cache

    replay_renames = False
    roots: set[str] = set()
    with applying_remote(conn):
        for entry in entries:
            kind = getattr(entry, "kind", None)
            if kind not in kinds:
                continue
            source_id = entry.source_id
            content = getattr(entry, "content", None) or "{}"
            deleted = bool(getattr(entry, "is_deleted", False))
            status = apply_entry(conn, kind, source_id, content, deleted, db_path)
            if kind == PROJECT_RENAME and status == APPLIED:
                replay_renames = True
            if status == DEFERRED:
                conn.execute(
                    "INSERT OR REPLACE INTO cloud_pending_content "
                    "(source_id, kind, content, is_deleted, reason) VALUES (?, ?, ?, ?, ?)",
                    (source_id, kind, content, int(deleted), "awaiting dependency"),
                )
            else:
                conn.execute("DELETE FROM cloud_pending_content WHERE source_id = ?", (source_id,))
            stats[status] = stats.get(status, 0) + 1
        if replay_renames:
            roots = _replay_project_renames(conn)
    for root in roots:
        refresh_focus_cache(conn, root)


def retry_pending(conn: sqlite3.Connection, db_path: Path, stats: dict[str, int]) -> None:
    """Re-apply deferred entries whose task, blob or chunks may now be here."""
    from bloon.cli.common import refresh_focus_cache

    roots: set[str] = set()
    with applying_remote(conn):
        rows = conn.execute(
            "SELECT source_id, kind, content, is_deleted FROM cloud_pending_content "
            "WHERE kind != ? ORDER BY rowid",
            (CHUNK,),
        ).fetchall()
        for row in rows:
            status = apply_entry(
                conn, row[1], row[0], row[2], bool(row[3]), db_path, move_focus_roots=roots
            )
            if status != DEFERRED:
                conn.execute("DELETE FROM cloud_pending_content WHERE source_id = ?", (row[0],))
                stats[f"pending_{status}"] = stats.get(f"pending_{status}", 0) + 1
    for root in roots:
        refresh_focus_cache(conn, root)


# ---------------------------------------------------------------------------
# Network helpers
# ---------------------------------------------------------------------------


class _Pacer:
    """Stay inside Valt's token bucket and back off on throttling."""

    def __init__(self, burst: int, interval: float) -> None:
        self.burst = burst
        self.interval = interval
        self.calls = 0

    def call(self, fn: Callable[[], Any]) -> Any:
        if self.calls >= self.burst:
            _sleep(self.interval)
        self.calls += 1
        for attempt in range(MAX_RETRIES):
            try:
                return fn()
            except Exception as exc:
                throttled = "429" in str(exc) or "500" in str(exc)
                if not throttled or attempt == MAX_RETRIES - 1:
                    raise
                _sleep(self.interval * (2 ** (attempt + 1)))
        raise AssertionError("unreachable")


def _pull_page(client: Any, cursor: int, kinds: Iterable[str], limit: int) -> Any:
    return client.sync.pull(cursor=cursor, limit=limit, producers=[PRODUCER], kinds=list(kinds))


def _next_limit(stream: Stream, entries: list[Any], current: int) -> int:
    """Grow an automatic page toward page_limit while entries are small."""
    if not entries:
        return current
    size = sum(len(getattr(e, "content", None) or "") for e in entries)
    average = max(1, size // len(entries))
    return max(stream.auto_page_limit, min(stream.page_limit, AUTO_PAGE_TARGET_BYTES // average))


def pull_stream(
    conn: sqlite3.Connection,
    client: Any,
    stream: Stream,
    db_path: Path,
    stats: dict[str, int],
    *,
    pacer: _Pacer | None = None,
    max_pages: int | None = None,
    limit: int | None = None,
    deadline: float | None = None,
    adaptive: bool = False,
) -> bool:
    """Pull a stream page by page. Returns True when the stream is exhausted.

    With a deadline it stops after the first page that ends past it, so a
    command spends at most the budget plus one page per stream.
    """
    pages = 0
    page_limit = limit or stream.page_limit
    while True:
        cursor = int(_get_state(conn, stream.cursor_key) or "0")

        def fetch(cursor: int = cursor, page_limit: int = page_limit) -> Any:
            return _pull_page(client, cursor, stream.kinds, page_limit)

        page = pacer.call(fetch) if pacer else fetch()
        _apply_entries(conn, page.entries, stream.kinds, db_path, stats)
        next_cursor = int(page.next_cursor)
        if page.has_more and next_cursor <= cursor:
            raise RuntimeError(f"{stream.name} cursor did not advance past {cursor}")
        _set_state(conn, stream.cursor_key, str(next_cursor))
        pages += 1
        if not page.has_more:
            return True
        if max_pages is not None and pages >= max_pages:
            return False
        if deadline is not None and _monotonic() >= deadline:
            return False
        if adaptive:
            page_limit = _next_limit(stream, list(page.entries), page_limit)


def scan_task_tombstones(conn: sqlite3.Connection, client: Any, pacer: _Pacer) -> int:
    """Read-only scan of the task stream from 0, recording deleted task UUIDs.

    A machine that predates content sync advanced its task cursor past old
    tombstones without remembering them. Without this, content pushed for a
    long-deleted task would wait for that task forever.
    """
    cursor = 0
    found = 0
    while True:

        def fetch(cursor: int = cursor) -> Any:
            return _pull_page(client, cursor, [TASK_KIND], 1000)

        page = pacer.call(fetch)
        dead = [e.source_id for e in page.entries if getattr(e, "is_deleted", False)]
        record_task_tombstones(conn, dead)
        found += len(dead)
        conn.commit()
        if not page.has_more or int(page.next_cursor) <= cursor:
            return found
        cursor = int(page.next_cursor)


def manual_pull(
    conn: sqlite3.Connection,
    client: Any,
    db_path: Path,
    *,
    full: bool,
    task_start_cursor: int,
) -> dict[str, int]:
    """Pull every content stream to the end and bootstrap content sync."""
    stats: dict[str, int] = {}
    pacer = _Pacer(PULL_BURST, PULL_INTERVAL)
    if full:
        for stream in STREAMS:
            _set_state(conn, stream.cursor_key, "0")
    if not is_bootstrapped(conn) and not any(
        n for kind, n in backfill_counts(conn).items() if kind != "attachment_bytes"
    ):
        # An empty peer has no history to upload or protect.
        _set_state(conn, "content_backfilled_at", datetime.now().isoformat())
    if not is_bootstrapped(conn) and task_start_cursor > 0:
        stats["task_tombstones_scanned"] = scan_task_tombstones(conn, client, pacer)
    _block_all(conn)
    for stream in STREAMS:
        pull_stream(conn, client, stream, db_path, stats, pacer=pacer)
        _unblock(conn, stream)
    retry_pending(conn, db_path, stats)
    _set_state(conn, "content_bootstrapped", "true")
    conn.execute("DELETE FROM cloud_state WHERE key = ?", (CATCHUP_SINCE_KEY,))
    conn.commit()
    return stats


def automatic_pull(
    conn: sqlite3.Connection,
    client_factory: Callable[[], Any],
    db_path: Path,
    *,
    budget: float = AUTO_PULL_BUDGET_SECONDS,
) -> bool:
    """Catch up within a time budget at a command boundary. True when caught up.

    Each stream's push block is lifted as soon as that stream reaches its end,
    so a machine far behind on attachments still pushes its row changes.
    """
    if not is_bootstrapped(conn):
        return True
    _block_all(conn)
    stats: dict[str, int] = {}
    complete = True
    deadline = _monotonic() + budget
    client = client_factory()
    with client:
        for stream in AUTO_STREAM_ORDER:
            done = pull_stream(
                conn,
                client,
                stream,
                db_path,
                stats,
                limit=stream.auto_page_limit,
                deadline=deadline,
                adaptive=True,
            )
            if done:
                _unblock(conn, stream)
            complete &= done
    retry_pending(conn, db_path, stats)
    if complete:
        conn.execute("DELETE FROM cloud_state WHERE key = ?", (CATCHUP_SINCE_KEY,))
        conn.commit()
    elif _get_state(conn, CATCHUP_SINCE_KEY) is None:
        _set_state(conn, CATCHUP_SINCE_KEY, datetime.now().isoformat())
    return complete


# ---------------------------------------------------------------------------
# Push
# ---------------------------------------------------------------------------


def outbox_count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0]


def _pushable_rows(conn: sqlite3.Connection, limit: int | None = None) -> list[sqlite3.Row]:
    """Outbox rows that cannot overwrite a remote version not yet applied here.

    A row waits while its stream is catching up, and also while a pulled
    entry for the same key is deferred in cloud_pending_content: that remote
    version has been read but not yet weighed against the local change.
    """
    blocked = [k for s in blocked_streams(conn) for k in s.kinds]
    where = f"WHERE kind NOT IN ({','.join('?' for _ in blocked)})" if blocked else ""
    deferred = {
        r[0]
        for r in conn.execute(
            "SELECT source_id FROM cloud_pending_content WHERE kind != ?", (CHUNK,)
        )
    }
    query = f"SELECT seq, kind, key FROM sync_outbox {where} ORDER BY seq"
    out: list[sqlite3.Row] = []
    for row in conn.execute(query, blocked):
        if deferred and source_id_for(row[1], row[2]) in deferred:
            continue
        out.append(row)
        if limit is not None and len(out) >= limit:
            break
    return out


def waiting_for_pull(conn: sqlite3.Connection) -> int:
    """Outbox rows held back until a pull catches up."""
    return outbox_count(conn) - len(_pushable_rows(conn))


def has_pending_auto_push(conn: sqlite3.Connection) -> bool:
    return is_bootstrapped(conn) and bool(_pushable_rows(conn, limit=1))


def large_blobs_waiting(conn: sqlite3.Connection) -> int:
    """Queued attachments too big for automatic push."""
    return conn.execute(
        "SELECT COUNT(*) FROM sync_outbox o JOIN attachments a ON a.hash = o.key "
        "WHERE o.kind = ? AND a.size > ?",
        (ATTACHMENT, AUTO_PUSH_MAX_BLOB_BYTES),
    ).fetchone()[0]


def push_outbox(
    conn: sqlite3.Connection,
    client_factory: Callable[[], Any],
    entry_factory: Callable[..., Any],
    db_path: Path,
    *,
    auto: bool,
    progress: Callable[[str], None] | None = None,
) -> dict[str, int]:
    """Push outbox rows, clearing each only once all its entries landed.

    The client is opened only when there is something to send, so an outbox
    holding nothing pushable makes no network request.
    """
    rows = _pushable_rows(conn)
    stats = {
        "entries": 0,
        "created": 0,
        "updated": 0,
        "skipped": 0,
        "deleted": 0,
        "unpushable": 0,
        "deferred_large": 0,
        "waiting_for_pull": outbox_count(conn) - len(rows),
    }
    if not rows:
        return stats
    if auto and len(rows) > AUTO_PUSH_MAX_ENTRIES:
        # Drain oldest first, one bounded batch per command boundary. The
        # outbox holds only changes made on this machine (history uploads go
        # through the explicit backfill), so refusing a larger backlog only
        # wedged push: it could never shrink without a manual push.
        rows = rows[:AUTO_PUSH_MAX_ENTRIES]

    pacer = _Pacer(PUSH_BURST, PUSH_INTERVAL)
    batch: list[tuple[int, dict]] = []
    batch_bytes = 0
    auto_bytes = 0
    remaining: dict[int, int] = {}
    client: Any = None

    def flush() -> None:
        nonlocal batch, batch_bytes, client
        if not batch:
            return
        if client is None:
            client = client_factory()
            client.__enter__()
        objects = [entry_factory(**e) for _, e in batch]
        result = pacer.call(lambda: client.sync.push(entries=objects))
        for field in ("created", "updated", "skipped", "deleted"):
            stats[field] += int(getattr(result, field, 0) or 0)
        stats["entries"] += len(batch)
        done = []
        for seq, _ in batch:
            remaining[seq] -= 1
            if remaining[seq] == 0:
                done.append((seq,))
        conn.executemany("DELETE FROM sync_outbox WHERE seq = ?", done)
        conn.commit()
        if progress:
            progress(f"pushed {stats['entries']} content entries")
        batch = []
        batch_bytes = 0

    try:
        for row in rows:
            seq, kind, key = row[0], row[1], row[2]
            if auto and kind == ATTACHMENT:
                size_row = conn.execute(
                    "SELECT size FROM attachments WHERE hash = ?", (key,)
                ).fetchone()
                size = size_row[0] if size_row else 0
                if size > AUTO_PUSH_MAX_BLOB_BYTES or auto_bytes + size > AUTO_PUSH_MAX_BYTES:
                    stats["deferred_large"] += 1
                    continue
                auto_bytes += size
            entries, _reason = serialize(conn, kind, key, db_path)
            if not entries:
                # Cannot be pushed from here (an external file absent on this
                # machine, a malformed key). Retrying every command would not
                # help, so it leaves the queue and is counted.
                stats["unpushable"] += 1
                conn.execute("DELETE FROM sync_outbox WHERE seq = ?", (seq,))
                conn.commit()
                continue
            remaining[seq] = len(entries)
            for entry in entries:
                entry_bytes = len(entry["content"])
                if batch and (
                    len(batch) >= PUSH_BATCH_ENTRIES or batch_bytes + entry_bytes > PUSH_BATCH_BYTES
                ):
                    flush()
                batch.append((seq, entry))
                batch_bytes += entry_bytes
        flush()
    finally:
        if client is not None:
            client.__exit__(None, None, None)
    return stats


# ---------------------------------------------------------------------------
# Backfill
# ---------------------------------------------------------------------------

_BACKFILL_SQL: dict[str, str] = {
    # Blobs first so peers usually have the bytes before the links arrive.
    ATTACHMENT: "SELECT 'attachment', hash FROM attachments",
    COMMENT: (
        "SELECT 'comment', c.sync_id FROM task_comments c "
        "JOIN tasks t ON t.id = c.task_id WHERE c.sync_id IS NOT NULL"
    ),
    REF: (
        "SELECT 'ref', t.uuid || char(31) || r.ref_type || char(31) || r.ref_value "
        "FROM task_refs r JOIN tasks t ON t.id = r.task_id WHERE t.uuid IS NOT NULL"
    ),
    LINK: (
        "SELECT 'link', s.uuid || char(31) || t.uuid || char(31) || l.link_type "
        "FROM task_links l JOIN tasks s ON s.id = l.source_task_id "
        "JOIN tasks t ON t.id = l.target_task_id "
        "WHERE s.uuid IS NOT NULL AND t.uuid IS NOT NULL"
    ),
    TASK_ATTACHMENT: (
        "SELECT 'task_attachment', t.uuid || char(31) || a.hash "
        "FROM task_attachments a JOIN tasks t ON t.id = a.task_id WHERE t.uuid IS NOT NULL"
    ),
    ALIAS: "SELECT 'alias', old_id FROM task_aliases",
    PROJECT_RENAME: "SELECT 'project_rename', sync_id FROM project_renames",
}


def backfill_counts(conn: sqlite3.Connection) -> dict[str, int]:
    counts = {
        kind: conn.execute(f"SELECT COUNT(*) FROM ({sql})").fetchone()[0]
        for kind, sql in _BACKFILL_SQL.items()
    }
    counts["attachment_bytes"] = conn.execute(
        "SELECT COALESCE(SUM(size), 0) FROM attachments"
    ).fetchone()[0]
    return counts


def enqueue_backfill(conn: sqlite3.Connection, kinds: Iterable[str] | None = None) -> int:
    """Queue every existing content row for push. Idempotent; Valt skips repeats."""
    selected = list(kinds) if kinds else list(_BACKFILL_SQL)
    before = outbox_count(conn)
    for kind in _BACKFILL_SQL:
        if kind in selected:
            conn.execute(f"INSERT OR IGNORE INTO sync_outbox (kind, key) {_BACKFILL_SQL[kind]}")
    conn.commit()
    return outbox_count(conn) - before


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------


def status_rows(
    conn: sqlite3.Connection, format_time: Callable[[str], str] | None = None
) -> list[tuple[str, str]]:
    pending = conn.execute(
        "SELECT kind, COUNT(*) FROM cloud_pending_content GROUP BY kind ORDER BY kind"
    ).fetchall()
    outbox = conn.execute(
        "SELECT kind, COUNT(*) FROM sync_outbox GROUP BY kind ORDER BY kind"
    ).fetchall()

    def summary(rows: list) -> str:
        total = sum(r[1] for r in rows)
        if not total:
            return "0"
        return f"{total} (" + ", ".join(f"{r[0]} {r[1]}" for r in rows) + ")"

    if is_bootstrapped(conn):
        state = "enabled"
        behind = blocked_streams(conn)
        if behind:
            names = " and ".join(STREAM_LABELS[s.name] for s in behind)
            state += f", catching up on {names}"
            since = _get_state(conn, CATCHUP_SINCE_KEY)
            if since:
                state += f" (since {format_time(since) if format_time else since})"
            state += "; their local changes push once it finishes"
    else:
        state = "awaiting 'bloon cloud pull', then 'bloon cloud backfill'"
    cursors = ", ".join(f"{s.name} {_get_state(conn, s.cursor_key) or '0'}" for s in STREAMS)
    large = large_blobs_waiting(conn)
    unpushed = summary(outbox)
    waiting = waiting_for_pull(conn) if is_bootstrapped(conn) else 0
    if waiting:
        unpushed += f"; {waiting} wait for catch-up"
    if large:
        unpushed += f"; {large} large attachment(s) wait for 'bloon cloud push'"
    return [
        ("Content Sync", state),
        ("Content Cursors", cursors),
        ("Pending Content (unpushed)", unpushed),
        ("Deferred Content (pulled)", summary(pending)),
        ("Last Backfill", _get_state(conn, "content_backfilled_at") or "never"),
    ]


def backlog_row(conn: sqlite3.Connection, highest_change_seq: int) -> tuple[str, str, bool]:
    """(label, value, suggest_pull) for the remote status table.

    Valt's change sequence counts every kind and producer, so the gap from a
    stream's cursor is an upper bound on what that stream still has to pull.
    """
    if not is_bootstrapped(conn):
        return ("Content Backlog", "content sync not enabled", False)
    behind = blocked_streams(conn)
    if not behind:
        return ("Content Backlog", "caught up", False)
    gaps = [
        (s, max(0, highest_change_seq - int(_get_state(conn, s.cursor_key) or "0"))) for s in behind
    ]
    text = ", ".join(f"{STREAM_LABELS[s.name]} up to {gap:,} change(s) behind" for s, gap in gaps)
    large = max(gap for _, gap in gaps) > CATCHUP_SUGGEST_PULL_CHANGES
    if large:
        text += "; run 'bloon cloud pull' to finish now"
    return ("Content Backlog", text, large)
