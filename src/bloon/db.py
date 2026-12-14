"""Database layer for bloon task management."""

import logging
import os
import re
import sqlite3
import uuid as uuid_module
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, Protocol, cast

from bloon.identity import CLAIM_FIELDS, claim_values, machine_name
from bloon.ids import normalize_prefix, parse_friendly_id

# Schema version - increment when schema changes
SCHEMA_VERSION = 26

logger = logging.getLogger(__name__)


class UnsupportedSchemaVersionError(RuntimeError):
    """The database's schema version is newer than supported or ambiguous."""


# Attachment storage threshold (512KB)
ATTACHMENT_THRESHOLD = 524288

# Inline attachment compression threshold. Tiny payloads are left raw because
# zstd frame overhead can exceed savings.
ATTACHMENT_COMPRESSION_THRESHOLD = 256
ATTACHMENT_ZSTD_LEVEL = 3
AttachmentCompression = Literal["none", "zstd"]


class _ZstdCompressor(Protocol):
    def compress(self, data: bytes) -> bytes: ...


class _ZstdDecompressor(Protocol):
    def decompress(self, data: bytes, max_output_size: int = 0) -> bytes: ...


class _ZstandardModule(Protocol):
    def ZstdCompressor(self, level: int = 3) -> _ZstdCompressor: ...
    def ZstdDecompressor(self) -> _ZstdDecompressor: ...


# =============================================================================
# Event type constants for unified task_activity table
# =============================================================================

# State events (system-generated)
STATE_EVENT_TYPES = {
    "created",
    "closed",
    "reopened",
    "status_changed",
    "priority_changed",
    "assigned",
    "field_changed",
}

# Task fields whose edits are recorded as field-level history
# (``field_changed`` activity with ``from``/``to`` metadata). Status keeps its
# own ``status_changed`` event, which history readers fold in as field
# ``status``. task_activity is machine-local (sync_registry.py), so this
# history covers edits made on this machine only.
HISTORY_FIELDS = (
    "title",
    "priority",
    "due",
    "defer",
    "owner",
    "tags",
    "blocked_by",
    "parent_id",
    "description",
    "done_when",
    "expectations",
)

# Work events (session-linked) - "note" is a work-log annotation, not task description
WORK_EVENT_TYPES = {"started", "paused", "resumed", "checkpoint", "note"}

# Annotation events
ANNOTATION_EVENT_TYPES = {
    "comment_added",
    "comment_edited",
    "comment_deleted",
    "link_added",
    "link_removed",
    "ref_added",
    "attachment_added",
}

# All known event types
KNOWN_EVENT_TYPES = STATE_EVENT_TYPES | WORK_EVENT_TYPES | ANNOTATION_EVENT_TYPES

_SYNC_GUARD = "NOT EXISTS (SELECT 1 FROM sync_apply_guard)"

# Push selection is `updated_at >= watermark`, so updated_at has to be true for
# every write path, not just the well-behaved ones. It was not: merge_conflicts
# copies a source row's old updated_at verbatim, its status-rollback repair and
# move_task update rows without touching it at all. Those edits would be
# invisible to sync forever. Enforcing the stamp in the database rather than in
# each caller is what lets the dirty-tracking table go away instead of being
# replaced by an equally forgettable bookkeeping call.
#
# The WHEN clause leaves an explicitly-supplied updated_at alone, so a pull can
# still apply the remote row's timestamp. Format matches datetime.now()
# .isoformat() (local, 'T' separator) because these values are compared as
# strings; SQLite's CURRENT_TIMESTAMP would be UTC and space-separated, and
# would sort inconsistently against every other row.
UPDATED_AT_TRIGGER = f"""
CREATE TRIGGER IF NOT EXISTS trg_tasks_updated_at
AFTER UPDATE ON tasks
FOR EACH ROW
WHEN NEW.updated_at IS OLD.updated_at
    AND {_SYNC_GUARD}
BEGIN
    UPDATE tasks
       SET updated_at = strftime('%Y-%m-%dT%H:%M:%f', 'now', 'localtime')
     WHERE id = NEW.id;
END;
"""


@contextmanager
def preserve_task_updated_at(conn: sqlite3.Connection) -> Iterator[None]:
    """Suspend timestamp stamping during a structural rewrite, even with a legacy trigger."""
    # Keep the rewrite and trigger replacement atomic. executescript would
    # commit the caller's transaction, including any active sync guard.
    conn.execute("SAVEPOINT preserve_task_updated_at")
    try:
        conn.execute("DROP TRIGGER IF EXISTS trg_tasks_updated_at")
        yield
        conn.execute(UPDATED_AT_TRIGGER)
    except BaseException:
        conn.execute("ROLLBACK TO preserve_task_updated_at")
        raise
    finally:
        conn.execute("RELEASE preserve_task_updated_at")


def _ensure_updated_at_trigger(conn: sqlite3.Connection) -> None:
    trigger = conn.execute(
        "SELECT sql FROM sqlite_schema WHERE type = 'trigger' AND name = 'trg_tasks_updated_at'"
    ).fetchone()
    if trigger is None:
        conn.execute(UPDATED_AT_TRIGGER)
    elif _SYNC_GUARD.upper() not in " ".join(trigger[0].upper().split()):
        with preserve_task_updated_at(conn):
            pass  # Reinstall the trigger with its guard.


# Content sync change tracking.
#
# Comments, refs, links, aliases and attachments are synced as their own Valt
# kinds. Which rows need pushing is recorded by these triggers in sync_outbox,
# for the same reason the updated_at trigger exists: a dirty mark that every
# write path must remember to set is a dirty mark some path forgets (the
# retired cloud_dirty table had zero writers). The database records it instead.
#
# Each outbox row names a (kind, key). The key is the row's sync identity
# spelled in SQL: a comment's sync_id, a natural key built from task UUIDs for
# refs/links/attachment links (char(31) separated), an alias's old_id, an
# attachment's content hash. Push re-reads the row by key; a missing row is
# pushed as a tombstone.
#
# Rows written while applying a pull are not echoed back: the pull holds a row
# in sync_apply_guard for the duration of its own transaction, so no other
# connection ever observes it.
#
# A re-dirtied key is deleted and re-inserted rather than upserted. That gives
# it a new seq, so a push that selected the old seq and finishes later cannot
# clear the newer change, and it sidesteps the outer statement's conflict
# policy (INSERT OR IGNORE would otherwise silently override the trigger's).
#
# Deletes that happen because the owning task was deleted (FK cascade) are not
# journaled: the task tombstone already removes them on every peer, and
# journaling them would turn one task delete into hundreds of entries.
_US = "char(31)"


def _outbox_stmt(kind: str, key_expr: str) -> str:
    return (
        f"DELETE FROM sync_outbox WHERE kind = '{kind}' AND key = {key_expr};\n"
        f"    INSERT INTO sync_outbox (kind, key) SELECT '{kind}', {key_expr}"
        f" WHERE {key_expr} IS NOT NULL;"
    )


def _task_uuid_sql(id_expr: str) -> str:
    return f"(SELECT uuid FROM tasks WHERE id = {id_expr})"


def _ref_key_sql(row: str) -> str:
    return (
        f"{_task_uuid_sql(row + '.task_id')} || {_US} || {row}.ref_type || {_US} || {row}.ref_value"
    )


def _link_key_sql(row: str) -> str:
    return (
        f"{_task_uuid_sql(row + '.source_task_id')} || {_US} || "
        f"{_task_uuid_sql(row + '.target_task_id')} || {_US} || {row}.link_type"
    )


def _task_attachment_key_sql(row: str) -> str:
    return f"{_task_uuid_sql(row + '.task_id')} || {_US} || {row}.hash"


_RANDOM_UUID_SQL = (
    "lower(hex(randomblob(4))) || '-' || lower(hex(randomblob(2))) || '-4' || "
    "substr(lower(hex(randomblob(2))), 2) || '-' || "
    "substr('89ab', 1 + (abs(random()) % 4), 1) || "
    "substr(lower(hex(randomblob(2))), 2) || '-' || lower(hex(randomblob(6)))"
)

_COMMENT_KEY_SQL = "(SELECT sync_id FROM task_comments WHERE id = NEW.id)"

SYNC_TRIGGERS = f"""
CREATE TRIGGER IF NOT EXISTS trg_sync_comment_insert
AFTER INSERT ON task_comments
FOR EACH ROW
BEGIN
    UPDATE task_comments SET sync_id = {_RANDOM_UUID_SQL}
     WHERE id = NEW.id AND sync_id IS NULL;
    DELETE FROM sync_outbox
     WHERE kind = 'comment' AND key = {_COMMENT_KEY_SQL} AND {_SYNC_GUARD};
    INSERT INTO sync_outbox (kind, key)
    SELECT 'comment', {_COMMENT_KEY_SQL} WHERE {_SYNC_GUARD};
END;

CREATE TRIGGER IF NOT EXISTS trg_sync_comment_update
AFTER UPDATE OF body, updated_at ON task_comments
FOR EACH ROW WHEN {_SYNC_GUARD}
BEGIN
    {_outbox_stmt("comment", "NEW.sync_id")}
END;

CREATE TRIGGER IF NOT EXISTS trg_sync_comment_delete
AFTER DELETE ON task_comments
FOR EACH ROW WHEN {_SYNC_GUARD} AND OLD.sync_id IS NOT NULL
    AND EXISTS (SELECT 1 FROM tasks WHERE id = OLD.task_id)
BEGIN
    {_outbox_stmt("comment", "OLD.sync_id")}
END;

CREATE TRIGGER IF NOT EXISTS trg_sync_ref_insert
AFTER INSERT ON task_refs
FOR EACH ROW WHEN {_SYNC_GUARD}
BEGIN
    {_outbox_stmt("ref", _ref_key_sql("NEW"))}
END;

CREATE TRIGGER IF NOT EXISTS trg_sync_ref_update
AFTER UPDATE OF ref_type, ref_value, label, description ON task_refs
FOR EACH ROW WHEN {_SYNC_GUARD}
BEGIN
    {_outbox_stmt("ref", _ref_key_sql("OLD"))}
    {_outbox_stmt("ref", _ref_key_sql("NEW"))}
END;

CREATE TRIGGER IF NOT EXISTS trg_sync_ref_delete
AFTER DELETE ON task_refs
FOR EACH ROW WHEN {_SYNC_GUARD}
BEGIN
    {_outbox_stmt("ref", _ref_key_sql("OLD"))}
END;

CREATE TRIGGER IF NOT EXISTS trg_sync_link_insert
AFTER INSERT ON task_links
FOR EACH ROW WHEN {_SYNC_GUARD}
BEGIN
    {_outbox_stmt("link", _link_key_sql("NEW"))}
END;

CREATE TRIGGER IF NOT EXISTS trg_sync_link_update
AFTER UPDATE OF link_type ON task_links
FOR EACH ROW WHEN {_SYNC_GUARD} AND OLD.link_type IS NOT NEW.link_type
BEGIN
    {_outbox_stmt("link", _link_key_sql("OLD"))}
    {_outbox_stmt("link", _link_key_sql("NEW"))}
END;

CREATE TRIGGER IF NOT EXISTS trg_sync_link_delete
AFTER DELETE ON task_links
FOR EACH ROW WHEN {_SYNC_GUARD}
BEGIN
    {_outbox_stmt("link", _link_key_sql("OLD"))}
END;

CREATE TRIGGER IF NOT EXISTS trg_sync_task_attachment_insert
AFTER INSERT ON task_attachments
FOR EACH ROW WHEN {_SYNC_GUARD}
BEGIN
    {_outbox_stmt("task_attachment", _task_attachment_key_sql("NEW"))}
END;

CREATE TRIGGER IF NOT EXISTS trg_sync_task_attachment_update
AFTER UPDATE OF hash, label, filename, mime_type ON task_attachments
FOR EACH ROW WHEN {_SYNC_GUARD}
BEGIN
    {_outbox_stmt("task_attachment", _task_attachment_key_sql("OLD"))}
    {_outbox_stmt("task_attachment", _task_attachment_key_sql("NEW"))}
END;

CREATE TRIGGER IF NOT EXISTS trg_sync_task_attachment_delete
AFTER DELETE ON task_attachments
FOR EACH ROW WHEN {_SYNC_GUARD}
BEGIN
    {_outbox_stmt("task_attachment", _task_attachment_key_sql("OLD"))}
END;

CREATE TRIGGER IF NOT EXISTS trg_sync_alias_insert
AFTER INSERT ON task_aliases
FOR EACH ROW WHEN {_SYNC_GUARD}
BEGIN
    {_outbox_stmt("alias", "NEW.old_id")}
END;

CREATE TRIGGER IF NOT EXISTS trg_sync_alias_update
AFTER UPDATE ON task_aliases
FOR EACH ROW WHEN {_SYNC_GUARD}
BEGIN
    {_outbox_stmt("alias", "OLD.old_id")}
    {_outbox_stmt("alias", "NEW.old_id")}
END;

CREATE TRIGGER IF NOT EXISTS trg_sync_alias_delete
AFTER DELETE ON task_aliases
FOR EACH ROW WHEN {_SYNC_GUARD}
BEGIN
    {_outbox_stmt("alias", "OLD.old_id")}
END;

CREATE TRIGGER IF NOT EXISTS trg_sync_project_rename_insert
AFTER INSERT ON project_renames
FOR EACH ROW WHEN {_SYNC_GUARD}
BEGIN
    {_outbox_stmt("project_rename", "NEW.sync_id")}
END;

CREATE TRIGGER IF NOT EXISTS trg_sync_project_rename_update
AFTER UPDATE ON project_renames
FOR EACH ROW WHEN {_SYNC_GUARD}
BEGIN
    {_outbox_stmt("project_rename", "OLD.sync_id")}
    {_outbox_stmt("project_rename", "NEW.sync_id")}
END;

CREATE TRIGGER IF NOT EXISTS trg_sync_project_rename_delete
AFTER DELETE ON project_renames
FOR EACH ROW WHEN {_SYNC_GUARD}
BEGIN
    {_outbox_stmt("project_rename", "OLD.sync_id")}
END;

CREATE TRIGGER IF NOT EXISTS trg_sync_attachment_insert
AFTER INSERT ON attachments
FOR EACH ROW WHEN {_SYNC_GUARD}
BEGIN
    {_outbox_stmt("attachment", "NEW.hash")}
END;

CREATE TRIGGER IF NOT EXISTS trg_sync_attachment_delete
AFTER DELETE ON attachments
FOR EACH ROW WHEN {_SYNC_GUARD}
BEGIN
    {_outbox_stmt("attachment", "OLD.hash")}
END;
"""

# Deterministic identity for comments that predate sync_id. Machines that
# shared one Dropbox database hold the same historical comments under
# unrelated autoincrement ids, so a random id per machine would upload every
# shared comment twice. Deriving the id from (task uuid, created_at, body)
# gives both machines the same key for the same comment. New comments get a
# random UUID instead (gen_comment_sync_id), because two identical comments
# posted in the same second are distinct comments.
_COMMENT_SYNC_NAMESPACE = uuid_module.UUID("6f1c2a52-8d0e-4c49-9a63-2f3c1b7e5d10")


def gen_comment_sync_id() -> str:
    """Generate a globally unique, device-safe sync ID for a new comment."""
    return str(uuid_module.uuid4())


def _historical_comment_sync_id(task_key: str, created_at: object, body: str, ordinal: int) -> str:
    name = "\x1f".join((task_key, str(created_at), body))
    if ordinal:
        name += f"\x1f{ordinal}"
    return str(uuid_module.uuid5(_COMMENT_SYNC_NAMESPACE, name))


def backfill_comment_sync_ids(conn: sqlite3.Connection) -> int:
    """Assign deterministic sync ids to comments that have none. No commit.

    Duplicate (task, created_at, body) triples are numbered in local id
    order, so two machines holding the same duplicated history still agree.
    """
    rows = conn.execute(
        """SELECT c.id, c.task_id, c.created_at, c.body, t.uuid AS task_uuid
             FROM task_comments c LEFT JOIN tasks t ON t.id = c.task_id
            WHERE c.sync_id IS NULL
            ORDER BY c.id"""
    ).fetchall()
    if not rows:
        return 0
    taken = {
        r[0] for r in conn.execute("SELECT sync_id FROM task_comments WHERE sync_id IS NOT NULL")
    }
    updates = []
    for row in rows:
        task_key = row[4] or f"task-id:{row[1]}"
        ordinal = 0
        while True:
            candidate = _historical_comment_sync_id(task_key, row[2], row[3], ordinal)
            if candidate not in taken:
                break
            ordinal += 1
        taken.add(candidate)
        updates.append((candidate, row[0]))
    conn.executemany("UPDATE task_comments SET sync_id = ? WHERE id = ?", updates)
    return len(updates)


def ensure_sync_tracking(conn: sqlite3.Connection) -> None:
    """Standing invariant for content sync, run on every schema check.

    Idempotent and outside the version gate for the same reason as the
    updated_at trigger. Runs after the uuid fill in migrate_db, because
    historical comment ids derive from the owning task's uuid.

    Existing rows are deliberately NOT enqueued: an upgraded machine must not
    auto-push its whole history. That upload is the explicit, paced
    ``bloon cloud backfill``.
    """
    if conn.execute("SELECT 1 FROM task_comments WHERE sync_id IS NULL LIMIT 1").fetchone():
        backfill_comment_sync_ids(conn)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_comments_sync_id ON task_comments(sync_id)")
    # A guard row is only ever held inside one uncommitted transaction. One
    # that is visible here was committed by mistake and would silently stop
    # change tracking, so clear it.
    if conn.execute("SELECT 1 FROM sync_apply_guard LIMIT 1").fetchone():
        conn.execute("DELETE FROM sync_apply_guard")
    conn.executescript(SYNC_TRIGGERS)


SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS projects (
    name TEXT PRIMARY KEY,
    prefix TEXT NOT NULL UNIQUE,
    next_seq INTEGER DEFAULT 1,
    path TEXT,
    has_project_config INTEGER DEFAULT 0,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    uuid TEXT UNIQUE,
    title TEXT NOT NULL,
    project TEXT NOT NULL,
    status TEXT DEFAULT 'open',
    priority INTEGER DEFAULT 2,
    due DATE,
    defer DATE,
    owner TEXT,
    tags TEXT,
    blocked_by TEXT,
    parent_id TEXT,
    description TEXT,
    done_when TEXT,
    session_id TEXT,
    session_source TEXT,
    state_reason TEXT,
    created_in_session TEXT,
    expectations TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    completed_at DATETIME,
    started_at DATETIME,
    claimed_machine TEXT,
    claimed_session TEXT,
    claimed_agent TEXT,
    claimed_at TEXT,
    FOREIGN KEY (parent_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS task_refs (
    task_id TEXT NOT NULL,
    ref_type TEXT NOT NULL,
    ref_value TEXT NOT NULL,
    label TEXT,
    description TEXT,
    PRIMARY KEY (task_id, ref_type, ref_value),
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS task_comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    sync_id TEXT,
    updated_at TEXT,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS task_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    metadata TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS task_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_task_id TEXT NOT NULL,
    target_task_id TEXT NOT NULL,
    link_type TEXT NOT NULL,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (source_task_id) REFERENCES tasks(id) ON DELETE CASCADE,
    FOREIGN KEY (target_task_id) REFERENCES tasks(id) ON DELETE CASCADE,
    UNIQUE(source_task_id, target_task_id, link_type)
);

CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_due ON tasks(due);
CREATE INDEX IF NOT EXISTS idx_tasks_parent ON tasks(parent_id);
CREATE INDEX IF NOT EXISTS idx_tasks_owner ON tasks(owner);
CREATE INDEX IF NOT EXISTS idx_tasks_session ON tasks(session_id);
CREATE INDEX IF NOT EXISTS idx_tasks_session_source ON tasks(session_source);
CREATE INDEX IF NOT EXISTS idx_comments_task ON task_comments(task_id);
CREATE INDEX IF NOT EXISTS idx_events_task ON task_events(task_id);
CREATE INDEX IF NOT EXISTS idx_events_type ON task_events(event_type);
CREATE INDEX IF NOT EXISTS idx_links_source ON task_links(source_task_id);
CREATE INDEX IF NOT EXISTS idx_links_target ON task_links(target_task_id);
CREATE INDEX IF NOT EXISTS idx_links_type ON task_links(link_type);

CREATE TABLE IF NOT EXISTS attachments (
    hash TEXT PRIMARY KEY,
    content BLOB,
    external_path TEXT,
    size INTEGER NOT NULL,
    compression TEXT NOT NULL DEFAULT 'none',
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    CHECK (
        (content IS NOT NULL AND external_path IS NULL)
        OR
        (content IS NULL AND external_path IS NOT NULL)
    ),
    CHECK (compression IN ('none', 'zstd')),
    CHECK (compression = 'none' OR content IS NOT NULL),
    CHECK (size >= 0),
    CHECK (external_path IS NULL OR (
        length(external_path) = 64 AND
        external_path NOT LIKE '%/%' AND
        external_path NOT LIKE '%\\%'
    ))
);

CREATE TABLE IF NOT EXISTS task_attachments (
    task_id TEXT NOT NULL,
    hash TEXT NOT NULL,
    label TEXT,
    filename TEXT,
    mime_type TEXT,
    added_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (task_id, hash),
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
    FOREIGN KEY (hash) REFERENCES attachments(hash)
);

CREATE INDEX IF NOT EXISTS idx_task_attachments_task ON task_attachments(task_id);
CREATE INDEX IF NOT EXISTS idx_task_attachments_hash ON task_attachments(hash);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    task_id TEXT,
    started_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    ended_at DATETIME,
    transcript_path TEXT,
    model TEXT,
    context_used_pct REAL,
    total_cost_usd REAL,
    worktree_root TEXT,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS task_work_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    session_id TEXT,
    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
    event_type TEXT NOT NULL,
    note TEXT,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_sessions_task ON sessions(task_id);
CREATE INDEX IF NOT EXISTS idx_sessions_started ON sessions(started_at);
CREATE INDEX IF NOT EXISTS idx_sessions_ended ON sessions(ended_at);
CREATE INDEX IF NOT EXISTS idx_work_log_task ON task_work_log(task_id);
CREATE INDEX IF NOT EXISTS idx_work_log_session ON task_work_log(session_id);
CREATE INDEX IF NOT EXISTS idx_work_log_event_type ON task_work_log(event_type);

CREATE TABLE IF NOT EXISTS task_activity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    session_id TEXT,
    metadata TEXT,
    note TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_activity_task_time
    ON task_activity(task_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_activity_session_time
    ON task_activity(session_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_activity_type ON task_activity(event_type);

CREATE TABLE IF NOT EXISTS work_queue (
    task_id TEXT PRIMARY KEY,
    position INTEGER NOT NULL,
    added_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    worktree_id TEXT,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_work_queue_position ON work_queue(position);
CREATE INDEX IF NOT EXISTS idx_work_queue_worktree ON work_queue(worktree_id);

CREATE TABLE IF NOT EXISTS focus (
    machine TEXT NOT NULL,
    worktree_root TEXT NOT NULL,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    set_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    session_id TEXT,
    PRIMARY KEY (machine, worktree_root)
);

CREATE INDEX IF NOT EXISTS idx_focus_task ON focus(task_id);

CREATE TABLE IF NOT EXISTS task_aliases (
    old_id TEXT PRIMARY KEY,
    new_id TEXT NOT NULL,
    moved_at TEXT NOT NULL DEFAULT (datetime('now')),
    session_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_task_aliases_new_id ON task_aliases(new_id);

-- One row per project rename. It records the old and new prefix and
-- the highest task number renamed, so `bloon project reserve-alias` can add
-- old-id redirects after the fact. reserved = 1 keeps old_prefix from going to
-- another project; `project` is the renamed project's current name.
CREATE TABLE IF NOT EXISTS project_renames (
    sync_id TEXT PRIMARY KEY,
    project TEXT NOT NULL,
    old_name TEXT NOT NULL,
    new_name TEXT NOT NULL,
    old_prefix TEXT NOT NULL,
    new_prefix TEXT NOT NULL,
    max_seq INTEGER NOT NULL DEFAULT 0,
    reserved INTEGER NOT NULL DEFAULT 0,
    renamed_at TEXT NOT NULL,
    reserved_at TEXT,
    session_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_project_renames_old_prefix ON project_renames(old_prefix);

CREATE UNIQUE INDEX IF NOT EXISTS idx_comments_sync_id ON task_comments(sync_id);

CREATE TABLE IF NOT EXISTS sync_outbox (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    UNIQUE (kind, key)
);

CREATE TABLE IF NOT EXISTS sync_apply_guard (
    active INTEGER PRIMARY KEY
);
"""


def get_default_db_path() -> Path:
    """Get default database path."""
    data_dir = Path.home() / ".local" / "share" / "bloon"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir / "bloon.db"


# Touch-on-commit: ensures file-sync tools detect writes.
# SQLite may reuse free pages without changing file size or mtime,
# causing Maestral/Dropbox to miss the write. Touching the file
# after commit guarantees mtime is updated.
#
# Enabled by default. Disable with BLOON_NO_TOUCH_ON_COMMIT=1
# (e.g., if cloud sync is no longer used or a future SQLite/sync
# change makes this unnecessary).
_TOUCH_ON_COMMIT = os.environ.get("BLOON_NO_TOUCH_ON_COMMIT", "") not in ("1", "true")

# Statuses that release a blocker: a task blocked by another task becomes ready
# only once the blocker reaches one of these. A blocker that is still 'open' OR
# 'in_progress' keeps the dependent task blocked.
TERMINAL_STATUSES = ("done", "archived", "closed")
_TERMINAL_STATUS_SQL = ", ".join(f"'{s}'" for s in TERMINAL_STATUSES)


class _TouchOnCommitConnection(sqlite3.Connection):
    """SQLite connection that touches the DB file after commit."""

    def __init__(self, db_path, *args, **kwargs):
        super().__init__(db_path, *args, **kwargs)
        self._db_path = str(db_path)

    def commit(self):
        super().commit()
        if _TOUCH_ON_COMMIT:
            try:
                os.utime(self._db_path, None)
            except OSError:
                pass


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    """Get database connection with row factory."""
    if db_path is None:
        db_path = get_default_db_path()

    conn = _TouchOnCommitConnection(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")  # 5 second busy timeout
    return conn


def get_focus(conn: sqlite3.Connection, root: Path | str) -> dict | None:
    """Read this host's focus, including unmigrated read-only databases."""
    rows = list_focus(conn, root=root)
    return rows[0] if rows else None


def list_focus(
    conn: sqlite3.Connection, project: str | None = None, *, root: Path | str | None = None
) -> list[dict]:
    """List only this host's focus; remote filesystem paths are not local paths."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(focus)")}
    if not columns:
        return []
    qualified = "machine" in columns
    sql = """SELECT f.worktree_root, f.task_id, f.set_at, f.session_id,
                    t.project, t.title
               FROM focus AS f LEFT JOIN tasks AS t ON t.id = f.task_id"""
    conditions = []
    params = []
    if qualified:
        conditions.append("f.machine = ?")
        params.append(machine_name())
    if project is not None:
        conditions.append("t.project = ?")
        params.append(project)
    if root is not None:
        conditions.append("f.worktree_root = ?")
        params.append(str(root))
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    return [dict(row, machine=machine_name()) for row in conn.execute(sql, params)]


def claim_task(
    conn: sqlite3.Connection,
    task_id: str,
    session_id: str | None = None,
    *,
    takeover: bool = False,
) -> None:
    """Claim atomically in the caller's transaction; same caller is a no-op.

    Foreign claims are preserved unless the caller explicitly requests takeover.
    Claims are advisory attribution, not a lock or heartbeat. Reading a remote
    claim never acquires it, and terminal tasks cannot be claimed by focus.
    """
    task_id = resolve_task_alias(conn, task_id) or task_id
    values = claim_values(session_id)
    conn.execute(
        """UPDATE tasks SET claimed_machine=?, claimed_session=?, claimed_agent=?,
                  claimed_at=?, updated_at=?
             WHERE id=? AND status NOT IN ('done', 'closed', 'archived')
               AND (? OR claimed_machine IS NULL OR claimed_machine = ?)
               AND (claimed_machine IS NOT ? OR claimed_session IS NOT ?
                    OR claimed_agent IS NOT ?)""",
        (
            *values.values(),
            datetime.now().isoformat(),
            task_id,
            takeover,
            values["claimed_machine"],
            values["claimed_machine"],
            values["claimed_session"],
            values["claimed_agent"],
        ),
    )


def set_focus(
    conn: sqlite3.Connection,
    root: Path | str,
    task_id: str,
    session_id: str | None = None,
    *,
    takeover: bool = False,
) -> dict:
    """Set focus in the caller's transaction, using the canonical task ID."""
    claim_task(conn, task_id, session_id, takeover=takeover)
    task = get_task(conn, task_id)
    if task is None:
        raise ValueError(f"Task {task_id} not found")
    conn.execute(
        """INSERT INTO focus (machine, worktree_root, task_id, session_id)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(machine, worktree_root) DO UPDATE SET
             task_id = excluded.task_id,
             session_id = excluded.session_id,
             set_at = CURRENT_TIMESTAMP""",
        (machine_name(), str(root), task["id"], session_id),
    )
    return task


def clear_focus(conn: sqlite3.Connection, root: Path | str) -> None:
    """Clear focus in the caller's transaction."""
    conn.execute(
        "DELETE FROM focus WHERE machine = ? AND worktree_root = ?",
        (machine_name(), str(root)),
    )


def _refresh_focus_roots(conn: sqlite3.Connection, roots: list[str]) -> None:
    """Update derived caches after a task-identity transaction has committed."""
    if not roots:
        return
    from bloon.cli.common import refresh_focus_cache

    for root in set(roots):
        refresh_focus_cache(conn, root)


def init_db(conn: sqlite3.Connection) -> None:
    """Initialize database schema."""
    version_table = conn.execute(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'schema_version'"
    ).fetchone()
    versions = []
    if version_table is not None:
        # Read every row before any mutation: a second row must not hide a newer version.
        versions = [
            row[0] for row in conn.execute("SELECT version FROM schema_version ORDER BY version")
        ]
        if versions and versions[-1] > SCHEMA_VERSION:
            raise UnsupportedSchemaVersionError(
                f"Database schema version {versions[-1]} exceeds this Bloon version's "
                f"supported schema version {SCHEMA_VERSION}. Upgrade Bloon to a "
                "version that supports this database."
            )
        if len(versions) > 1:
            listed = ", ".join(str(version) for version in versions)
            raise UnsupportedSchemaVersionError(
                f"Database schema_version table holds {len(versions)} versions ({listed}); "
                "expected exactly one. Back up the database, then keep only the row for "
                "the version its schema matches."
            )

    if not versions:
        # Fresh database - run full schema
        conn.executescript(SCHEMA)
        conn.executescript(UPDATED_AT_TRIGGER)
        conn.executescript(SYNC_TRIGGERS)
        conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
    else:
        # Existing database - run migrations first, then idempotent schema parts
        migrate_db(conn)
        conn.executescript(SCHEMA)
        # After SCHEMA, which creates any table a very old database lacked:
        # the sync triggers need every content table to exist.
        ensure_sync_tracking(conn)

    conn.commit()


def migrate_db(conn: sqlite3.Connection) -> None:
    """Run any pending migrations."""
    cursor = conn.execute("SELECT version FROM schema_version LIMIT 1")
    row = cursor.fetchone()
    current_version = row["version"] if row else 0

    # Migration to v2: add done_when column
    if current_version < 2:
        # Check if column already exists (in case of partial migration)
        cursor = conn.execute("PRAGMA table_info(tasks)")
        columns = [col["name"] for col in cursor.fetchall()]
        if "done_when" not in columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN done_when TEXT")
        conn.execute("UPDATE schema_version SET version = 2")

    # Migration to v3: add projects table
    if current_version < 3:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS projects (
                name TEXT PRIMARY KEY,
                prefix TEXT NOT NULL UNIQUE,
                next_seq INTEGER DEFAULT 1,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("UPDATE schema_version SET version = 3")

    # Migration to v4: add session_id and session_source columns
    if current_version < 4:
        cursor = conn.execute("PRAGMA table_info(tasks)")
        columns = [col["name"] for col in cursor.fetchall()]
        if "session_id" not in columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN session_id TEXT")
        if "session_source" not in columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN session_source TEXT")
        # Add indexes
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_session ON tasks(session_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_session_source ON tasks(session_source)")
        conn.execute("UPDATE schema_version SET version = 4")

    # Migration to v5: add task_comments, task_events, task_links tables and state_reason column
    if current_version < 5:
        # Add state_reason column to tasks
        cursor = conn.execute("PRAGMA table_info(tasks)")
        columns = [col["name"] for col in cursor.fetchall()]
        if "state_reason" not in columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN state_reason TEXT")

        # Create task_comments table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS task_comments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                body TEXT NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_comments_task ON task_comments(task_id)")

        # Create task_events table (with conditional JSON1 check)
        # Probe for JSON1 extension availability
        has_json1 = False
        try:
            conn.execute("SELECT json_valid('{}')")
            has_json1 = True
        except sqlite3.OperationalError:
            pass

        if has_json1:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS task_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    metadata TEXT CHECK(metadata IS NULL OR json_valid(metadata)),
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
                )
            """)
        else:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS task_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    metadata TEXT,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
                )
            """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_events_task ON task_events(task_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_events_type ON task_events(event_type)")

        # Create task_links table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS task_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_task_id TEXT NOT NULL,
                target_task_id TEXT NOT NULL,
                link_type TEXT NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (source_task_id) REFERENCES tasks(id) ON DELETE CASCADE,
                FOREIGN KEY (target_task_id) REFERENCES tasks(id) ON DELETE CASCADE,
                UNIQUE(source_task_id, target_task_id, link_type)
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_links_source ON task_links(source_task_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_links_target ON task_links(target_task_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_links_type ON task_links(link_type)")

        conn.execute("UPDATE schema_version SET version = 5")

    # Migration to v6: add attachments tables
    if current_version < 6:
        # Create attachments table with CHECK constraints
        conn.execute("""
            CREATE TABLE IF NOT EXISTS attachments (
                hash TEXT PRIMARY KEY,
                content BLOB,
                external_path TEXT,
                size INTEGER NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                CHECK (
                    (content IS NOT NULL AND external_path IS NULL)
                    OR
                    (content IS NULL AND external_path IS NOT NULL)
                ),
                CHECK (size >= 0),
                CHECK (external_path IS NULL OR (
                    length(external_path) = 64 AND
                    external_path NOT LIKE '%/%' AND
                    external_path NOT LIKE '%\\%'
                ))
            )
        """)

        # Create task_attachments junction table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS task_attachments (
                task_id TEXT NOT NULL,
                hash TEXT NOT NULL,
                label TEXT,
                filename TEXT,
                mime_type TEXT,
                added_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (task_id, hash),
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
                FOREIGN KEY (hash) REFERENCES attachments(hash)
            )
        """)

        # Create indexes
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_task_attachments_task ON task_attachments(task_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_task_attachments_hash ON task_attachments(hash)"
        )

        # Create files directory relative to database location
        # Get db_path from connection - need to handle this in the calling code
        # The files directory will be created by get_files_dir() when needed

        conn.execute("UPDATE schema_version SET version = 6")

    # Migration to v7: add description column to task_refs
    if current_version < 7:
        cursor = conn.execute("PRAGMA table_info(task_refs)")
        columns = [col["name"] for col in cursor.fetchall()]
        if "description" not in columns:
            conn.execute("ALTER TABLE task_refs ADD COLUMN description TEXT")
        conn.execute("UPDATE schema_version SET version = 7")

    # Migration to v8: add path and has_project_config to projects
    if current_version < 8:
        cursor = conn.execute("PRAGMA table_info(projects)")
        columns = [col["name"] for col in cursor.fetchall()]
        if "path" not in columns:
            conn.execute("ALTER TABLE projects ADD COLUMN path TEXT")
        if "has_project_config" not in columns:
            conn.execute("ALTER TABLE projects ADD COLUMN has_project_config INTEGER DEFAULT 0")
        conn.execute("UPDATE schema_version SET version = 8")

    # Migration to v9: add sessions and task_work_log tables
    if current_version < 9:
        # Create sessions table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                task_id TEXT,
                started_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                ended_at DATETIME,
                transcript_path TEXT,
                model TEXT,
                context_used_pct REAL,
                total_cost_usd REAL,
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE SET NULL
            )
        """)

        # Create task_work_log table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS task_work_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                session_id TEXT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                event_type TEXT NOT NULL,
                note TEXT,
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
                FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE SET NULL
            )
        """)

        # Create indexes
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_task ON sessions(task_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_started ON sessions(started_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_ended ON sessions(ended_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_work_log_task ON task_work_log(task_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_work_log_session ON task_work_log(session_id)")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_work_log_event_type ON task_work_log(event_type)"
        )

        conn.execute("UPDATE schema_version SET version = 9")

    # Migration to v10: add created_in_session column to tasks
    if current_version < 10:
        cursor = conn.execute("PRAGMA table_info(tasks)")
        columns = [col["name"] for col in cursor.fetchall()]
        if "created_in_session" not in columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN created_in_session TEXT")
        conn.execute("UPDATE schema_version SET version = 10")

    # Migration to v11: unified task_activity table
    if current_version < 11:
        migrate_v10_to_v11(conn)

    # Migration to v12: work_queue table
    if current_version < 12:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS work_queue (
                task_id TEXT PRIMARY KEY,
                position INTEGER NOT NULL,
                added_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_work_queue_position ON work_queue(position)")
        conn.execute("UPDATE schema_version SET version = 12")

    # Migration to v13: rename original_name to filename in task_attachments
    if current_version < 13:
        cursor = conn.execute("PRAGMA table_info(task_attachments)")
        columns = [col["name"] for col in cursor.fetchall()]
        if "original_name" in columns and "filename" not in columns:
            conn.execute("ALTER TABLE task_attachments RENAME COLUMN original_name TO filename")
        conn.execute("UPDATE schema_version SET version = 13")

    # Migration to v14: add expectations column to tasks
    if current_version < 14:
        cursor = conn.execute("PRAGMA table_info(tasks)")
        columns = [col["name"] for col in cursor.fetchall()]
        if "expectations" not in columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN expectations TEXT")
        conn.execute("UPDATE schema_version SET version = 14")

    # Migration to v15: add task_aliases table for move redirects
    if current_version < 15:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS task_aliases (
                old_id TEXT PRIMARY KEY,
                new_id TEXT NOT NULL,
                moved_at TEXT NOT NULL DEFAULT (datetime('now')),
                session_id TEXT
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_task_aliases_new_id ON task_aliases(new_id)")
        conn.execute("UPDATE schema_version SET version = 15")

    # Migration to v16: rename notes column to description
    if current_version < 16:
        if sqlite3.sqlite_version_info < (3, 25, 0):
            raise RuntimeError(
                f"bloon requires SQLite >= 3.25.0 for RENAME COLUMN "
                f"(have {sqlite3.sqlite_version}). Upgrade Python or system SQLite."
            )
        with conn:
            cols = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
            if "notes" in cols and "description" not in cols:
                conn.execute("ALTER TABLE tasks RENAME COLUMN notes TO description")
            conn.execute("UPDATE schema_version SET version = 16")

    # Migration to v17: add worktree_id to work_queue for per-worktree scoping
    if current_version < 17:
        cursor = conn.execute("PRAGMA table_info(work_queue)")
        columns = {row[1] for row in cursor.fetchall()}
        if "worktree_id" not in columns:
            conn.execute("ALTER TABLE work_queue ADD COLUMN worktree_id TEXT")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_work_queue_worktree ON work_queue(worktree_id)"
        )
        conn.execute("UPDATE schema_version SET version = 17")

    if current_version < 18:
        cursor = conn.execute("PRAGMA table_info(tasks)")
        columns = {row[1] for row in cursor.fetchall()}
        if "started_at" not in columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN started_at DATETIME")
        conn.execute("UPDATE schema_version SET version = 18")

    # Migration to v19: add inline attachment compression marker
    if current_version < 19:
        cursor = conn.execute("PRAGMA table_info(attachments)")
        columns = {row[1] for row in cursor.fetchall()}
        if columns and "compression" not in columns:
            conn.execute(
                "ALTER TABLE attachments ADD COLUMN compression TEXT NOT NULL DEFAULT 'none'"
            )
        conn.execute("UPDATE schema_version SET version = 19")

    # Migration to v20: immutable per-task UUID, used as the cloud sync key.
    #
    # Friendly IDs are minted from projects.next_seq under the SQLite writer
    # lock, which is per-file and therefore per-machine. Two machines working
    # offline mint the same friendly ID for unrelated tasks, and Valt upserts
    # by sync key with last-writer-wins, so one silently destroys the other.
    # The UUID is the sync identity; the friendly ID stays a display label.
    if current_version < 20:
        cursor = conn.execute("PRAGMA table_info(tasks)")
        columns = {row[1] for row in cursor.fetchall()}
        if "uuid" not in columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN uuid TEXT")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_uuid ON tasks(uuid)")
        # cloud_dirty is retired. Nothing ever wrote to it: _mark_dirty() had
        # no callers, so push silently skipped closed tasks, pull silently
        # overwrote local edits without logging a conflict, and pull --full
        # deleted local-only tasks its dirty-orphan guard was meant to save.
        # Push selection now derives from updated_at, which the ordinary write
        # path already maintains, so there is no separate call to forget.
        conn.execute("DROP TABLE IF EXISTS cloud_dirty")
        conn.execute("UPDATE schema_version SET version = 20")

    if current_version < 21:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS focus (
                worktree_root TEXT PRIMARY KEY,
                task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                set_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                session_id TEXT
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_focus_task ON focus(task_id)")
        conn.execute("UPDATE schema_version SET version = 21")

    if current_version < 22:
        # A savepoint makes DDL atomic even without an outer transaction, and
        # also nests safely when an earlier migration already started one.
        conn.execute("SAVEPOINT migrate_v22")
        try:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
            for column in CLAIM_FIELDS:
                if column not in columns:
                    conn.execute(f"ALTER TABLE tasks ADD COLUMN {column} TEXT")
            focus_columns = {row[1] for row in conn.execute("PRAGMA table_info(focus)")}
            if focus_columns and "machine" not in focus_columns:
                conn.execute("ALTER TABLE focus RENAME TO focus_legacy")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS focus (
                    machine TEXT NOT NULL,
                    worktree_root TEXT NOT NULL,
                    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                    set_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    session_id TEXT,
                    PRIMARY KEY (machine, worktree_root)
                )
            """)
            # Recover an interrupted migration from the earlier non-atomic build,
            # even if it already created the empty host-qualified focus table.
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='focus_legacy'"
            ).fetchone():
                conn.execute(
                    """INSERT INTO focus (machine, worktree_root, task_id, set_at, session_id)
                       SELECT ?, worktree_root, task_id, set_at, session_id FROM focus_legacy
                       WHERE true ON CONFLICT(machine, worktree_root) DO NOTHING""",
                    (machine_name(),),
                )
                conn.execute("DROP TABLE focus_legacy")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_focus_task ON focus(task_id)")
            conn.execute("UPDATE schema_version SET version = 22")
        except BaseException:
            conn.execute("ROLLBACK TO migrate_v22")
            conn.execute("RELEASE migrate_v22")
            raise
        conn.execute("RELEASE migrate_v22")

    # Migration to v23: content sync identity and change tracking.
    # Self-contained and check-before-alter, so it is safe to renumber and safe
    # to re-run on a database that already has some of it.
    if current_version < 23:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(task_comments)")}
        # No columns means no table yet; SCHEMA creates it with both columns.
        if cols and "sync_id" not in cols:
            conn.execute("ALTER TABLE task_comments ADD COLUMN sync_id TEXT")
        if cols and "updated_at" not in cols:
            conn.execute("ALTER TABLE task_comments ADD COLUMN updated_at TEXT")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS sync_outbox (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                key TEXT NOT NULL,
                UNIQUE (kind, key)
            )"""
        )
        conn.execute("CREATE TABLE IF NOT EXISTS sync_apply_guard (active INTEGER PRIMARY KEY)")
        conn.execute("UPDATE schema_version SET version = 23")

    # Migration to v24: record where each session started, so session start
    # reports only interrupted sessions from the same worktree.
    # Sessions are machine-local, so this never reaches sync. Check-before-alter,
    # so it is safe to renumber.
    if current_version < 24:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(sessions)")}
        if cols and "worktree_root" not in cols:
            conn.execute("ALTER TABLE sessions ADD COLUMN worktree_root TEXT")
        conn.execute("UPDATE schema_version SET version = 24")

    # Migration to v25: project rename records and reserved prefixes.
    # SCHEMA creates the table itself; this only advances the version, after
    # which ensure_sync_tracking adds its sync triggers.
    if current_version < 25:
        conn.execute("UPDATE schema_version SET version = 25")

    if current_version < 26:
        # Pulled structural changes preserve the task timestamp and therefore
        # its existing push eligibility and remote-version ordering.
        conn.execute("DROP TRIGGER IF EXISTS trg_tasks_updated_at")
        conn.execute("UPDATE schema_version SET version = 26")

    # Also outside the gate, and for the same reason as the trigger: a row
    # written by a build that predates the uuid column has no sync identity, so
    # it would be silently invisible to push. Three rows on this machine reached
    # exactly that state. The probe is a cheap LIMIT 1 that finds nothing on the
    # overwhelmingly common path.
    if conn.execute("SELECT 1 FROM tasks WHERE uuid IS NULL OR uuid = '' LIMIT 1").fetchone():
        for row in conn.execute("SELECT id FROM tasks WHERE uuid IS NULL OR uuid = ''").fetchall():
            conn.execute(
                "UPDATE tasks SET uuid = ? WHERE id = ?",
                (str(uuid_module.uuid4()), row[0]),
            )

    # Current-version databases may already have the legacy trigger without
    # its sync guard, or may be missing the trigger entirely.
    _ensure_updated_at_trigger(conn)

    conn.commit()


# =============================================================================
# Migration v10 -> v11: Unified task_activity table
# =============================================================================


def backup_database(db_path: Path, conn: sqlite3.Connection) -> Path:
    """Create timestamped backup before migration using SQLite backup API.

    Uses conn.backup() which is WAL-safe and handles concurrent access correctly.
    Do not use shutil.copy2() as it can produce inconsistent backups if WAL mode
    is enabled or the database is being written to.

    Args:
        db_path: Path to the database file
        conn: Active database connection

    Returns:
        Path to the backup file
    """
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = db_path.parent / f"{db_path.stem}_backup_{timestamp}.db"

    # Use SQLite backup API for consistent, WAL-safe backup
    backup_conn = sqlite3.connect(backup_path)
    try:
        conn.backup(backup_conn)
        logger.info(f"Created backup at {backup_path}")
    finally:
        backup_conn.close()

    return backup_path


def audit_event_types(conn: sqlite3.Connection) -> list[str]:
    """Identify any unknown event types in existing data.

    Run before migration to ensure all event types are accounted for.
    Returns list of unknown types found.
    """
    unknown = []

    # Check task_events table if it exists
    cursor = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='task_events'"
    )
    if cursor.fetchone():
        cursor = conn.execute("SELECT DISTINCT event_type FROM task_events")
        for (event_type,) in cursor:
            if event_type not in KNOWN_EVENT_TYPES:
                logger.warning(f"Unknown event_type in task_events: {event_type}")
                unknown.append(event_type)

    # Check task_work_log table if it exists
    cursor = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='task_work_log'"
    )
    if cursor.fetchone():
        cursor = conn.execute("SELECT DISTINCT event_type FROM task_work_log")
        for (event_type,) in cursor:
            # 'completed' is a known legacy type that maps to 'closed'
            if event_type not in KNOWN_EVENT_TYPES and event_type != "completed":
                logger.warning(f"Unknown event_type in task_work_log: {event_type}")
                unknown.append(event_type)

    return unknown


def migrate_v10_to_v11(conn: sqlite3.Connection) -> None:
    """Create unified task_activity table and migrate data.

    Executes all migration steps within a single transaction.
    Only updates PRAGMA user_version = 11 after all steps succeed.
    """
    # Audit existing event types (warn but proceed)
    unknown = audit_event_types(conn)
    if unknown:
        logger.warning(f"Found {len(unknown)} unknown event types: {unknown}")

    # 1. Create new table
    conn.execute("""
        CREATE TABLE IF NOT EXISTS task_activity (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            session_id TEXT,
            metadata TEXT,
            note TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
            FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE SET NULL
        )
    """)

    # 2. Migrate task_events data (if table exists)
    cursor = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='task_events'"
    )
    if cursor.fetchone():
        conn.execute("""
            INSERT INTO task_activity (task_id, event_type, metadata, created_at)
            SELECT task_id, event_type, metadata, created_at
            FROM task_events
        """)

    # 3. Migrate task_work_log data (if table exists)
    # Map 'completed' -> 'closed' and preserve legacy type in metadata
    # Only deduplicate 'completed' events that have matching 'closed' events
    cursor = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='task_work_log'"
    )
    if cursor.fetchone():
        conn.execute("""
            INSERT INTO task_activity (task_id, event_type, session_id, metadata, note, created_at)
            SELECT
                w.task_id,
                CASE w.event_type WHEN 'completed' THEN 'closed' ELSE w.event_type END,
                w.session_id,
                CASE w.event_type
                    WHEN 'completed' THEN '{"legacy_event_type":"completed"}'
                    ELSE NULL END,
                w.note,
                w.timestamp
            FROM task_work_log w
            WHERE NOT (
                w.event_type = 'completed'
                AND EXISTS (
                    SELECT 1 FROM task_events e
                    WHERE e.task_id = w.task_id
                    AND e.event_type = 'closed'
                    AND ABS(strftime('%s', e.created_at) - strftime('%s', w.timestamp)) < 2
                )
            )
        """)

    # 4. Create indexes (composite for query patterns)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_activity_task_time "
        "ON task_activity(task_id, created_at DESC, id DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_activity_session_time "
        "ON task_activity(session_id, created_at DESC, id DESC)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_activity_type ON task_activity(event_type)")

    # 5. Update schema version
    conn.execute("UPDATE schema_version SET version = 11")


# =============================================================================
# Unified Task Activity API
# =============================================================================


def add_activity(
    conn: sqlite3.Connection,
    task_id: str,
    event_type: str,
    session_id: str | None = None,
    metadata: dict | None = None,
    note: str | None = None,
    allow_unknown: bool = False,
) -> int:
    """Add a task activity entry.

    Args:
        conn: Database connection
        task_id: The task this activity belongs to
        event_type: Type of activity (see KNOWN_EVENT_TYPES)
        session_id: Optional session context
        metadata: Optional structured data (stored as JSON)
        note: Optional user-facing note text
        allow_unknown: If True, warn on unknown types; if False, raise ValueError

    Returns:
        The activity entry ID

    Raises:
        ValueError: If event_type is unknown and allow_unknown=False
    """
    import json as json_module

    if event_type not in KNOWN_EVENT_TYPES:
        if allow_unknown:
            logger.warning(f"Unknown event type: {event_type}")
        else:
            raise ValueError(f"Unknown event type: {event_type}. Use allow_unknown=True to bypass.")

    metadata_json = json_module.dumps(metadata) if metadata else None
    now = datetime.now().isoformat()

    cursor = conn.execute(
        """
        INSERT INTO task_activity (task_id, event_type, session_id, metadata, note, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (task_id, event_type, session_id, metadata_json, note, now),
    )
    # Note: Don't commit here - let caller control transaction
    return cursor.lastrowid


def get_activity(
    conn: sqlite3.Connection,
    task_id: str,
    event_types: list[str] | None = None,
    session_id: str | None = None,
    limit: int = 50,
) -> list[dict]:
    """Get activity entries for a task.

    Args:
        conn: Database connection
        task_id: The task to get activity for
        event_types: Optional filter by event types
        session_id: Optional filter by session
        limit: Max entries to return

    Returns:
        List of activity entries, ordered by created_at DESC, id DESC
    """
    import json as json_module

    conditions = ["task_id = ?"]
    params: list = [task_id]

    if event_types:
        placeholders = ",".join("?" * len(event_types))
        conditions.append(f"event_type IN ({placeholders})")
        params.extend(event_types)

    if session_id:
        conditions.append("session_id = ?")
        params.append(session_id)

    where = " AND ".join(conditions)
    params.append(limit)

    cursor = conn.execute(
        f"""
        SELECT * FROM task_activity
        WHERE {where}
        ORDER BY created_at DESC, id DESC
        LIMIT ?
        """,
        params,
    )

    results = []
    for row in cursor.fetchall():
        activity = dict(row)
        activity["created_at"] = stored_time_to_local(activity["created_at"])
        # Parse metadata JSON if present
        if activity.get("metadata"):
            try:
                activity["metadata"] = json_module.loads(activity["metadata"])
            except json_module.JSONDecodeError:
                pass  # Keep as string if not valid JSON
        results.append(activity)

    return results


def get_field_history(
    conn: sqlite3.Connection,
    task_id: str,
    field: str | None = None,
    limit: int | None = None,
) -> list[dict]:
    """Field-level change history for a task, newest first.

    Folds ``field_changed`` rows and ``status_changed`` rows (as field
    ``status``) into one shape: ``{"event_id", "field", "from", "to",
    "created_at", "source", "session"}``. Recorded on this machine only.
    """
    rows = get_activity(
        conn,
        task_id,
        event_types=["field_changed", "status_changed"],
        limit=1_000_000,
    )
    history = []
    for row in rows:
        meta = row.get("metadata")
        if not isinstance(meta, dict):
            continue
        name = "status" if row["event_type"] == "status_changed" else meta.get("field")
        if not name or (field and name != field):
            continue
        history.append(
            {
                "event_id": row["id"],
                "field": name,
                "from": meta.get("from"),
                "to": meta.get("to"),
                "created_at": row["created_at"],
                "source": meta.get("source"),
                "session": meta.get("session") or row.get("session_id"),
                "reverted_event": meta.get("reverted_event"),
            }
        )
        if limit and len(history) >= limit:
            break
    return history


def get_recent_activity(
    conn: sqlite3.Connection,
    session_id: str | None = None,
    event_types: list[str] | None = None,
    limit: int = 20,
) -> list[dict]:
    """Get recent activity across all tasks.

    Args:
        conn: Database connection
        session_id: Optional filter by session
        event_types: Optional filter by event types
        limit: Max entries to return

    Returns:
        List of activity entries with task info, ordered by created_at DESC, id DESC
    """
    import json as json_module

    conditions = []
    params: list = []

    if session_id:
        conditions.append("a.session_id = ?")
        params.append(session_id)

    if event_types:
        placeholders = ",".join("?" * len(event_types))
        conditions.append(f"a.event_type IN ({placeholders})")
        params.extend(event_types)

    where = " AND ".join(conditions) if conditions else "1=1"
    params.append(limit)

    cursor = conn.execute(
        f"""
        SELECT a.*, t.title as task_title, t.project as task_project
        FROM task_activity a
        JOIN tasks t ON a.task_id = t.id
        WHERE {where}
        ORDER BY a.created_at DESC, a.id DESC
        LIMIT ?
        """,
        params,
    )

    results = []
    for row in cursor.fetchall():
        activity = dict(row)
        activity["created_at"] = stored_time_to_local(activity["created_at"])
        # Parse metadata JSON if present
        if activity.get("metadata"):
            try:
                activity["metadata"] = json_module.loads(activity["metadata"])
            except json_module.JSONDecodeError:
                pass
        results.append(activity)

    return results


# Task CRUD operations


def _insert_task_row(
    conn: sqlite3.Connection,
    id: str,
    title: str,
    project: str,
    status: str = "open",
    priority: int = 2,
    due: str | None = None,
    defer: str | None = None,
    owner: str | None = None,
    tags: str | None = None,
    blocked_by: str | None = None,
    parent_id: str | None = None,
    description: str | None = None,
    done_when: str | None = None,
    session_id: str | None = None,
    session_source: str | None = None,
    created_in_session: str | None = None,
    expectations: dict | None = None,
) -> None:
    """Insert a task row without committing."""
    import json as json_module

    now = datetime.now().isoformat()
    expectations_json = json_module.dumps(expectations) if expectations else None
    started_at = now if status == "in_progress" else None

    # Minted here, inside the caller's BEGIN IMMEDIATE, and never rewritten.
    # This is the identity Valt syncs on; the friendly id is a display label.
    task_uuid = str(uuid_module.uuid4())

    conn.execute(
        """
        INSERT INTO tasks (
            id, uuid, title, project, status, priority, due, defer, owner, tags,
            blocked_by, parent_id, description, done_when, session_id, session_source,
            created_in_session, expectations, created_at, updated_at, started_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            id,
            task_uuid,
            title,
            project,
            status,
            priority,
            due,
            defer,
            owner,
            tags,
            blocked_by,
            parent_id,
            description,
            done_when,
            session_id,
            session_source,
            created_in_session,
            expectations_json,
            now,
            now,
            started_at,
        ),
    )

    if status == "in_progress":
        claim_task(conn, id)


def create_task(
    conn: sqlite3.Connection,
    id: str,
    title: str,
    project: str,
    status: str = "open",
    priority: int = 2,
    due: str | None = None,
    defer: str | None = None,
    owner: str | None = None,
    tags: str | None = None,
    blocked_by: str | None = None,
    parent_id: str | None = None,
    description: str | None = None,
    done_when: str | None = None,
    session_id: str | None = None,
    session_source: str | None = None,
    created_in_session: str | None = None,
    expectations: dict | None = None,
) -> dict:
    """Create a new task with an explicit ID.

    Normal user-facing creation paths should use create_task_with_next_id()
    so friendly-ID allocation and task insertion are serialized together.
    This explicit-ID helper remains for tests, imports, migrations, and repair
    flows that already own identity assignment.
    """
    _insert_task_row(
        conn,
        id=id,
        title=title,
        project=project,
        status=status,
        priority=priority,
        due=due,
        defer=defer,
        owner=owner,
        tags=tags,
        blocked_by=blocked_by,
        parent_id=parent_id,
        description=description,
        done_when=done_when,
        session_id=session_id,
        session_source=session_source,
        created_in_session=created_in_session,
        expectations=expectations,
    )
    conn.commit()

    return get_task(conn, id)


def resolve_task_alias(conn: sqlite3.Connection, task_id: str, max_hops: int = 10) -> str | None:
    """Follow redirects, stopping whenever an exact live task owns the id."""
    current = task_id
    seen = set()
    for _ in range(max_hops):
        cursor = conn.execute(
            """SELECT new_id FROM task_aliases WHERE old_id = ?
               AND NOT EXISTS (SELECT 1 FROM tasks WHERE id = ?)""",
            (current, current),
        )
        row = cursor.fetchone()
        if not row:
            return current if current != task_id else None
        if row["new_id"] in seen:
            break
        seen.add(current)
        current = row["new_id"]
    return current if current != task_id else None


def _record_task_alias(conn: sqlite3.Connection, old_id: str, new_id: str) -> None:
    """Redirect ``old_id`` to ``new_id`` and flatten any chain through it. No commit.

    Shared by ``move_task`` and ``rename_project``. Aliases that pointed at
    ``old_id`` are repointed at ``new_id``, so every lookup resolves in one hop.
    """
    conn.execute(
        "INSERT OR REPLACE INTO task_aliases (old_id, new_id, session_id) VALUES (?, ?, ?)",
        (old_id, new_id, os.environ.get("CLAUDE_SESSION_ID")),
    )
    conn.execute("UPDATE task_aliases SET new_id = ? WHERE new_id = ?", (new_id, old_id))


def alias_reason(conn: sqlite3.Connection, old_id: str, new_id: str) -> str:
    """Why ``old_id`` redirects to ``new_id``: "renamed" or "moved".

    A rename keeps the task number and swaps a prefix that a recorded project
    rename gave up; anything else came from ``bloon move``.
    """
    old, new = parse_friendly_id(old_id), parse_friendly_id(new_id)
    if old and new and old[1] == new[1] and old[0] != new[0]:
        row = conn.execute(
            "SELECT 1 FROM project_renames WHERE old_prefix = ? AND max_seq >= ? LIMIT 1",
            (old[0], old[1]),
        ).fetchone()
        if row:
            return "renamed"
    return "moved"


def get_task_aliases(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    """Get all old IDs that redirect to this task."""
    cursor = conn.execute(
        "SELECT old_id, moved_at FROM task_aliases WHERE new_id = ? ORDER BY moved_at",
        (task_id,),
    )
    return [dict(row) for row in cursor.fetchall()]


def get_task(conn: sqlite3.Connection, id: str) -> dict | None:
    """Get a task by ID. Falls back to alias resolution if not found directly."""
    cursor = conn.execute("SELECT * FROM tasks WHERE id = ?", (id,))
    row = cursor.fetchone()
    if row:
        return dict(row)

    # Fallback: check aliases
    resolved_id = resolve_task_alias(conn, id)
    if resolved_id:
        cursor = conn.execute("SELECT * FROM tasks WHERE id = ?", (resolved_id,))
        row = cursor.fetchone()
        if row:
            return dict(row)

    return None


UPDATABLE_COLUMNS = {
    "title",
    "status",
    "priority",
    "due",
    "defer",
    "owner",
    "tags",
    "blocked_by",
    "parent_id",
    "description",
    "done_when",
    "session_id",
    "session_source",
    "state_reason",
    "expectations",
    "completed_at",
    "started_at",
    "updated_at",
}


def update_task(
    conn: sqlite3.Connection,
    id: str,
    *,
    commit: bool = True,
    history_meta: dict | None = None,
    **fields,
) -> dict | None:
    """Update task fields.

    Every changed field in ``HISTORY_FIELDS`` is recorded as a
    ``field_changed`` activity row holding its before and after values, so
    any write through this function can be inspected with ``bloon history``
    and undone with ``bloon revert``. ``history_meta`` is merged into each
    of those rows (for example ``{"source": "revert"}``).

    Concurrency contract: atomic status transition logging is guaranteed when
    update_task() owns the transaction (the common case). Callers that wrap
    this function in an outer transaction must ensure that transaction has
    already acquired a write lock (BEGIN IMMEDIATE) before invoking status
    changes, otherwise the stale-read audit race is not fully prevented.
    """
    # Resolve alias if the ID has been moved
    resolved = resolve_task_alias(conn, id)
    if resolved:
        id = resolved

    if not fields:
        return get_task(conn, id)

    # Validate field names against allowlist
    unknown = set(fields.keys()) - UPDATABLE_COLUMNS
    if unknown:
        raise ValueError(f"Unknown task fields: {unknown}")

    # Always update updated_at
    now = datetime.now().isoformat()
    fields["updated_at"] = now

    # Auto-set timestamps on status transitions
    new_status = fields.get("status")
    if new_status == "done":
        fields["completed_at"] = now
    elif new_status == "in_progress":
        # Queue for SQL-conditional assignment (race-safe: only sets if currently NULL)
        fields["started_at"] = now

    # For status transitions, use a write-serializing transaction so that the
    # SELECT and UPDATE/add_activity are atomic under concurrent writers.
    # BEGIN IMMEDIATE acquires a write lock before the SELECT, preventing two
    # agents from both reading the same old_status and both emitting the same
    # audit event.
    history_fields = [f for f in HISTORY_FIELDS if f in fields]

    _started_tx = False
    if (new_status or history_fields) and not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
        _started_tx = True

    try:
        # Fetch current status for audit comparison (inside write-locked transaction)
        old_status = None
        if new_status:
            cursor = conn.execute("SELECT status FROM tasks WHERE id = ?", (id,))
            row = cursor.fetchone()
            old_status = row["status"] if row else None

        old_values: dict = {}
        if history_fields:
            cols = ", ".join(history_fields)
            row = conn.execute(f"SELECT {cols} FROM tasks WHERE id = ?", (id,)).fetchone()
            old_values = dict(row) if row else {}

        if new_status == "in_progress" and old_status != "in_progress":
            fields.update(claim_values())
        elif new_status in ("open", *TERMINAL_STATUSES):
            fields.update(dict.fromkeys(CLAIM_FIELDS))

        # Build SET clause; started_at uses SQL CASE to avoid read-then-write race
        set_parts = []
        set_values = []
        for k, v in fields.items():
            if k == "started_at":
                set_parts.append(
                    "started_at = CASE WHEN started_at IS NULL THEN ? ELSE started_at END"
                )
                set_values.append(v)
            else:
                set_parts.append(f"{k} = ?")
                set_values.append(v)

        set_clause = ", ".join(set_parts)
        values = set_values + [id]

        conn.execute(f"UPDATE tasks SET {set_clause} WHERE id = ?", values)

        # A resolved completion releases outgoing dependents while preserving the
        # historical association as a related link.  Require an explicit reason
        # so status-only edits and non-resolved closures do not rewrite edges.
        if (
            new_status == "done"
            and old_status != "done"
            and fields.get("state_reason") == "completed"
        ):
            convert_completed_blockers(conn, id)

        # Log actual status transitions only (skip re-saves of the same status)
        if new_status and old_status is not None and new_status != old_status:
            add_activity(
                conn,
                task_id=id,
                event_type="status_changed",
                metadata={"from": old_status, "to": new_status, **(history_meta or {})},
            )

        if old_values:
            for name in history_fields:
                before = old_values.get(name)
                after = fields[name]
                if before == after or (before in (None, "") and after in (None, "")):
                    continue
                add_activity(
                    conn,
                    task_id=id,
                    event_type="field_changed",
                    metadata={"field": name, "from": before, "to": after, **(history_meta or {})},
                )

        if commit:
            conn.commit()
    except Exception:
        if _started_tx:
            conn.rollback()
        raise

    return get_task(conn, id)


def _cloud_delete_journal_available(conn: sqlite3.Connection) -> bool:
    """Whether this database already has a compatible Valt delete journal."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(cloud_deletes)")}
    if not columns:
        return False
    if "task_uuid" not in columns:
        raise RuntimeError(
            "cloud delete journal requires migration; run "
            "'bloon cloud status' before deleting tasks"
        )
    return True


def list_descendants(conn: sqlite3.Connection, id: str) -> list[sqlite3.Row]:
    """Return every descendant of a task (children, grandchildren, ...).

    Excludes the task itself. Cycle-safe: UNION deduplicates, so a
    pre-existing parent cycle terminates.
    """
    return conn.execute(
        """WITH RECURSIVE tree(id) AS (
               SELECT id FROM tasks WHERE parent_id = ?
               UNION
               SELECT tasks.id FROM tasks JOIN tree ON tasks.parent_id = tree.id
           )
           SELECT tasks.* FROM tasks JOIN tree USING (id)
           WHERE tasks.id != ?
           ORDER BY tasks.id""",
        (id, id),
    ).fetchall()


def delete_task(conn: sqlite3.Connection, id: str) -> bool:
    """Atomically delete a task tree and journal tombstones when configured."""
    started_transaction = False
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
        started_transaction = True

    try:
        journal_enabled = _cloud_delete_journal_available(conn)
        rows = conn.execute(
            # UNION (not UNION ALL) deduplicates rows, so a pre-existing
            # parent cycle terminates instead of looping forever while this
            # holds the write lock.
            """WITH RECURSIVE deleted_tree(id) AS (
                   SELECT id FROM tasks WHERE id = ?
                   UNION
                   SELECT tasks.id
                     FROM tasks
                     JOIN deleted_tree ON tasks.parent_id = deleted_tree.id
               )
               SELECT tasks.* FROM tasks JOIN deleted_tree USING (id)""",
            (id,),
        ).fetchall()
        if not rows:
            if started_transaction:
                conn.rollback()
            return False

        deleted_ids = {row["id"] for row in rows}
        affected_roots = [
            row["worktree_root"] for row in list_focus(conn) if row["task_id"] in deleted_ids
        ]

        if journal_enabled:
            for row in rows:
                if row["uuid"]:
                    conn.execute(
                        """INSERT OR REPLACE INTO cloud_deletes
                               (task_uuid, task_id, snapshot)
                           VALUES (?, ?, NULL)""",
                        (row["uuid"], row["id"]),
                    )
        # Some identity rewrite paths temporarily disable foreign keys.
        # Clear focus explicitly so deletion is correct even on such a connection.
        for deleted_id in deleted_ids:
            conn.execute("DELETE FROM focus WHERE task_id = ?", (deleted_id,))
        cursor = conn.execute("DELETE FROM tasks WHERE id = ?", (id,))
        conn.commit()
        _refresh_focus_roots(conn, affected_roots)
        return cursor.rowcount > 0
    except Exception:
        if started_transaction:
            conn.rollback()
        raise


def get_expectations(conn: sqlite3.Connection, task_id: str) -> dict | None:
    """Get expectations for a task.

    Returns dict like {"needs_linear": True, "needs_pr": True} or None.
    """
    import json as json_module

    cursor = conn.execute("SELECT expectations FROM tasks WHERE id = ?", (task_id,))
    row = cursor.fetchone()
    if not row or not row["expectations"]:
        return None

    try:
        return json_module.loads(row["expectations"])
    except json_module.JSONDecodeError:
        return None


def set_expectations(conn: sqlite3.Connection, task_id: str, expectations: dict | None) -> None:
    """Set expectations for a task.

    Args:
        conn: Database connection
        task_id: Task ID
        expectations: Dict like {"needs_linear": True, "needs_pr": True}, or None to clear
    """
    import json as json_module

    expectations_json = json_module.dumps(expectations) if expectations else None
    conn.execute(
        "UPDATE tasks SET expectations = ?, updated_at = ? WHERE id = ?",
        (expectations_json, datetime.now().isoformat(), task_id),
    )
    conn.commit()


# Sort field mappings for list_tasks
SORT_FIELDS = {
    "priority": "priority",
    "created": "created_at",
    "updated": "updated_at",
    "due": "due",
    "title": "title",
    "id": "id",
    "status": (
        "CASE status WHEN 'open' THEN 0 WHEN 'in_progress' THEN 1 "
        "WHEN 'done' THEN 2 WHEN 'archived' THEN 3 ELSE 4 END"
    ),
}

# Sort aliases
SORT_ALIASES = {
    "newest": ("created", "desc"),
    "oldest": ("created", "asc"),
    "recent": ("updated", "desc"),
}


def list_tasks(
    conn: sqlite3.Connection,
    project: str | None = None,
    status: str | None = None,
    owner: str | None = None,
    priority: int | None = None,
    parent_id: str | None = None,
    include_done: bool = False,
    include_archived: bool = False,
    session_id: str | None = None,
    session_source: str | None = None,
    has_attachments: bool = False,
    ref_type: str | None = None,
    no_ref_type: str | None = None,
    tags: list[str] | None = None,
    sort_field: str | None = None,
    sort_direction: str = "asc",
) -> list[dict]:
    """List tasks with optional filters.

    Args:
        sort_field: Field to sort by (priority, created, updated, due, title, id, status)
        sort_direction: 'asc' or 'desc'
        ref_type: Filter to tasks with refs of this type (e.g., 'pr', 'branch')
        no_ref_type: Filter to tasks WITHOUT refs of this type
    """
    conditions = []
    params = []

    if project:
        conditions.append("project = ?")
        params.append(project)

    if status:
        conditions.append("status = ?")
        params.append(status)
    elif not include_done and not include_archived:
        conditions.append("status NOT IN ('done', 'closed', 'archived')")
    elif not include_archived:
        conditions.append("status != 'archived'")

    if owner:
        conditions.append("owner = ?")
        params.append(owner)

    if priority is not None:
        conditions.append("priority = ?")
        params.append(priority)

    if parent_id is not None:
        conditions.append("parent_id = ?")
        params.append(parent_id)

    if session_id:
        conditions.append("session_id = ?")
        params.append(session_id)

    if session_source:
        conditions.append("session_source = ?")
        params.append(session_source)

    if has_attachments:
        conditions.append("id IN (SELECT task_id FROM task_attachments)")

    if ref_type:
        conditions.append("id IN (SELECT task_id FROM task_refs WHERE ref_type = ?)")
        params.append(ref_type)

    if no_ref_type:
        conditions.append("id NOT IN (SELECT task_id FROM task_refs WHERE ref_type = ?)")
        params.append(no_ref_type)

    if tags:
        for tag in tags:
            conditions.append("(',' || tags || ',' LIKE ? ESCAPE '\\')")
            params.append(f"%,{_escape_like(tag)},%")

    where = " AND ".join(conditions) if conditions else "1=1"

    # Build ORDER BY clause
    if sort_field and sort_field in SORT_FIELDS:
        sort_col = SORT_FIELDS[sort_field]
        direction = "DESC" if sort_direction.lower() == "desc" else "ASC"
        # For due date, put nulls last
        if sort_field == "due":
            order_by = f"ORDER BY {sort_col} IS NULL, {sort_col} {direction}"
        else:
            order_by = f"ORDER BY {sort_col} {direction}"
    else:
        # Default sort: priority ASC, due ASC (nulls last), created_at ASC
        order_by = "ORDER BY priority ASC, due IS NULL, due ASC, created_at ASC"

    cursor = conn.execute(
        f"SELECT * FROM tasks WHERE {where} {order_by}",
        params,
    )
    return [dict(row) for row in cursor.fetchall()]


def get_ready_tasks(
    conn: sqlite3.Connection,
    project: str | None = None,
    owner: str | None = None,
    tags: list[str] | None = None,
    due_within_days: int | None = None,
) -> list[dict]:
    """Get tasks ready to work on (unblocked, not deferred, open, leaf tasks)."""
    conditions = [
        "status = 'open'",
        "(blocked_by IS NULL OR blocked_by = '')",
        "(defer IS NULL OR defer <= date('now'))",
    ]
    params = []

    if project:
        conditions.append("project = ?")
        params.append(project)

    if owner:
        conditions.append("owner = ?")
        params.append(owner)

    if tags:
        # Match any of the tags
        tag_conditions = []
        for tag in tags:
            tag_conditions.append("(',' || tags || ',' LIKE ?)")
            params.append(f"%,{tag},%")
        conditions.append(f"({' OR '.join(tag_conditions)})")

    if due_within_days is not None:
        conditions.append("due IS NOT NULL AND due <= date('now', ?)")
        params.append(f"+{due_within_days} days")

    where = " AND ".join(conditions)

    # Get all matching tasks
    cursor = conn.execute(
        f"SELECT * FROM tasks WHERE {where} ORDER BY priority ASC, due ASC, created_at ASC",
        params,
    )
    tasks = [dict(row) for row in cursor.fetchall()]

    # Filter to leaf tasks (no open children)
    task_ids = {t["id"] for t in tasks}
    parent_ids_with_open_children = set()

    for task in tasks:
        if task["parent_id"] and task["parent_id"] in task_ids:
            parent_ids_with_open_children.add(task["parent_id"])

    # Also check for parents with non-terminal children not in current result
    # set. A parent with an in_progress (not just open) child is not a leaf and
    # must not surface as ready.
    cursor = conn.execute(
        "SELECT DISTINCT parent_id FROM tasks "
        f"WHERE parent_id IS NOT NULL AND status NOT IN ({_TERMINAL_STATUS_SQL})"
    )
    for row in cursor.fetchall():
        parent_ids_with_open_children.add(row["parent_id"])

    # Filter out tasks blocked via task_links
    ready_tasks = []
    for t in tasks:
        if t["id"] in parent_ids_with_open_children:
            continue
        if is_blocked_by_task(conn, t["id"]):
            continue
        ready_tasks.append(t)

    return ready_tasks


def get_blocked_tasks(
    conn: sqlite3.Connection,
    project: str | None = None,
) -> list[dict]:
    """Get blocked tasks.

    Includes tasks blocked via:
    1. blocked_by column (freeform strings or legacy task IDs)
    2. task_links table (structured blocks links from open tasks)
    """
    project_filter = "AND t.project = ?" if project else ""
    params: list[str] = [project, project] if project else []

    query = f"""
        SELECT t.* FROM tasks t
        WHERE t.status = 'open'
          AND (t.blocked_by IS NOT NULL AND t.blocked_by != '')
          {project_filter}

        UNION

        SELECT t.* FROM tasks t
        JOIN task_links tl ON tl.target_task_id = t.id
        JOIN tasks blocker ON tl.source_task_id = blocker.id
        WHERE t.status = 'open'
          AND tl.link_type = 'blocks'
          AND blocker.status NOT IN ({_TERMINAL_STATUS_SQL})
          {project_filter}

        ORDER BY priority ASC, due ASC
    """

    cursor = conn.execute(query, params)
    return [dict(row) for row in cursor.fetchall()]


def search_tasks(
    conn: sqlite3.Connection,
    query: str,
    project: str | None = None,
    has_attachments: bool = False,
) -> list[dict]:
    """Search tasks by exact ID, title, description, comments, and refs."""
    conditions = [
        "(id = ? COLLATE NOCASE OR title LIKE ? OR description LIKE ? OR EXISTS "
        "(SELECT 1 FROM task_comments WHERE task_id = tasks.id AND body LIKE ?) "
        "OR EXISTS (SELECT 1 FROM task_refs WHERE task_id = tasks.id "
        "AND (ref_type || ':' || ref_value) LIKE ?))",
    ]
    params = [query, f"%{query}%", f"%{query}%", f"%{query}%", f"%{query}%"]

    if project:
        conditions.append("project = ?")
        params.append(project)

    if has_attachments:
        conditions.append("id IN (SELECT task_id FROM task_attachments)")

    where = " AND ".join(conditions)

    cursor = conn.execute(
        f"SELECT * FROM tasks WHERE {where} "
        "ORDER BY CASE WHEN id = ? COLLATE NOCASE THEN 0 ELSE 1 END, "
        "priority ASC, created_at DESC",
        [*params, query],
    )
    return [dict(row) for row in cursor.fetchall()]


def get_subtasks(conn: sqlite3.Connection, parent_id: str) -> list[dict]:
    """Get subtasks of a parent task."""
    cursor = conn.execute(
        "SELECT * FROM tasks WHERE parent_id = ? ORDER BY priority ASC, created_at ASC",
        (parent_id,),
    )
    return [dict(row) for row in cursor.fetchall()]


def get_tasks_with_children(conn: sqlite3.Connection, task_ids: list[str]) -> set[str]:
    """Return subset of task_ids that have at least one child task."""
    if not task_ids:
        return set()
    placeholders = ",".join("?" for _ in task_ids)
    cursor = conn.execute(
        f"SELECT DISTINCT parent_id FROM tasks WHERE parent_id IN ({placeholders})",
        task_ids,
    )
    return {row[0] for row in cursor.fetchall()}


def get_subtask_progress(
    conn: sqlite3.Connection,
    parent_id: str,
    _visited: set[str] | None = None,
    _cache: dict[str, tuple[int, int]] | None = None,
) -> tuple[int, int]:
    """
    Get recursive subtask progress counts.

    Args:
        conn: Database connection
        parent_id: The parent task ID to count subtasks for
        _visited: Internal set tracking visited IDs to prevent infinite recursion on cycles
        _cache: Internal cache dict for memoization to avoid N+1 query overhead

    Returns:
        Tuple of (done_count, total_count) counting all nested subtasks.
    """
    # Initialize visited set and cache on first call
    if _visited is None:
        _visited = set()
    if _cache is None:
        _cache = {}

    # Cycle guard: if we've already visited this ID, short-circuit
    if parent_id in _visited:
        return 0, 0

    # Memoization: return cached result if available
    if parent_id in _cache:
        return _cache[parent_id]

    # Mark as visited before recursing
    _visited.add(parent_id)

    done = 0
    total = 0

    subtasks = get_subtasks(conn, parent_id)
    for subtask in subtasks:
        total += 1
        if subtask["status"] == "done":
            done += 1
        # Recursively count nested subtasks (passing visited set and cache)
        nested_done, nested_total = get_subtask_progress(conn, subtask["id"], _visited, _cache)
        done += nested_done
        total += nested_total

    # Cache result before returning
    _cache[parent_id] = (done, total)
    return done, total


# Reference CRUD operations


def add_ref(
    conn: sqlite3.Connection,
    task_id: str,
    ref_type: str,
    ref_value: str,
    label: str | None = None,
    description: str | None = None,
) -> None:
    """Add a reference to a task, or update the one already there.

    Re-adding an existing ref only overwrites the label or description the
    caller passes; ``None`` keeps the stored value (an empty string clears
    it). ``INSERT OR REPLACE`` used to wipe both whenever shadow, sync or a
    bare ``bloon ref`` re-added a ref without them.
    """
    conn.execute(
        "INSERT INTO task_refs "
        "(task_id, ref_type, ref_value, label, description) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(task_id, ref_type, ref_value) DO UPDATE SET "
        "label = COALESCE(excluded.label, task_refs.label), "
        "description = COALESCE(excluded.description, task_refs.description)",
        (task_id, ref_type, ref_value, label, description),
    )
    conn.commit()


def remove_ref(
    conn: sqlite3.Connection,
    task_id: str,
    ref_type: str,
    ref_value: str,
) -> bool:
    """Remove a reference from a task."""
    cursor = conn.execute(
        "DELETE FROM task_refs WHERE task_id = ? AND ref_type = ? AND ref_value = ?",
        (task_id, ref_type, ref_value),
    )
    conn.commit()
    return cursor.rowcount > 0


def get_refs(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    """Get all references for a task."""
    cursor = conn.execute(
        "SELECT * FROM task_refs WHERE task_id = ? ORDER BY rowid",
        (task_id,),
    )
    return [dict(row) for row in cursor.fetchall()]


def search_by_ref(
    conn: sqlite3.Connection,
    ref_pattern: str,
    project: str | None = None,
) -> list[dict]:
    """Find tasks by ref pattern (e.g., 'linear:PROJ-9008' or 'linear:PROJ').

    Supports partial matching - 'linear:PROJ' will match 'linear:PROJ-9008'.
    """
    # Build the ref string pattern for LIKE matching
    like_pattern = f"%{ref_pattern}%"

    conditions = [
        "(ref_type || ':' || ref_value) LIKE ?",
    ]
    params = [like_pattern]

    if project:
        conditions.append("t.project = ?")
        params.append(project)

    where = " AND ".join(conditions)

    cursor = conn.execute(
        f"""
        SELECT DISTINCT t.*
        FROM tasks t
        JOIN task_refs r ON t.id = r.task_id
        WHERE {where}
        ORDER BY t.priority ASC, t.created_at DESC
        """,
        params,
    )
    return [dict(row) for row in cursor.fetchall()]


# Project CRUD operations


def create_project(
    conn: sqlite3.Connection,
    name: str,
    prefix: str,
) -> dict:
    """Register a local project, continuing past any imported numeric IDs.

    Raises ValueError for a prefix an earlier rename reserved for another
    project: its old ids redirect there, and new tasks would shadow them.
    """
    prefix = normalize_prefix(prefix)
    reservation = get_prefix_reservation(conn, prefix)
    if reservation and reservation["project"] != name:
        raise ValueError(prefix_unavailable_reason(conn, prefix, for_project=name))
    now = datetime.now().isoformat()
    conn.execute(
        "INSERT INTO projects (name, prefix, next_seq, created_at) VALUES (?, ?, ?, ?)",
        (name, prefix, _max_task_sequence(conn, prefix) + 1, now),
    )
    conn.commit()
    return get_project(conn, name)


def infer_project_prefix(conn: sqlite3.Connection, name: str) -> str | None:
    """Recover a missing local registration from unambiguous numeric task IDs.

    Include completed and archived tasks. Never guess from the project name
    when tasks exist: mixed prefixes or only nonnumeric IDs need --prefix.
    """
    rows = conn.execute("SELECT id FROM tasks WHERE project = ?", (name,)).fetchall()
    if not rows:
        return None
    prefixes = {parsed[0] for row in rows if (parsed := parse_friendly_id(row["id"]))}
    if len(prefixes) != 1:
        raise ValueError(
            f"Cannot infer a unique prefix for project '{name}' from existing task IDs. "
            "Specify --prefix explicitly."
        )
    return prefixes.pop()


# Highest numeric task sequence, for both allocation and sync decoding. Peers
# reject an id above it, so the allocator never mints one. Storing ``seq + 1``
# stays well inside SQLite's signed 64-bit INTEGER.
MAX_TASK_SEQUENCE = 2**62


def check_task_sequence(prefix: str, seq: int) -> None:
    """Refuse to mint an id that no peer would accept."""
    if seq > MAX_TASK_SEQUENCE:
        raise ValueError(
            f"Task IDs for prefix '{prefix}' are exhausted: the highest supported "
            f"ID is {prefix}-{MAX_TASK_SEQUENCE}"
        )


def _max_task_sequence(conn: sqlite3.Connection, prefix: str) -> int:
    """Find the highest wholly numeric suffix, excluding legacy hash IDs."""
    offset = len(prefix) + 2
    row = conn.execute(
        "SELECT MAX(CAST(SUBSTR(id, ?) AS INTEGER)) FROM tasks "
        "WHERE id LIKE ? AND SUBSTR(id, ?) != '' "
        "AND SUBSTR(id, ?) NOT GLOB '*[^0-9]*'",
        (offset, f"{prefix}-%", offset, offset),
    ).fetchone()
    return row[0] or 0


def get_project(conn: sqlite3.Connection, name: str) -> dict | None:
    """Get a project by name."""
    cursor = conn.execute("SELECT * FROM projects WHERE name = ?", (name,))
    row = cursor.fetchone()
    if row is None:
        return None
    return dict(row)


def get_project_by_prefix(conn: sqlite3.Connection, prefix: str) -> dict | None:
    """Get a project by prefix."""
    cursor = conn.execute("SELECT * FROM projects WHERE prefix = ?", (prefix,))
    row = cursor.fetchone()
    if row is None:
        return None
    return dict(row)


def list_projects(conn: sqlite3.Connection) -> list[dict]:
    """List all projects."""
    cursor = conn.execute("SELECT * FROM projects ORDER BY name")
    return [dict(row) for row in cursor.fetchall()]


def update_project_path(
    conn: sqlite3.Connection,
    name: str,
    path: str | None,
    has_project_config: bool = False,
) -> bool:
    """Update the path for a project. Returns True if project was found."""
    cursor = conn.execute(
        "UPDATE projects SET path = ?, has_project_config = ? WHERE name = ?",
        (path, 1 if has_project_config else 0, name),
    )
    conn.commit()
    return cursor.rowcount > 0


def _next_task_sequence(conn: sqlite3.Connection, project_name: str) -> tuple[str, int]:
    project = get_project(conn, project_name)
    if not project:
        raise ValueError(f"Project {project_name} not registered")

    prefix = normalize_prefix(project["prefix"])
    return prefix, max(project["next_seq"], _max_task_sequence(conn, prefix) + 1)


def preview_next_task_ids(conn: sqlite3.Connection, project_name: str, count: int) -> list[str]:
    """Predict task IDs from the current database state without reserving them."""
    prefix, seq = _next_task_sequence(conn, project_name)
    check_task_sequence(prefix, seq + count - 1)
    return [f"{prefix}-{number}" for number in range(seq, seq + count)]


def _allocate_next_task_id(conn: sqlite3.Connection, project_name: str) -> str:
    """Allocate the next friendly task ID without committing.

    Mints ``{prefix}-{seq}`` from the local counter (max of the stored
    ``next_seq`` and the highest existing numeric id, + 1). Cross-machine
    display-id collisions in a Valt-synced fleet are addressed by the canonical
    uuid + hash-placeholder display-id architecture, not here; when a
    collision does occur it is now non-fatal (cloud.py skips-and-records) and
    healed by ``bloon cloud reconcile``.
    """
    prefix, seq = _next_task_sequence(conn, project_name)
    check_task_sequence(prefix, seq)

    # Set counter to seq + 1
    conn.execute(
        "UPDATE projects SET next_seq = ? WHERE name = ?",
        (seq + 1, project_name),
    )

    return f"{prefix}-{seq}"


def get_next_task_id(conn: sqlite3.Connection, project_name: str) -> str:
    """Get and reserve the next task ID for explicit legacy callers.

    New task-creation paths should use create_task_with_next_id() so ID
    allocation and task insertion happen under one serialized transaction.
    This helper still commits the counter reservation for legacy migration and
    repair flows that need an ID before updating existing rows.
    """
    task_id = _allocate_next_task_id(conn, project_name)
    conn.commit()
    return task_id


def _is_task_id_conflict(exc: sqlite3.IntegrityError) -> bool:
    """Return True when a task insert failed because tasks.id collided."""
    primary_key_code = getattr(sqlite3, "SQLITE_CONSTRAINT_PRIMARYKEY", None)
    if primary_key_code is not None and getattr(exc, "sqlite_errorcode", None) == primary_key_code:
        return True

    # Fallback for synthetic test failures and older sqlite3 behavior.
    return "UNIQUE constraint failed: tasks.id" in str(exc)


def create_task_with_next_id(
    conn: sqlite3.Connection,
    title: str,
    project: str,
    status: str = "open",
    priority: int = 2,
    due: str | None = None,
    defer: str | None = None,
    owner: str | None = None,
    tags: str | None = None,
    blocked_by: str | None = None,
    parent_id: str | None = None,
    description: str | None = None,
    done_when: str | None = None,
    session_id: str | None = None,
    session_source: str | None = None,
    created_in_session: str | None = None,
    expectations: dict | None = None,
    max_attempts: int = 100,
) -> dict:
    """Create a task while serializing friendly-ID allocation and insertion.

    The SQLite writer lock prevents two local Bloon processes from reading the
    same next_seq value and inserting duplicate friendly IDs. Conflicting
    candidate IDs are skipped inside the same transaction.
    """
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")

    started_tx = False
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
        started_tx = True

    try:
        last_conflict: sqlite3.IntegrityError | None = None
        for _ in range(max_attempts):
            task_id = _allocate_next_task_id(conn, project)
            try:
                _insert_task_row(
                    conn,
                    id=task_id,
                    title=title,
                    project=project,
                    status=status,
                    priority=priority,
                    due=due,
                    defer=defer,
                    owner=owner,
                    tags=tags,
                    blocked_by=blocked_by,
                    parent_id=parent_id,
                    description=description,
                    done_when=done_when,
                    session_id=session_id,
                    session_source=session_source,
                    created_in_session=created_in_session,
                    expectations=expectations,
                )
            except sqlite3.IntegrityError as exc:
                if not _is_task_id_conflict(exc):
                    raise
                last_conflict = exc
                continue

            if started_tx:
                conn.commit()
            return get_task(conn, task_id)

        raise RuntimeError(
            f"Could not allocate a unique task ID for project {project} "
            f"after {max_attempts} attempts"
        ) from last_conflict
    except Exception:
        if started_tx:
            conn.rollback()
        raise


def get_prefix_reservation(conn: sqlite3.Connection, prefix: str) -> dict | None:
    """The rename record that reserves ``prefix``, or None when it is free.

    A prefix is reserved by ``bloon project rename --reserve-alias`` (or a later
    ``bloon project reserve-alias``): its old ids redirect to the renamed tasks,
    so a new task under that prefix would shadow them.
    """
    row = conn.execute(
        "SELECT * FROM project_renames WHERE old_prefix = ? AND reserved = 1 "
        "ORDER BY renamed_at DESC LIMIT 1",
        (prefix,),
    ).fetchone()
    if not row:
        return None
    record = dict(row)
    source = record["old_name"], prefix
    name, current_prefix = project_rename_routes(get_project_renames(conn))[source]
    return None if prefix == current_prefix else {**record, "project": name}


def prefix_exists(conn: sqlite3.Connection, prefix: str) -> bool:
    """Check if a prefix is in use by a project or reserved by a past rename."""
    cursor = conn.execute("SELECT 1 FROM projects WHERE prefix = ?", (prefix,))
    if cursor.fetchone() is not None:
        return True
    return get_prefix_reservation(conn, prefix) is not None


def prefix_unavailable_reason(
    conn: sqlite3.Connection, prefix: str, *, for_project: str | None = None
) -> str | None:
    """Why ``prefix`` cannot be given to a project, naming who holds it.

    Returns None when it is free. ``for_project`` is the project asking: its
    own reservation (a rename back to a prefix it gave up) does not block it.
    """
    holder = get_project_by_prefix(conn, prefix)
    if holder and holder["name"] != for_project:
        return f"Prefix '{prefix}' already used by project '{holder['name']}'"
    reservation = get_prefix_reservation(conn, prefix)
    if reservation and reservation["project"] != for_project:
        held = reservation["old_name"]
        now = reservation["project"]
        where = f"project '{held}'" if held == now else f"project '{held}' (now '{now}')"
        return (
            f"Prefix '{prefix}' is reserved: {where} used it before changing to "
            f"'{reservation['new_prefix']}', and its old ids ({prefix}-N) still redirect there"
        )
    return None


def count_tasks_for_project(conn: sqlite3.Connection, project: str) -> int:
    """Count all tasks (including done/archived) for a project."""
    cursor = conn.execute("SELECT COUNT(*) FROM tasks WHERE project = ?", (project,))
    return cursor.fetchone()[0]


def delete_project(conn: sqlite3.Connection, name: str) -> bool:
    """Delete a project by name. Returns True if project was deleted."""
    cursor = conn.execute("DELETE FROM projects WHERE name = ?", (name,))
    conn.commit()
    return cursor.rowcount > 0


@dataclass
class ProjectRename:
    """What ``rename_project`` did."""

    old_name: str
    new_name: str
    old_prefix: str
    new_prefix: str
    id_mapping: list[tuple[str, str]] = field(default_factory=list)
    max_seq: int = 0
    reserved: bool = False
    aliases_written: int = 0
    text_rewrites: int = 0
    text_fields: int = 0

    @property
    def prefix_changed(self) -> bool:
        return self.old_prefix != self.new_prefix


def rename_project(
    conn: sqlite3.Connection,
    old_name: str,
    new_name: str,
    new_prefix: str,
    *,
    reserve_alias: bool = False,
    rewrite_text: bool = False,
) -> ProjectRename:
    """Rename a project and/or change its prefix, keeping every task number.

    Every task id moves from ``old_prefix-N`` to ``new_prefix-N`` with all its
    references. ``new_name`` may equal ``old_name`` for a prefix-only change.
    Every call records the rename in ``project_renames`` (old and new prefix,
    highest task number).

    ``reserve_alias`` writes a ``task_aliases`` redirect for every renamed id
    and reserves the old prefix so no other project can take it. Without it the
    old prefix is free and old ids stop resolving. ``rewrite_text`` also
    rewrites old ids written in descriptions, done_when and comment bodies
    (never attachment contents).

    The CLI decides whether a choice is required; this function takes it as
    given.

    Raises:
        ValueError: If old project not found, new name/prefix is taken or
                   reserved, or there would be ID collisions
    """
    new_prefix = normalize_prefix(new_prefix)

    # Get old project
    old_project = get_project(conn, old_name)
    if not old_project:
        raise ValueError(f"Project '{old_name}' not found")

    old_prefix = old_project["prefix"]
    prefix_changed = new_prefix != old_prefix

    # Check if new name already exists (and is different from old)
    if new_name != old_name:
        existing = get_project(conn, new_name)
        if existing:
            raise ValueError(f"Project '{new_name}' already exists")

    # Check if the new prefix is taken or reserved. A project may return to a
    # prefix it reserved itself.
    if prefix_changed:
        reason = prefix_unavailable_reason(conn, new_prefix, for_project=old_name)
        if reason:
            raise ValueError(reason)

    # Get all tasks for this project
    cursor = conn.execute(
        "SELECT id FROM tasks WHERE project = ? ORDER BY created_at",
        (old_name,),
    )
    tasks = [row["id"] for row in cursor.fetchall()]
    affected_roots = [
        row["worktree_root"] for row in list_focus(conn) if row["task_id"] in set(tasks)
    ]

    # Build ID mapping: old_id -> new_id
    # Fail-fast if any task doesn't match expected format
    id_mapping = []
    seqs: list[int] = []
    invalid_tasks = []
    for old_id in tasks:
        # Parse the sequence number from the old ID
        if old_id.startswith(f"{old_prefix}-"):
            try:
                seq = int(old_id[len(old_prefix) + 1 :])
                new_id = f"{new_prefix}-{seq}"
                id_mapping.append((old_id, new_id))
                seqs.append(seq)
            except ValueError:
                # Non-numeric suffix
                invalid_tasks.append((old_id, "non-numeric sequence"))
        else:
            # Task ID doesn't match expected format
            invalid_tasks.append((old_id, "unexpected format"))

    if invalid_tasks:
        # Show up to 5 offending tasks in the error message
        examples = invalid_tasks[:5]
        example_str = ", ".join(f"{tid} ({reason})" for tid, reason in examples)
        if len(invalid_tasks) > 5:
            example_str += f", ... ({len(invalid_tasks) - 5} more)"
        raise ValueError(
            f"Cannot rename project: {len(invalid_tasks)} task(s) have non-standard IDs "
            f"that don't match prefix '{old_prefix}-': {example_str}"
        )

    if prefix_changed:
        # Check for collisions with existing tasks in other projects
        for old_id, new_id in id_mapping:
            cursor = conn.execute("SELECT 1 FROM tasks WHERE id = ?", (new_id,))
            if cursor.fetchone():
                raise ValueError(
                    f"Cannot rename: new ID '{new_id}' would collide with existing task"
                )
    else:
        id_mapping = []  # a name-only rename changes no task ids

    result = ProjectRename(
        old_name=old_name,
        new_name=new_name,
        old_prefix=old_prefix,
        new_prefix=new_prefix,
        id_mapping=id_mapping,
        max_seq=max(seqs, default=0),
        reserved=reserve_alias and prefix_changed,
    )

    # Store prior FK state and disable for migration. SQLite ignores the
    # PRAGMA inside a transaction, so settle any pending write first.
    if conn.in_transaction:
        conn.commit()
    fk_state = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    conn.execute("PRAGMA foreign_keys = OFF")

    try:
        # Begin explicit transaction
        conn.execute("BEGIN IMMEDIATE")

        rekey_task_ids(conn, id_mapping)

        if result.reserved:
            for old_id, new_id in id_mapping:
                _record_task_alias(conn, old_id, new_id)
            result.aliases_written = len(id_mapping)

        if rewrite_text and prefix_changed and seqs:
            result.text_rewrites, result.text_fields = _rewrite_prefix_in_text(
                conn, old_prefix, new_prefix, set(seqs)
            )

        # Update the project name and prefix
        conn.execute(
            "UPDATE projects SET name = ?, prefix = ? WHERE name = ?",
            (new_name, new_prefix, old_name),
        )

        # Update project name in tasks table
        conn.execute(
            "UPDATE tasks SET project = ? WHERE project = ?",
            (new_name, old_name),
        )

        # Earlier rename records follow the project to its new name, and a
        # prefix the project takes back is no longer reserved.
        conn.execute(
            "UPDATE project_renames SET project = ? WHERE project = ?", (new_name, old_name)
        )
        if prefix_changed:
            conn.execute(
                "UPDATE project_renames SET reserved = 0 WHERE old_prefix = ? AND reserved = 1",
                (new_prefix,),
            )
        now = datetime.now().isoformat()
        conn.execute(
            """INSERT INTO project_renames
               (sync_id, project, old_name, new_name, old_prefix, new_prefix, max_seq,
                reserved, renamed_at, reserved_at, session_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                str(uuid_module.uuid4()),
                new_name,
                old_name,
                new_name,
                old_prefix,
                new_prefix,
                result.max_seq,
                int(result.reserved),
                now,
                now if result.reserved else None,
                os.environ.get("CLAUDE_SESSION_ID"),
            ),
        )

        # Re-enable foreign keys before check
        conn.execute(f"PRAGMA foreign_keys = {fk_state}")

        # Run foreign key check to ensure integrity
        fk_violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_violations:
            raise ValueError(
                f"Rename would violate foreign key constraints: {len(fk_violations)} violation(s)"
            )

        # Mapping-driven audit: scan _TASK_ID_COLUMNS for remaining old-prefix IDs
        if prefix_changed:
            leftovers = _audit_old_prefix_refs(conn, old_prefix)
            if leftovers:
                detail = "; ".join(f"{table}.{col}: {count}" for table, col, count in leftovers)
                raise ValueError(
                    f"Rename incomplete: old prefix '{old_prefix}-' still found in: {detail}"
                )

        conn.execute("COMMIT")
        _refresh_focus_roots(conn, affected_roots)

    except Exception:
        # Rollback on any error
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass  # Already rolled back or no transaction
        raise

    finally:
        # Restore FK state
        conn.execute(f"PRAGMA foreign_keys = {fk_state}")

    return result


def get_project_renames(conn: sqlite3.Connection, project: str | None = None) -> list[dict]:
    """Recorded renames, oldest first, optionally for one project (current name)."""
    rows = conn.execute("SELECT * FROM project_renames ORDER BY renamed_at, sync_id")
    records = [dict(row) for row in rows]
    if project is None:
        return records
    routes = project_rename_routes(records)
    return [
        record
        for record in records
        if routes[record["old_name"], record["old_prefix"]][0] == project
    ]


type ProjectRenameRoutes = dict[tuple[str, str], tuple[str, str]]


def project_rename_routes(
    records: list[dict],
) -> ProjectRenameRoutes:
    """Map historical (name, prefix) pairs to their final pair, including mixed rows."""
    routes: ProjectRenameRoutes = {}
    for record in reversed(records):
        source = record["old_name"], record["old_prefix"]
        destination = record["new_name"], record["new_prefix"]
        routes[source] = routes.get(destination, destination)
    # Exact transitions take precedence over combinations caused by pulling
    # the name and the friendly id at different times.
    for record in reversed(records):
        source = record["old_name"], record["old_prefix"]
        destination = record["new_name"], record["new_prefix"]
        final = routes[source]
        for name, prefix in (
            (destination[0], source[1]),
            (source[0], destination[1]),
            (final[0], source[1]),
        ):
            routes.setdefault((name, prefix), final)
    return routes


def reserve_project_aliases(conn: sqlite3.Connection, project: str) -> dict:
    """Apply recorded ``--no-reserve-alias`` renames of ``project`` after the fact.

    For each recorded prefix change that did not reserve, write a redirect from
    ``old_prefix-N`` to the task now holding number N (for every N up to the
    highest number at that rename) and reserve ``old_prefix``. Refuses, with
    nothing changed, if another project has taken one of those prefixes since.

    Returns ``{"prefixes": [...], "aliases_written": n, "already_reserved": [...]}``.
    """
    proj = get_project(conn, project)
    if not proj:
        raise ValueError(f"Project '{project}' not found")
    current = proj["prefix"]
    records = [r for r in get_project_renames(conn, project) if r["old_prefix"] != r["new_prefix"]]
    if not records:
        raise ValueError(f"Project '{project}' has no recorded prefix change to reserve")

    pending = [r for r in records if not r["reserved"] and r["old_prefix"] != current]
    already = sorted({r["old_prefix"] for r in records if r["reserved"]})
    if not pending:
        return {"prefixes": [], "aliases_written": 0, "already_reserved": already}

    for record in pending:
        prefix = record["old_prefix"]
        reason = prefix_unavailable_reason(conn, prefix, for_project=project)
        if reason:
            raise ValueError(f"Cannot reserve '{prefix}': {reason}")
        taken = conn.execute(
            "SELECT DISTINCT project FROM tasks WHERE id LIKE ? ESCAPE '\\' AND project != ?",
            (f"{_escape_like(prefix)}-%", project),
        ).fetchall()
        if taken:
            names = ", ".join(f"'{r[0]}'" for r in taken)
            raise ValueError(
                f"Cannot reserve '{prefix}': project {names} has tasks with ids {prefix}-N"
            )

    written = 0
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        now = datetime.now().isoformat()
        for record in pending:
            prefix = record["old_prefix"]
            for seq in range(1, record["max_seq"] + 1):
                old_id = f"{prefix}-{seq}"
                if conn.execute("SELECT 1 FROM tasks WHERE id = ?", (old_id,)).fetchone():
                    continue
                if conn.execute(
                    "SELECT 1 FROM task_aliases WHERE old_id = ?", (old_id,)
                ).fetchone():
                    continue  # an existing redirect (a move) already answers it
                target = f"{current}-{seq}"
                row = conn.execute("SELECT project FROM tasks WHERE id = ?", (target,)).fetchone()
                if row is None:
                    # Moved out of the project since: follow its move redirect.
                    target = resolve_task_alias(conn, target) or ""
                    if (
                        not target
                        or not conn.execute(
                            "SELECT 1 FROM tasks WHERE id = ?", (target,)
                        ).fetchone()
                    ):
                        continue
                elif row["project"] != project:
                    continue
                _record_task_alias(conn, old_id, target)
                written += 1
            conn.execute(
                "UPDATE project_renames SET reserved = 1, reserved_at = ? WHERE sync_id = ?",
                (now, record["sync_id"]),
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {
        "prefixes": [r["old_prefix"] for r in pending],
        "aliases_written": written,
        "already_reserved": already,
    }


def _rewrite_prefix_in_text(
    conn: sqlite3.Connection, old_prefix: str, new_prefix: str, seqs: set[int]
) -> tuple[int, int]:
    """Rewrite ``old_prefix-N`` tokens in free text for renamed numbers. No commit.

    Covers every task's description and done_when and every comment body, in
    any project, since references cross projects. Attachments are never
    touched. Matching is exact-token (``al-1`` does not match inside ``al-10``)
    and case-insensitive; an upper-case ``AL-1`` becomes ``BE-1``. Returns
    (ids rewritten, fields changed).
    """
    token = re.compile(
        r"(?<![0-9A-Za-z])(" + re.escape(old_prefix) + r")-([0-9]+)(?![0-9A-Za-z])",
        re.IGNORECASE,
    )
    count = 0

    def sub(match: re.Match[str]) -> str:
        nonlocal count
        digits = match.group(2)
        if digits != str(int(digits)) or int(digits) not in seqs:
            return match.group(0)
        count += 1
        prefix = new_prefix.upper() if match.group(1).isupper() else new_prefix
        return f"{prefix}-{digits}"

    like = f"%{_escape_like(old_prefix)}-%"
    fields = 0
    for col in ("description", "done_when"):
        q_col = _quote_ident(col)
        rows = conn.execute(
            f"SELECT id, {q_col} AS val FROM tasks WHERE {q_col} LIKE ? ESCAPE '\\'", (like,)
        ).fetchall()
        for row in rows:
            new_val = token.sub(sub, row["val"])
            if new_val != row["val"]:
                conn.execute(f"UPDATE tasks SET {q_col} = ? WHERE id = ?", (new_val, row["id"]))
                fields += 1
    rows = conn.execute(
        "SELECT id, body FROM task_comments WHERE body LIKE ? ESCAPE '\\'", (like,)
    ).fetchall()
    for row in rows:
        new_val = token.sub(sub, row["body"])
        if new_val != row["body"]:
            conn.execute("UPDATE task_comments SET body = ? WHERE id = ?", (new_val, row["id"]))
            fields += 1
    return count, fields


_TASK_ID_COLUMNS: dict[str, list[str]] = {
    "tasks": ["id", "parent_id"],
    "task_refs": ["task_id"],
    "task_comments": ["task_id"],
    "task_events": ["task_id"],
    "task_activity": ["task_id"],
    "task_links": ["source_task_id", "target_task_id"],
    "task_attachments": ["task_id"],
    "sessions": ["task_id"],
    "task_work_log": ["task_id"],
    "work_queue": ["task_id"],
    "focus": ["task_id"],
    # task_aliases.old_id is intentionally excluded: it's a historical lookup
    # key that must survive renames for backward-compatible resolution.
    "task_aliases": ["new_id"],
}


def _escape_like(value: str, escape: str = "\\") -> str:
    """Escape %, _ and the escape char itself for SQLite LIKE patterns."""
    value = value.replace(escape, escape + escape)
    value = value.replace("%", escape + "%")
    value = value.replace("_", escape + "_")
    return value


def _quote_ident(ident: str) -> str:
    """Safely quote a SQLite identifier (table/column name)."""
    return f'"{ident.replace(chr(34), chr(34) + chr(34))}"'


def _audit_old_prefix_refs(conn: sqlite3.Connection, old_prefix: str) -> list[tuple[str, str, int]]:
    """Scan all mapping-registered task-ID columns for leftover old-prefix refs.

    Returns list of (table, column, count) for any remaining matches.
    Only checks tables that exist (safe for schema migrations).
    """
    escaped = _escape_like(old_prefix)
    pattern = f"{escaped}-%"
    leftovers = []

    # Get existing tables
    existing = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }

    for table, columns in _TASK_ID_COLUMNS.items():
        if table not in existing:
            continue
        q_table = _quote_ident(table)
        for col in columns:
            q_col = _quote_ident(col)
            found = conn.execute(
                f"SELECT 1 FROM {q_table} WHERE {q_col} LIKE ? ESCAPE '\\' LIMIT 1",
                (pattern,),
            ).fetchone()
            if found:
                count = conn.execute(
                    f"SELECT COUNT(*) FROM {q_table} WHERE {q_col} LIKE ? ESCAPE '\\'",
                    (pattern,),
                ).fetchone()[0]
                leftovers.append((table, col, count))

    # Special case: blocked_by is a comma-separated list, not a direct ID column
    if "tasks" in existing:
        found = conn.execute(
            "SELECT 1 FROM tasks WHERE blocked_by LIKE ? ESCAPE '\\' LIMIT 1",
            (f"%{escaped}-%",),
        ).fetchone()
        if found:
            count = conn.execute(
                "SELECT COUNT(*) FROM tasks WHERE blocked_by LIKE ? ESCAPE '\\'",
                (f"%{escaped}-%",),
            ).fetchone()[0]
            leftovers.append(("tasks", "blocked_by", count))

    return leftovers


def _update_task_id_refs(
    conn: sqlite3.Connection,
    old_id: str,
    new_id: str,
    keep: "KeepReferences | None" = None,
) -> None:
    """Update all references to a task ID (internal helper, no commit).

    ``keep`` names references to leave at ``old_id`` (see KeepReferences).
    """
    keep = keep or KeepReferences()
    # Update parent_id references
    conn.execute("UPDATE tasks SET parent_id = ? WHERE parent_id = ?", (new_id, old_id))

    # Update blocked_by references (comma-separated list)
    escaped_old = _escape_like(old_id)
    cursor = conn.execute(
        "SELECT id, blocked_by FROM tasks WHERE blocked_by LIKE ? ESCAPE '\\'",
        (f"%{escaped_old}%",),
    )
    rows = cursor.fetchall()
    for row in rows:
        if row["id"] in keep.blocked_by:
            continue
        blocked_list = row["blocked_by"].split(",")
        updated_list = [new_id if b.strip() == old_id else b for b in blocked_list]
        if updated_list == blocked_list:
            continue  # a LIKE hit on a longer id (pr-10 for pr-1); leave the row unstamped
        conn.execute(
            "UPDATE tasks SET blocked_by = ? WHERE id = ?",
            (",".join(updated_list), row["id"]),
        )

    # Update task_refs
    conn.execute("UPDATE task_refs SET task_id = ? WHERE task_id = ?", (new_id, old_id))

    # Update task_comments
    conn.execute("UPDATE task_comments SET task_id = ? WHERE task_id = ?", (new_id, old_id))

    # Update task_events
    conn.execute("UPDATE task_events SET task_id = ? WHERE task_id = ?", (new_id, old_id))

    # Update task_activity
    conn.execute("UPDATE task_activity SET task_id = ? WHERE task_id = ?", (new_id, old_id))

    # Update task_links (both source and target)
    conn.execute(
        "UPDATE task_links SET source_task_id = ? WHERE source_task_id = ?",
        (new_id, old_id),
    )
    conn.execute(
        "UPDATE task_links SET target_task_id = ? WHERE target_task_id = ?",
        (new_id, old_id),
    )

    # Update task_attachments
    conn.execute("UPDATE task_attachments SET task_id = ? WHERE task_id = ?", (new_id, old_id))

    # Update sessions
    conn.execute("UPDATE sessions SET task_id = ? WHERE task_id = ?", (new_id, old_id))

    # Update task_work_log
    conn.execute("UPDATE task_work_log SET task_id = ? WHERE task_id = ?", (new_id, old_id))

    # Update work_queue
    conn.execute("UPDATE work_queue SET task_id = ? WHERE task_id = ?", (new_id, old_id))

    conn.execute("UPDATE focus SET task_id = ? WHERE task_id = ?", (new_id, old_id))

    # Update task_aliases new_id (where the alias points to).
    # old_id is a historical lookup key and must NOT be updated -- it preserves
    # backward-compatible resolution of stale references.
    conn.execute("UPDATE task_aliases SET new_id = ? WHERE new_id = ?", (new_id, old_id))

    # Update the task itself
    conn.execute("UPDATE tasks SET id = ? WHERE id = ?", (new_id, old_id))


def rekey_task_ids(conn: sqlite3.Connection, id_mapping: list[tuple[str, str]]) -> None:
    """Move IDs and their references in the caller's transaction.

    The caller checks destination collisions under its writer lock and
    arranges for FK constraints to be checked after the full rewrite.
    """
    marker = uuid_module.uuid4().hex
    temporary = [(old, f"__rename_temp__{marker}_{old}", new) for old, new in id_mapping]
    for old, temp, _ in temporary:
        _update_task_id_refs(conn, old, temp)
    for _, temp, new in temporary:
        _update_task_id_refs(conn, temp, new)
        # A live task wins over a historical redirect from its new ID.
        conn.execute("DELETE FROM task_aliases WHERE old_id = ?", (new,))


def get_distinct_projects_from_tasks(conn: sqlite3.Connection) -> list[str]:
    """Get all distinct project names from tasks table."""
    cursor = conn.execute("SELECT DISTINCT project FROM tasks ORDER BY project")
    return [row["project"] for row in cursor.fetchall()]


def update_task_id(conn: sqlite3.Connection, old_id: str, new_id: str) -> None:
    """Update a task ID and its references, preserving foreign-key enforcement."""
    affected_roots = [row["worktree_root"] for row in list_focus(conn) if row["task_id"] == old_id]
    # This public helper already commits its caller's pending writes. Do that
    # before toggling the PRAGMA; SQLite ignores the toggle inside a transaction.
    if conn.in_transaction:
        conn.commit()
    fk_state = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    # SQLite changes this setting only when no transaction is active.
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        _update_task_id_refs(conn, old_id, new_id)
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise ValueError(f"Task ID rewrite violates {len(violations)} foreign key(s)")
        conn.commit()
        _refresh_focus_roots(conn, affected_roots)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute(f"PRAGMA foreign_keys = {fk_state}")


def set_project_next_seq(conn: sqlite3.Connection, project_name: str, next_seq: int) -> None:
    """Set the next_seq value for a project."""
    conn.execute("UPDATE projects SET next_seq = ? WHERE name = ?", (next_seq, project_name))
    conn.commit()


class KeepReferences:
    """References to an old friendly id that a renumber must leave alone.

    ``bloon cloud reconcile`` renumbers the local side of a display-id
    collision. A reference that came from the colliding remote machine means
    the incoming task, which is about to take the old id, so it must keep it.
    Task ids are the ids before the renumber.
    """

    def __init__(
        self,
        blocked_by: frozenset[str] = frozenset(),
        text: frozenset[tuple[str, str]] = frozenset(),
        comments: frozenset[int] = frozenset(),
    ) -> None:
        self.blocked_by = blocked_by  # task ids whose blocked_by keeps old_id
        self.text = text  # (task id, "description" | "done_when")
        self.comments = comments  # task_comments.id values


def task_id_token_pattern(task_id: str) -> re.Pattern[str]:
    """Regex matching ``task_id`` as an exact token in free text.

    The id must be bounded by a non-alphanumeric (or string edge) on BOTH
    sides, so ``pr-1`` matches neither ``pr-10`` nor ``pr-1abc``.
    """
    return re.compile(r"(?<![0-9A-Za-z])" + re.escape(task_id) + r"(?![0-9A-Za-z])")


def _rewrite_freetext_task_id_refs(
    conn: sqlite3.Connection,
    old_id: str,
    new_id: str,
    keep: KeepReferences | None = None,
) -> int:
    """Rewrite exact friendly-id tokens in free text, returning rows changed.

    Covers task descriptions, done_when, and comment bodies. Matching is
    word-boundary aware so ``pr-1`` does not rewrite the ``pr-1`` inside
    ``pr-10`` or a longer token: the match must not be preceded by an
    alphanumeric or followed by a digit. This is the "3,173 comment collisions"
    hazard from the July reconciliation, where structured columns were rewritten
    but free-text references were left pointing at the wrong task.
    """
    keep = keep or KeepReferences()
    # Exact-token match: the id must be bounded by a non-alphanumeric (or string
    # edge) on BOTH sides. A digits-only right boundary would let renumbering
    # te-1 rewrite te-1abc (alpha suffix), corrupting an unrelated token.
    token = task_id_token_pattern(old_id)
    like = f"%{_escape_like(old_id)}%"
    changed = 0

    for col in ("description", "done_when"):
        q_col = _quote_ident(col)
        rows = conn.execute(
            f"SELECT id, {q_col} AS val FROM tasks WHERE {q_col} LIKE ? ESCAPE '\\'",
            (like,),
        ).fetchall()
        for row in rows:
            val = row["val"]
            if not val or (row["id"], col) in keep.text:
                continue
            new_val = token.sub(new_id, val)
            if new_val != val:
                conn.execute(f"UPDATE tasks SET {q_col} = ? WHERE id = ?", (new_val, row["id"]))
                changed += 1

    rows = conn.execute(
        "SELECT id, body FROM task_comments WHERE body LIKE ? ESCAPE '\\'", (like,)
    ).fetchall()
    for row in rows:
        body = row["body"]
        if not body or row["id"] in keep.comments:
            continue
        new_val = token.sub(new_id, body)
        if new_val != body:
            conn.execute("UPDATE task_comments SET body = ? WHERE id = ?", (new_val, row["id"]))
            changed += 1

    return changed


def renumber_task_atomic(
    conn: sqlite3.Connection,
    old_id: str,
    new_id: str,
    keep: KeepReferences | None = None,
) -> None:
    """Renumber a task's friendly id, rewriting every reference in one commit.

    Used by ``bloon cloud reconcile`` to heal a cross-machine display-id
    collision by moving the local side off a contested id. Unlike ``move_task``
    this creates NO ``old_id -> new_id`` alias: reconcile frees ``old_id`` so the
    colliding remote task (a different uuid) can take it, and an alias would make
    ``old_id`` lookups resolve to the renumbered local task instead of the remote
    one that now legitimately holds the id.

    Rewrites structured references (parent_id, comma-separated blocked_by, every
    registered task-id column, and existing aliases that point at the task) plus
    free-text references (descriptions, done_when, comment bodies). The task's
    uuid is untouched and stays the canonical identity throughout.

    ``keep`` exempts references that mean a different task holding ``old_id``
    on another machine; reconcile works out which those are.
    """
    if old_id == new_id:
        raise ValueError("old_id and new_id are the same")
    if conn.execute("SELECT 1 FROM tasks WHERE id = ?", (old_id,)).fetchone() is None:
        raise ValueError(f"task {old_id} does not exist")
    if conn.execute("SELECT 1 FROM tasks WHERE id = ?", (new_id,)).fetchone() is not None:
        raise ValueError(f"target id {new_id} is already in use")

    affected_roots = [row["worktree_root"] for row in list_focus(conn) if row["task_id"] == old_id]

    # PRAGMA foreign_keys only takes effect outside a transaction; disabling it
    # avoids a transient self-referential violation while parent_id and the row
    # id are rewritten (mirrors update_task_id's proven approach).
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        _update_task_id_refs(conn, old_id, new_id, keep)
        _rewrite_freetext_task_id_refs(conn, old_id, new_id, keep)
        conn.commit()
        _refresh_focus_roots(conn, affected_roots)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def move_task(
    conn: sqlite3.Connection,
    task_id: str,
    new_project: str,
    new_prefix: str,
) -> list[tuple[str, str]]:
    """Move task and all subtasks to new project.

    Returns list of (old_id, new_id) tuples for all moved tasks.
    Parent is always first in the list.
    """
    # 1. Collect all tasks to move (parent + all descendants)
    tasks_to_move = [task_id]

    # Iteratively find all descendants (BFS to avoid recursion limits). Each
    # task is visited once, so a parent cycle terminates.
    queue = [task_id]
    seen = {task_id}
    while queue:
        parent = queue.pop(0)
        cursor = conn.execute("SELECT id FROM tasks WHERE parent_id = ?", (parent,))
        children = [row["id"] for row in cursor.fetchall() if row["id"] not in seen]
        seen.update(children)
        tasks_to_move.extend(children)
        queue.extend(children)

    # 2. Allocate new IDs and build mapping
    moved = []
    id_mapping = {}  # old_id -> new_id

    for old_id in tasks_to_move:
        new_id = get_next_task_id(conn, new_project)
        id_mapping[old_id] = new_id
        moved.append((old_id, new_id))

    # 3. Update each task (parent first maintains order)
    for old_id, new_id in moved:
        update_task_id(conn, old_id, new_id)
        conn.execute("UPDATE tasks SET project = ? WHERE id = ?", (new_project, new_id))

        _record_task_alias(conn, old_id, new_id)

    # 4. Update parent_id references to use new IDs
    # (update_task_id handles external parent_id refs, but not moved tasks' own parent_ids)
    for old_id, new_id in moved[1:]:  # Skip root task (no parent in this move)
        task = get_task(conn, new_id)
        if task and task["parent_id"] in id_mapping:
            conn.execute(
                "UPDATE tasks SET parent_id = ? WHERE id = ?",
                (id_mapping[task["parent_id"]], new_id),
            )

    conn.commit()
    return moved


# Comment CRUD operations


def add_comment(conn: sqlite3.Connection, task_id: str, body: str, *, commit: bool = True) -> int:
    """Add a comment to a task and emit a comment_added event.

    Returns the comment ID. ``created_at`` is stamped in local time with a 'T'
    separator, the same convention as task timestamps, rather than SQLite's UTC
    CURRENT_TIMESTAMP default.
    """
    cursor = conn.execute(
        "INSERT INTO task_comments (task_id, body, sync_id, created_at) VALUES (?, ?, ?, ?)",
        (task_id, body, gen_comment_sync_id(), datetime.now().isoformat(timespec="seconds")),
    )
    comment_id = cursor.lastrowid

    # Emit event for audit trail
    add_activity(conn, task_id, "comment_added", metadata={"comment_id": comment_id})

    if commit:
        conn.commit()
    return comment_id


_SQLITE_UTC_RE = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(\.\d+)?$")


def stored_time_to_local(value):
    """Return a stored timestamp as local ISO time ('T' separator, no offset).

    Rows written by SQLite's CURRENT_TIMESTAMP default (space separator) are UTC;
    ISO values with a 'T' are already local. Stored rows are never rewritten
    (comments sync between machines, some still writing UTC), so every reader
    converts through this helper. Other values pass through unchanged.
    """
    if not isinstance(value, str) or not _SQLITE_UTC_RE.match(value):
        return value
    fmt = "%Y-%m-%d %H:%M:%S.%f" if "." in value else "%Y-%m-%d %H:%M:%S"
    utc = datetime.strptime(value, fmt).replace(tzinfo=UTC)
    return utc.astimezone().replace(tzinfo=None).isoformat()


def get_comments(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    """Get all comments for a task, oldest first, with local-time ``created_at``.

    The stored value is not modified; see ``stored_time_to_local``.
    """
    cursor = conn.execute("SELECT * FROM task_comments WHERE task_id = ?", (task_id,))
    comments = [dict(row) for row in cursor.fetchall()]
    for c in comments:
        c["created_at"] = stored_time_to_local(c["created_at"])
    comments.sort(key=lambda c: (str(c["created_at"] or ""), c["id"]))
    return comments


def update_comment(conn: sqlite3.Connection, comment_id: int, body: str) -> bool:
    """Update a comment's body text. Returns True if the comment was found and updated."""
    cursor = conn.execute(
        "SELECT task_id FROM task_comments WHERE id = ?",
        (comment_id,),
    )
    row = cursor.fetchone()
    if not row:
        return False

    task_id = row[0]
    previous = conn.execute(
        "SELECT body FROM task_comments WHERE id = ?", (comment_id,)
    ).fetchone()[0]
    conn.execute(
        "UPDATE task_comments SET body = ?, updated_at = ? WHERE id = ?",
        (body, datetime.now().isoformat(timespec="milliseconds"), comment_id),
    )
    # Keep the replaced body so an overwritten comment is recoverable from
    # `bloon log` on this machine (task_activity is machine-local).
    add_activity(
        conn,
        task_id,
        "comment_edited",
        metadata={"comment_id": comment_id, "from": previous},
    )
    conn.commit()
    return True


def delete_comment(conn: sqlite3.Connection, comment_id: int) -> bool:
    """Delete a comment by ID. Returns True if the comment was found and deleted."""
    cursor = conn.execute(
        "SELECT task_id FROM task_comments WHERE id = ?",
        (comment_id,),
    )
    row = cursor.fetchone()
    if not row:
        return False

    task_id = row[0]
    previous = conn.execute(
        "SELECT body FROM task_comments WHERE id = ?", (comment_id,)
    ).fetchone()[0]
    conn.execute("DELETE FROM task_comments WHERE id = ?", (comment_id,))
    add_activity(
        conn,
        task_id,
        "comment_deleted",
        metadata={"comment_id": comment_id, "body": previous},
    )
    conn.commit()
    return True


# Link CRUD operations

VALID_LINK_TYPES = {"blocks", "duplicates", "relates_to", "spawned_from"}


def convert_completed_blockers(conn: sqlite3.Connection, task_id: str) -> int:
    """Convert a completed task's outgoing blocks links to relates_to.

    The caller owns the transaction.  Existing canonical related links win;
    otherwise the original row is rewritten so its ID and creation time stay
    stable.  Returns the number of blocks links converted or removed.
    """
    rows = conn.execute(
        """
        SELECT id, source_task_id, target_task_id
        FROM task_links
        WHERE source_task_id = ? AND link_type = 'blocks'
        ORDER BY id
        """,
        (task_id,),
    ).fetchall()
    converted = 0
    for row in rows:
        source_id, target_id = row["source_task_id"], row["target_task_id"]
        canonical_source, canonical_target = sorted((source_id, target_id))
        collision = conn.execute(
            """
            SELECT id FROM task_links
            WHERE source_task_id = ? AND target_task_id = ?
              AND link_type = 'relates_to'
            """,
            (canonical_source, canonical_target),
        ).fetchone()

        if collision:
            conn.execute("DELETE FROM task_links WHERE id = ?", (row["id"],))
        else:
            conn.execute(
                """
                UPDATE task_links
                SET source_task_id = ?, target_task_id = ?, link_type = 'relates_to'
                WHERE id = ?
                """,
                (canonical_source, canonical_target, row["id"]),
            )

        add_activity(
            conn,
            task_id=source_id,
            event_type="link_removed",
            metadata={
                "link_type": "blocks",
                "target_id": target_id,
                "conversion": "completed_to_related",
            },
        )
        add_activity(
            conn,
            task_id=canonical_source,
            event_type="link_added",
            metadata={
                "link_type": "relates_to",
                "target_id": canonical_target,
                "conversion": "completed_to_related",
                "collision": bool(collision),
            },
        )
        converted += 1

    return converted


def add_link(
    conn: sqlite3.Connection,
    source_id: str,
    link_type: str,
    target_id: str,
    *,
    commit: bool = True,
) -> int:
    """Add a link between tasks.

    For 'relates_to' links, canonicalizes by sorting IDs to ensure uniqueness.

    Returns the link ID.
    """
    if link_type not in VALID_LINK_TYPES:
        raise ValueError(f"Invalid link type: {link_type}. Must be one of: {VALID_LINK_TYPES}")

    # Canonicalize relates_to links by sorting IDs
    if link_type == "relates_to" and source_id > target_id:
        source_id, target_id = target_id, source_id

    cursor = conn.execute(
        "INSERT INTO task_links (source_task_id, target_task_id, link_type) VALUES (?, ?, ?)",
        (source_id, target_id, link_type),
    )
    link_id = cursor.lastrowid

    # Emit event for audit trail
    add_activity(
        conn,
        source_id,
        "link_added",
        metadata={
            "link_type": link_type,
            "target_id": target_id,
        },
    )

    if commit:
        conn.commit()
    return link_id


def remove_link(
    conn: sqlite3.Connection,
    source_id: str,
    link_type: str,
    target_id: str,
) -> bool:
    """Remove a link between tasks.

    For 'relates_to' links, tries both orderings.

    Returns True if a link was removed.
    """
    # Canonicalize relates_to links by sorting IDs
    if link_type == "relates_to" and source_id > target_id:
        source_id, target_id = target_id, source_id

    cursor = conn.execute(
        "DELETE FROM task_links WHERE source_task_id = ? AND target_task_id = ? AND link_type = ?",
        (source_id, target_id, link_type),
    )

    if cursor.rowcount > 0:
        # Emit event for audit trail
        add_activity(
            conn,
            source_id,
            "link_removed",
            metadata={
                "link_type": link_type,
                "target_id": target_id,
            },
        )
        conn.commit()
        return True

    return False


def get_links(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    """Get all links for a task (both as source and target)."""
    cursor = conn.execute(
        """
        SELECT * FROM task_links
        WHERE source_task_id = ? OR target_task_id = ?
        ORDER BY created_at ASC
        """,
        (task_id, task_id),
    )
    return [dict(row) for row in cursor.fetchall()]


def is_blocked_by_task(conn: sqlite3.Connection, task_id: str) -> bool:
    """Check if task is blocked by another non-terminal task via task_links.

    Returns True if there's a 'blocks' link where this task is the target and
    the blocking task has not reached a terminal status. Only done/archived/
    closed blockers release the dependent; an 'in_progress' blocker still
    blocks.
    """
    cursor = conn.execute(
        f"""
        SELECT 1 FROM task_links tl
        JOIN tasks t ON tl.source_task_id = t.id
        WHERE tl.target_task_id = ?
          AND tl.link_type = 'blocks'
          AND t.status NOT IN ({_TERMINAL_STATUS_SQL})
        LIMIT 1
        """,
        (task_id,),
    )
    return cursor.fetchone() is not None


def blocks_path_exists(conn: sqlite3.Connection, source: str, target: str) -> bool:
    """Return True if a chain of 'blocks' links leads from source to target.

    Follows ``source --blocks--> ... --blocks--> target``. Used to reject a new
    block that would close a cycle: before adding ``blocker --blocks--> task``,
    check whether ``task`` already reaches ``blocker`` this way. A visited set
    bounds the walk against pre-existing cycles in the data.
    """
    if source == target:
        return True

    visited: set[str] = set()
    frontier = [source]
    while frontier:
        current = frontier.pop()
        if current in visited:
            continue
        visited.add(current)
        rows = conn.execute(
            "SELECT target_task_id FROM task_links "
            "WHERE source_task_id = ? AND link_type = 'blocks'",
            (current,),
        ).fetchall()
        for row in rows:
            nxt = row["target_task_id"]
            if nxt == target:
                return True
            if nxt not in visited:
                frontier.append(nxt)
    return False


def has_deferred_parent(conn: sqlite3.Connection, task_uuid: str) -> bool:
    """Whether a root task still belongs under a parent that sync has not got.

    Making such a task a root on purpose is a change, though parent_id is NULL already.
    """
    if not conn.execute("PRAGMA table_info(cloud_pending_parents)").fetchone():
        return False
    return (
        conn.execute(
            "SELECT 1 FROM cloud_pending_parents WHERE task_uuid = ?", (task_uuid,)
        ).fetchone()
        is not None
    )


def get_task_depth(conn: sqlite3.Connection, task_id: str) -> int:
    """Compute hierarchy depth of a task by walking parent_id chain.

    Returns:
        0 = top-level (no parent)
        1 = direct child of top-level
        2+ = deeply nested subtask
    """
    depth = 0
    current_id = task_id
    visited: set[str] = set()
    while True:
        if current_id in visited:
            break  # cycle protection
        visited.add(current_id)
        task = get_task(conn, current_id)
        if not task or task["parent_id"] is None:
            break
        depth += 1
        current_id = task["parent_id"]
    return depth


def find_next_focus_task(
    conn: sqlite3.Connection,
    completed_task_id: str,
    exclude: Collection[str] = (),
) -> str | None:
    """Find the next task to focus on after completing a task.

    Eligibility is the shared work-selection rule: the ``get_ready_tasks``
    predicate (open, unblocked, not deferred, no active children) minus
    ``exclude`` (tasks focused in other worktrees), as in ``queue_ready_tasks``.

    Algorithm:
    1. Get completed task's siblings (same parent_id, same project)
    2. Keep the eligible ones, sorted by priority ASC, created_at ASC
    3. If found, return the first
    4. If not found AND task has parent: traverse to parent's siblings
    5. If still not found: return None

    Args:
        conn: Database connection
        completed_task_id: ID of the task that was just completed
        exclude: Task IDs that are not eligible (focused in other worktrees)

    Returns:
        Task ID of next task to focus on, or None if no suitable task
    """
    task = get_task(conn, completed_task_id)
    if not task:
        return None

    current_parent_id = task["parent_id"]
    project = task["project"]
    ready_ids = {t["id"] for t in get_ready_tasks(conn, project=project)} - set(exclude)
    visited_parents: set[str | None] = set()
    excluded_task_id = completed_task_id

    while True:
        # Get siblings at current level
        if current_parent_id is None:
            # Root level: get all root tasks in same project
            cursor = conn.execute(
                """
                SELECT id FROM tasks
                WHERE parent_id IS NULL
                  AND project = ?
                  AND id != ?
                ORDER BY priority ASC, created_at ASC
                """,
                (project, excluded_task_id),
            )
        else:
            # Non-root: get siblings with same parent AND same project
            cursor = conn.execute(
                """
                SELECT id FROM tasks
                WHERE parent_id = ?
                  AND project = ?
                  AND id != ?
                ORDER BY priority ASC, created_at ASC
                """,
                (current_parent_id, project, excluded_task_id),
            )

        for row in cursor.fetchall():
            if row["id"] in ready_ids:
                return row["id"]

        # No eligible sibling found, try parent's siblings
        if current_parent_id is None:
            # Already at root level, no more parents to try
            return None

        # Prevent infinite loops in case of circular references
        if current_parent_id in visited_parents:
            return None
        visited_parents.add(current_parent_id)

        # Move up to parent's level
        parent = get_task(conn, current_parent_id)
        if not parent:
            return None

        # Update excluded_task_id to current parent for next iteration
        excluded_task_id = current_parent_id
        current_parent_id = parent["parent_id"]


# Future: --no-advance flag to opt out of auto-advance


# =============================================================================
# Attachment CRUD operations
# =============================================================================


def get_files_dir(db_path: Path, create: bool = True) -> Path:
    """Get the files directory for external attachment storage.

    The files directory is relative to the database location. Write paths pass
    the default ``create=True`` so the directory exists before a blob lands in
    it. Read-only surfaces (``bloon view``/``read``/``serve``) pass
    ``create=False``: a reading surface must not mutate the filesystem beside
    the database, and if the directory is absent there is nothing to read
    anyway.
    """
    files_dir = db_path.parent / "files"
    if create:
        files_dir.mkdir(parents=True, exist_ok=True)
    return files_dir


def compute_file_hash(file_path: Path) -> str:
    """Compute SHA-256 hash of a file using streaming reads.

    This avoids loading the entire file into memory.
    """
    import hashlib

    sha256 = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(65536):  # 64KB chunks
            sha256.update(chunk)
    return sha256.hexdigest()


def compute_bytes_hash(data: bytes) -> str:
    """Compute SHA-256 hash of bytes."""
    import hashlib

    return hashlib.sha256(data).hexdigest()


def detect_mime_type(file_path: Path) -> str | None:
    """Detect MIME type of a file.

    Returns None if detection fails.
    """
    import mimetypes

    mime_type, _ = mimetypes.guess_type(str(file_path))
    return mime_type


def attachment_exists(conn: sqlite3.Connection, file_hash: str) -> bool:
    """Check if an attachment with the given hash exists."""
    cursor = conn.execute(
        "SELECT 1 FROM attachments WHERE hash = ?",
        (file_hash,),
    )
    return cursor.fetchone() is not None


def _get_zstandard() -> _ZstandardModule:
    """Import zstandard lazily so startup errors stay tied to attachment use."""
    try:
        import zstandard as zstd
    except ImportError as e:
        raise RuntimeError(
            "zstandard is required for attachment compression; reinstall bloon"
        ) from e
    return cast(_ZstandardModule, zstd)


def _compress_attachment_content(
    data: bytes,
    min_size: int = ATTACHMENT_COMPRESSION_THRESHOLD,
    level: int = ATTACHMENT_ZSTD_LEVEL,
) -> tuple[bytes, AttachmentCompression]:
    """Return bytes to store plus the compression marker."""
    if len(data) < min_size:
        return data, "none"

    zstd = _get_zstandard()
    compressed = zstd.ZstdCompressor(level=level).compress(data)
    return compressed, "zstd"


def _decompress_attachment_content(
    data: bytes,
    compression: str | None,
    expected_size: int | None = None,
) -> bytes:
    """Decode attachment content from its stored representation."""
    if compression in (None, "", "none"):
        if expected_size is not None and len(data) != expected_size:
            raise ValueError(f"Attachment content is {len(data)} bytes; expected {expected_size}")
        return data
    if compression == "zstd":
        zstd = _get_zstandard()
        if expected_size is None:
            decoded = zstd.ZstdDecompressor().decompress(data)
        else:
            decoded = zstd.ZstdDecompressor().decompress(
                data,
                max_output_size=expected_size,
            )
            if len(decoded) != expected_size:
                raise ValueError(
                    f"Attachment decompressed to {len(decoded)} bytes; expected {expected_size}"
                )
        return decoded
    raise ValueError(f"Unsupported attachment compression: {compression}")


@dataclass
class _CapturedContent:
    """Attachment bytes captured once, with the hash of exactly those bytes.

    Content below the storage threshold stays in memory (``data``). Larger
    content is spilled to a staged temp file inside the files directory
    (``staged_path``) so it can be renamed into place without a second read
    of the source.
    """

    file_hash: str
    size: int
    data: bytes | None = None
    staged_path: Path | None = None

    def discard(self) -> None:
        """Remove the staged temp file, if any."""
        if self.staged_path is not None:
            try:
                self.staged_path.unlink()
            except FileNotFoundError:
                pass
            self.staged_path = None


def _write_staged_file(files_dir: Path, file_hash: str, chunks: Iterator[bytes]) -> Path:
    """Write ``chunks`` to a durable temp file in ``files_dir`` and return its path."""
    import tempfile

    temp_fd, temp_name = tempfile.mkstemp(dir=files_dir, prefix=f"{file_hash}.tmp.")
    temp_path = Path(temp_name)
    try:
        with os.fdopen(temp_fd, "wb") as temp_file:
            for chunk in chunks:
                temp_file.write(chunk)
            temp_file.flush()
            os.fsync(temp_file.fileno())
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    return temp_path


def _capture_file(file_path: Path, db_path: Path, threshold: int) -> _CapturedContent:
    """Read ``file_path`` once, hashing the bytes as they are captured.

    The hash describes the captured bytes, not a separate read of the source,
    so a source that changes mid-attach can never be stored under a hash of
    different content.
    """
    import hashlib
    import tempfile

    sha256 = hashlib.sha256()
    size = 0
    buffer = bytearray()
    temp_file = None
    temp_path: Path | None = None
    try:
        with open(file_path, "rb") as src:
            while chunk := src.read(65536):
                sha256.update(chunk)
                size += len(chunk)
                if temp_file is None:
                    buffer.extend(chunk)
                    if len(buffer) >= threshold:
                        temp_fd, temp_name = tempfile.mkstemp(
                            dir=get_files_dir(db_path), prefix="capture.tmp."
                        )
                        temp_path = Path(temp_name)
                        temp_file = os.fdopen(temp_fd, "wb")
                        temp_file.write(buffer)
                        buffer = bytearray()
                else:
                    temp_file.write(chunk)
        if temp_file is not None:
            temp_file.flush()
            os.fsync(temp_file.fileno())
            temp_file.close()
            temp_file = None
    except BaseException:
        if temp_file is not None:
            temp_file.close()
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        raise

    file_hash = sha256.hexdigest()
    if temp_path is not None:
        return _CapturedContent(file_hash, size, staged_path=temp_path)
    return _CapturedContent(file_hash, size, data=bytes(buffer))


def _external_blob_is_valid(blob_path: Path, file_hash: str) -> bool:
    """Return True if ``blob_path`` exists and its bytes hash to ``file_hash``."""
    try:
        return compute_file_hash(blob_path) == file_hash
    except FileNotFoundError:
        return False


def _sync_directory(directory: Path) -> None:
    """Flush a directory entry change to disk where the platform allows it."""
    try:
        dir_fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


def _place_external_blob(captured: _CapturedContent, files_dir: Path) -> None:
    """Put the captured bytes at ``files_dir/<hash>`` and verify them.

    An existing blob that already verifies is kept. A missing or corrupt blob
    is replaced. Any filesystem failure propagates: the caller must not treat
    the content as stored.
    """
    dest_path = files_dir / captured.file_hash
    if _external_blob_is_valid(dest_path, captured.file_hash):
        captured.discard()
        return

    if captured.staged_path is None:
        assert captured.data is not None
        captured.staged_path = _write_staged_file(
            files_dir, captured.file_hash, iter((captured.data,))
        )

    os.replace(captured.staged_path, dest_path)
    captured.staged_path = None
    _sync_directory(files_dir)

    if not _external_blob_is_valid(dest_path, captured.file_hash):
        raise OSError(f"Stored attachment {captured.file_hash} failed verification after writing")


def _read_captured(captured: _CapturedContent) -> bytes:
    """Return the captured bytes, reading the staged file if they were spilled."""
    if captured.data is not None:
        return captured.data
    assert captured.staged_path is not None
    return captured.staged_path.read_bytes()


@contextmanager
def immediate_transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """Run the body holding SQLite's write lock, committing on success.

    Attachment publication and garbage collection both run under this lock,
    so neither can observe the other half-done. When the connection is
    already inside a transaction the body joins it and the caller commits.
    """
    if conn.in_transaction:
        yield
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        if conn.in_transaction:
            conn.commit()
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise


def _inline_content_is_valid(row: dict, file_hash: str) -> bool:
    """Return True if an inline row decodes to bytes of its hash and size."""
    if row["content"] is None:
        return False
    try:
        decoded = _decompress_attachment_content(
            bytes(row["content"]), row["compression"], row["size"]
        )
    except Exception:
        return False
    return compute_bytes_hash(decoded) == file_hash


def _restore_existing_attachment(
    conn: sqlite3.Connection,
    existing: dict,
    captured: _CapturedContent,
    db_path: Path,
) -> None:
    """Verify an existing attachment's stored copy, restoring it when corrupt.

    An existing metadata row is not proof of storage. Inline content is
    checked after decompression against its hash and size; an external blob
    is checked against its hash. Either is rewritten from the captured bytes
    when it fails, and a failure to rewrite is raised.
    """
    if existing["external_path"] is not None:
        files_dir = get_files_dir(db_path)
        blob_path = files_dir / existing["external_path"]
        if not _external_blob_is_valid(blob_path, captured.file_hash):
            logger.warning(
                "Restoring missing or corrupt attachment blob %s from supplied content",
                captured.file_hash,
            )
            _place_external_blob(captured, files_dir)
        return

    if existing["size"] == captured.size and _inline_content_is_valid(existing, captured.file_hash):
        return
    logger.warning(
        "Restoring corrupt inline attachment %s from supplied content", captured.file_hash
    )
    stored_content, compression = _compress_attachment_content(_read_captured(captured))
    conn.execute(
        "UPDATE attachments SET content = ?, compression = ?, size = ? WHERE hash = ?",
        (stored_content, compression, captured.size, captured.file_hash),
    )


def _store_captured_attachment(
    conn: sqlite3.Connection,
    captured: _CapturedContent,
    db_path: Path,
    threshold: int,
    link: Callable[[str], object] | None,
) -> tuple[str, int, bool]:
    """Store captured content, verifying or restoring any existing copy.

    Shared by file and byte inputs so both resolve identical content to the
    same hash and the same storage. Storage, restoration and ``link`` run in
    one write transaction, so garbage collection cannot delete the content
    between storing and linking it, and a failed link leaves no new row.
    """
    try:
        with immediate_transaction(conn):
            existing = get_attachment(conn, captured.file_hash)
            if existing is not None:
                _restore_existing_attachment(conn, existing, captured, db_path)
                is_new = False
            elif captured.size < threshold:
                stored_content, compression = _compress_attachment_content(_read_captured(captured))
                conn.execute(
                    "INSERT INTO attachments (hash, content, size, compression) "
                    "VALUES (?, ?, ?, ?)",
                    (captured.file_hash, stored_content, captured.size, compression),
                )
                is_new = True
            else:
                _place_external_blob(captured, get_files_dir(db_path))
                conn.execute(
                    "INSERT INTO attachments (hash, external_path, size) VALUES (?, ?, ?)",
                    (captured.file_hash, captured.file_hash, captured.size),
                )
                is_new = True
            if link is not None:
                link(captured.file_hash)
        return captured.file_hash, captured.size, is_new
    finally:
        captured.discard()


def add_attachment(
    conn: sqlite3.Connection,
    file_path: Path,
    db_path: Path,
    threshold: int = ATTACHMENT_THRESHOLD,
    *,
    link: Callable[[str], object] | None = None,
) -> tuple[str, int, bool]:
    """Store a file as an attachment.

    The file is read once, before the write lock is taken; the stored bytes
    are exactly the hashed bytes.

    Args:
        conn: Database connection
        file_path: Path to the file to attach
        db_path: Path to the database (for determining files directory)
        threshold: Size threshold for external storage (default 512KB)
        link: Called with the hash inside the storage transaction, to link
            the content before the write lock is released

    Returns:
        Tuple of (hash, size, is_new) where is_new is True if the attachment
        was newly created (not deduplicated).

    Raises:
        OSError: The content could not be durably stored or restored.
    """
    captured = _capture_file(file_path, db_path, threshold)
    return _store_captured_attachment(conn, captured, db_path, threshold, link)


def add_attachment_from_bytes(
    conn: sqlite3.Connection,
    data: bytes,
    db_path: Path,
    threshold: int = ATTACHMENT_THRESHOLD,
    *,
    link: Callable[[str], object] | None = None,
) -> tuple[str, int, bool]:
    """Store bytes as an attachment.

    Args:
        conn: Database connection
        data: Bytes to store
        db_path: Path to the database (for determining files directory)
        threshold: Size threshold for external storage (default 512KB)
        link: Called with the hash inside the storage transaction, to link
            the content before the write lock is released

    Returns:
        Tuple of (hash, size, is_new) where is_new is True if the attachment
        was newly created (not deduplicated).

    Raises:
        OSError: The content could not be durably stored or restored.
    """
    captured = _CapturedContent(compute_bytes_hash(data), len(data), data=data)
    return _store_captured_attachment(conn, captured, db_path, threshold, link)


def get_attachment(conn: sqlite3.Connection, file_hash: str) -> dict | None:
    """Get attachment metadata by hash."""
    cursor = conn.execute(
        "SELECT * FROM attachments WHERE hash = ?",
        (file_hash,),
    )
    row = cursor.fetchone()
    if row is None:
        return None
    return dict(row)


def get_attachment_content(
    conn: sqlite3.Connection,
    file_hash: str,
    db_path: Path,
) -> bytes | None:
    """Get the content of an attachment.

    Returns None if attachment doesn't exist or external file is missing.
    """
    attachment = get_attachment(conn, file_hash)
    if attachment is None:
        return None

    if attachment["content"] is not None:
        return _decompress_attachment_content(
            attachment["content"],
            attachment.get("compression", "none"),
            attachment.get("size"),
        )

    # External file. Read-only: never create the files/ directory as a side
    # effect of reading. If it is absent the external blob is gone regardless.
    files_dir = get_files_dir(db_path, create=False)
    file_path = files_dir / attachment["external_path"]
    if not file_path.exists():
        return None

    with open(file_path, "rb") as f:
        return f.read()


def link_attachment(
    conn: sqlite3.Connection,
    task_id: str,
    file_hash: str,
    label: str | None = None,
    filename: str | None = None,
    mime_type: str | None = None,
) -> None:
    """Link an attachment to a task.

    Uses upsert behavior - if the link already exists, updates the metadata.
    Also updates the task's updated_at timestamp. An existing transaction
    belongs to the caller.
    """
    now = datetime.now().isoformat()

    with immediate_transaction(conn):
        conn.execute(
            """
            INSERT OR REPLACE INTO task_attachments
            (task_id, hash, label, filename, mime_type, added_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (task_id, file_hash, label, filename, mime_type, now),
        )
        conn.execute(
            "UPDATE tasks SET updated_at = ? WHERE id = ?",
            (now, task_id),
        )


def link_primary_attachment(
    conn: sqlite3.Connection,
    task_id: str,
    file_hash: str,
    filename: str | None = None,
    mime_type: str | None = None,
) -> int:
    """Atomically link an attachment as the task's sole primary attachment.

    Demotes every other ``label = 'primary'`` row on ``task_id`` (excluding
    the candidate hash itself so re-linking an already-primary file reports
    a no-op demotion count) and links the candidate with ``label = 'primary'``
    in a single ``BEGIN IMMEDIATE`` transaction. Returns the number of
    existing primary rows demoted.

    This is the single source of truth for single-primary semantics.
    ``bloon attachment add --primary`` and ``bloon attachment add --label
    primary`` both route through here so the docstring's equivalence claim
    holds at the DB layer, and so a failure during link cannot leave the
    task with zero primaries.
    """
    now = datetime.now().isoformat()
    started_tx = False
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
        started_tx = True

    try:
        cursor = conn.execute(
            "UPDATE task_attachments SET label = NULL "
            "WHERE task_id = ? AND label = 'primary' AND hash <> ?",
            (task_id, file_hash),
        )

        conn.execute(
            """
            INSERT OR REPLACE INTO task_attachments
            (task_id, hash, label, filename, mime_type, added_at)
            VALUES (?, ?, 'primary', ?, ?, ?)
            """,
            (task_id, file_hash, filename, mime_type, now),
        )

        conn.execute(
            "UPDATE tasks SET updated_at = ? WHERE id = ?",
            (now, task_id),
        )

        if started_tx:
            conn.commit()
    except Exception:
        if started_tx:
            conn.rollback()
        raise

    return cursor.rowcount


def get_task_attachment_links(conn: sqlite3.Connection, task_id: str) -> dict[str, sqlite3.Row]:
    """Snapshot the link rows independently of stored attachment content."""
    rows = conn.execute("SELECT * FROM task_attachments WHERE task_id = ?", (task_id,))
    return {row["hash"]: row for row in rows}


def restore_primary_attachment_links(
    conn: sqlite3.Connection,
    task_id: str,
    before: dict[str, sqlite3.Row],
    committed: dict[str, sqlite3.Row],
) -> bool:
    """Undo a primary move only while its changed links and primary selection match."""
    changed = {file_hash for file_hash, row in committed.items() if before.get(file_hash) != row}
    with immediate_transaction(conn):
        current = get_task_attachment_links(conn, task_id)
        for file_hash in changed:
            if current.get(file_hash) != committed[file_hash]:
                return False
        if {h for h, row in current.items() if row["label"] == "primary"} != {
            h for h, row in committed.items() if row["label"] == "primary"
        }:
            return False

        for file_hash in changed:
            previous = before.get(file_hash)
            if previous is None:
                conn.execute(
                    "DELETE FROM task_attachments WHERE task_id = ? AND hash = ?",
                    (task_id, file_hash),
                )
            else:
                conn.execute(
                    "UPDATE task_attachments "
                    "SET label = ?, filename = ?, mime_type = ?, added_at = ? "
                    "WHERE task_id = ? AND hash = ?",
                    (
                        *[previous[key] for key in ("label", "filename", "mime_type", "added_at")],
                        task_id,
                        file_hash,
                    ),
                )
    return True


def unlink_attachment(
    conn: sqlite3.Connection,
    task_id: str,
    file_hash: str,
) -> bool:
    """Remove the link between a task and an attachment.

    Does NOT delete the attachment itself - use gc for that.

    Returns True if a link was removed.
    """
    cursor = conn.execute(
        "DELETE FROM task_attachments WHERE task_id = ? AND hash = ?",
        (task_id, file_hash),
    )
    if cursor.rowcount > 0:
        # Update task's updated_at
        conn.execute(
            "UPDATE tasks SET updated_at = ? WHERE id = ?",
            (datetime.now().isoformat(), task_id),
        )
        conn.commit()
        return True
    return False


def get_task_attachments(
    conn: sqlite3.Connection,
    task_id: str,
    db_path: Path | None = None,
) -> list[dict]:
    """Get all attachments for a task.

    If db_path is provided, includes status (ok/missing) for external files.
    """
    cursor = conn.execute(
        """
        SELECT ta.*, a.size, a.content IS NOT NULL AS stored_in_db, a.external_path, a.compression,
               a.created_at as attachment_created_at
        FROM task_attachments ta
        JOIN attachments a ON ta.hash = a.hash
        WHERE ta.task_id = ?
        ORDER BY ta.added_at ASC
        """,
        (task_id,),
    )

    results = []
    for row in cursor.fetchall():
        attachment = dict(row)

        # Determine storage type
        if attachment.pop("stored_in_db"):
            attachment["storage"] = "database"
        else:
            attachment["storage"] = "external"

        # Determine status
        if attachment["storage"] == "database":
            attachment["status"] = "ok"
        elif db_path is not None:
            files_dir = get_files_dir(db_path, create=False)
            file_path = files_dir / attachment["external_path"]
            attachment["status"] = "ok" if file_path.exists() else "missing"
        else:
            attachment["status"] = "unknown"

        results.append(attachment)

    return results


def get_all_attachments(
    conn: sqlite3.Connection,
    db_path: Path | None = None,
) -> list[dict]:
    """Get all attachments across all tasks."""
    cursor = conn.execute(
        """
        SELECT ta.*, a.size, a.content, a.external_path, a.compression,
               a.created_at as attachment_created_at
        FROM task_attachments ta
        JOIN attachments a ON ta.hash = a.hash
        ORDER BY ta.added_at DESC
        """
    )

    results = []
    for row in cursor.fetchall():
        attachment = dict(row)

        # Determine storage type
        if attachment["content"] is not None:
            attachment["storage"] = "database"
        else:
            attachment["storage"] = "external"

        # Determine status
        if attachment["storage"] == "database":
            attachment["status"] = "ok"
        elif db_path is not None:
            files_dir = get_files_dir(db_path)
            file_path = files_dir / attachment["external_path"]
            attachment["status"] = "ok" if file_path.exists() else "missing"
        else:
            attachment["status"] = "unknown"

        # Remove content blob from result (don't return actual bytes)
        del attachment["content"]

        results.append(attachment)

    return results


def get_orphaned_attachments(conn: sqlite3.Connection) -> list[dict]:
    """Get attachments with no task references (for garbage collection)."""
    cursor = conn.execute(
        """
        SELECT a.*
        FROM attachments a
        LEFT JOIN task_attachments ta ON ta.hash = a.hash
        WHERE ta.hash IS NULL
        """
    )
    return [dict(row) for row in cursor.fetchall()]


def _managed_blob_path(files_dir: Path, external_path: str) -> Path:
    """Return the blob path for ``external_path``, refusing anything outside ``files_dir``."""
    if "/" in external_path or "\\" in external_path:
        raise ValueError(f"Invalid external_path: {external_path}")
    blob_path = files_dir / external_path
    try:
        blob_path.resolve().relative_to(files_dir.resolve())
    except ValueError:
        raise ValueError(f"Path traversal detected: {external_path}")
    return blob_path


def _delete_orphaned_attachment(conn: sqlite3.Connection, file_hash: str, db_path: Path) -> bool:
    """Delete one attachment if it is still unreferenced; return True if deleted.

    Runs under the write lock that publication also takes. Orphanhood is
    rechecked inside the transaction, so content linked since an earlier
    snapshot is kept. External bytes are renamed aside while the lock is held
    and unlinked only after the row deletion commits; if the deletion fails
    they are renamed back before the lock is released.
    """
    import secrets

    if conn.in_transaction:
        raise RuntimeError("attachment garbage collection needs its own transaction")

    quarantine: tuple[Path, Path] | None = None
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            """
            SELECT a.external_path FROM attachments a
            WHERE a.hash = ?
              AND NOT EXISTS (SELECT 1 FROM task_attachments ta WHERE ta.hash = a.hash)
            """,
            (file_hash,),
        ).fetchone()
        if row is None:
            conn.rollback()
            return False
        if row["external_path"]:
            files_dir = get_files_dir(db_path)
            blob_path = _managed_blob_path(files_dir, row["external_path"])
            aside = files_dir / f"{file_hash}.gc.{secrets.token_hex(8)}"
            try:
                os.rename(blob_path, aside)
                quarantine = (aside, blob_path)
            except FileNotFoundError:
                pass
        result = conn.execute("DELETE FROM attachments WHERE hash = ?", (file_hash,))
        if result.rowcount != 1:
            raise RuntimeError("Attachment row deletion was rejected")
        conn.commit()
    except BaseException:
        try:
            if quarantine is not None:
                os.rename(*quarantine)
        finally:
            if conn.in_transaction:
                conn.rollback()
        raise

    if quarantine is not None:
        try:
            os.unlink(quarantine[0])
        except OSError as exc:
            raise OSError(
                f"Attachment row was deleted, but cleanup of {quarantine[0]} failed: {exc}"
            ) from exc
    return True


def lookup_attachment_by_prefix(
    conn: sqlite3.Connection,
    prefix: str,
    min_length: int = 4,
) -> tuple[str | None, str | None]:
    """Look up an attachment by hash prefix.

    Args:
        conn: Database connection
        prefix: Hash prefix (minimum 4 characters)
        min_length: Minimum prefix length (default 4)

    Returns:
        Tuple of (hash, error_message). If found, hash is set and error is None.
        If ambiguous or not found, hash is None and error is set.
    """
    if len(prefix) < min_length:
        return None, f"hash prefix must be at least {min_length} characters"

    cursor = conn.execute(
        "SELECT hash FROM attachments WHERE hash LIKE ?",
        (f"{prefix}%",),
    )
    rows = cursor.fetchall()

    if len(rows) == 0:
        return None, f"no attachment found with prefix '{prefix}'"
    elif len(rows) == 1:
        return rows[0]["hash"], None
    else:
        return None, f"prefix '{prefix}' matches {len(rows)} attachments; provide more characters"


def lookup_attachment_by_task_and_filename(
    conn: sqlite3.Connection,
    task_id: str,
    filename_pattern: str,
) -> tuple[str | None, str | None]:
    """Look up an attachment by task ID and filename (partial match).

    Args:
        conn: Database connection
        task_id: Task ID (e.g., 'pd-150')
        filename_pattern: Filename or partial filename to match (case-insensitive contains)

    Returns:
        Tuple of (hash, error_message). If found, hash is set and error is None.
        If ambiguous or not found, hash is None and error is set.
    """
    # Check task exists
    task = get_task(conn, task_id)
    if not task:
        return None, f"task {task_id} not found"

    # Search for attachments matching the filename pattern
    cursor = conn.execute(
        """
        SELECT ta.hash, ta.filename
        FROM task_attachments ta
        WHERE ta.task_id = ? AND ta.filename LIKE ?
        """,
        (task_id, f"%{filename_pattern}%"),
    )
    rows = cursor.fetchall()

    if len(rows) == 0:
        return None, f"no attachment matching '{filename_pattern}' found for task {task_id}"
    elif len(rows) == 1:
        return rows[0]["hash"], None
    else:
        names = [r["filename"] for r in rows]
        return None, f"'{filename_pattern}' matches {len(rows)} attachments: {', '.join(names)}"


def migrate_compress_attachments(
    conn: sqlite3.Connection,
    min_size: int = ATTACHMENT_COMPRESSION_THRESHOLD,
    level: int = ATTACHMENT_ZSTD_LEVEL,
) -> dict[str, int]:
    """Compress eligible inline attachment blobs in place.

    The content hash remains the hash of the original uncompressed bytes, so
    deduplication semantics do not change. The attachment ``size`` column also
    remains the original byte size exposed to callers.
    """
    rows = conn.execute(
        """
        SELECT hash, content, size
        FROM attachments
        WHERE compression = 'none'
          AND content IS NOT NULL
          AND size >= ?
        ORDER BY created_at ASC, hash ASC
        """,
        (min_size,),
    ).fetchall()

    stats = {
        "candidates": len(rows),
        "compressed": 0,
        "original_bytes": 0,
        "stored_bytes_before": 0,
        "stored_bytes_after": 0,
        "saved_bytes": 0,
    }

    if not rows:
        return stats

    started = False
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
        started = True

    try:
        for row in rows:
            content = bytes(row["content"])
            compressed, compression = _compress_attachment_content(
                content,
                min_size=min_size,
                level=level,
            )
            if compression != "zstd":
                continue

            conn.execute(
                "UPDATE attachments SET content = ?, compression = 'zstd' WHERE hash = ?",
                (compressed, row["hash"]),
            )
            stats["compressed"] += 1
            stats["original_bytes"] += row["size"]
            stats["stored_bytes_before"] += len(content)
            stats["stored_bytes_after"] += len(compressed)

        stats["saved_bytes"] = stats["stored_bytes_before"] - stats["stored_bytes_after"]

        fk_violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_violations:
            raise ValueError(
                f"foreign key check failed after attachment compression: "
                f"{len(fk_violations)} violation(s)"
            )

        if started:
            conn.commit()
            if stats["compressed"] > 0:
                try:
                    conn.execute("VACUUM")
                except sqlite3.Error:
                    logger.warning(
                        "VACUUM failed after attachment compression; "
                        "compressed attachments were already committed",
                        exc_info=True,
                    )
    except Exception:
        if started:
            conn.rollback()
        raise

    return stats


def verify_attachments(
    conn: sqlite3.Connection,
    db_path: Path,
) -> list[dict]:
    """Verify all external attachments exist on disk.

    Returns list of missing attachments with their metadata.
    """
    cursor = conn.execute("SELECT * FROM attachments WHERE external_path IS NOT NULL")

    missing = []
    files_dir = get_files_dir(db_path)

    for row in cursor.fetchall():
        attachment = dict(row)
        file_path = files_dir / attachment["external_path"]
        if not file_path.exists():
            missing.append(attachment)

    return missing


def gc_attachments(
    conn: sqlite3.Connection,
    db_path: Path,
    dry_run: bool = False,
) -> tuple[list[dict], list[dict]]:
    """Garbage collect orphaned attachments.

    Removes attachments with no task references. Each deletion rechecks
    orphanhood under the write lock, so content linked after the orphan
    list was taken is kept.

    Args:
        conn: Database connection
        db_path: Path to database (for files directory)
        dry_run: If True, report what would be deleted without deleting

    Returns:
        Deleted (or would-be-deleted) attachments and failed attachments.
        Failed entries include an error message.
    """
    orphaned = get_orphaned_attachments(conn)

    if dry_run:
        return orphaned, []

    deleted = []
    failed = []
    for attachment in orphaned:
        try:
            if _delete_orphaned_attachment(conn, attachment["hash"], db_path):
                deleted.append(attachment)
        except Exception as exc:
            failed.append({**attachment, "error": str(exc)})

    return deleted, failed


# =============================================================================
# Session tracking operations
# =============================================================================


# A session that has not ended within this time is reported as interrupted.
INTERRUPTED_SESSION_AGE = timedelta(hours=1)


def session_now() -> str:
    """Return the current time as a UTC-aware ISO timestamp for session records."""
    return datetime.now(UTC).isoformat()


def parse_session_time(value: str) -> datetime:
    """Parse a stored session timestamp as an aware datetime.

    New records carry a UTC offset. Sessions are machine-local, so a legacy naive
    timestamp is read as this machine's local time. Legacy rows are never rewritten.
    """
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed


def _recent_sessions_first(rows: list[sqlite3.Row]) -> list[dict]:
    """Order session rows by their normalized start time, most recent first.

    Legacy naive and UTC-offset timestamps do not compare correctly as text, so
    ordering (and any limit) happens after parsing. Unparseable rows sort last.
    """
    earliest = datetime.min.replace(tzinfo=UTC)

    def started(session: dict) -> datetime:
        try:
            return parse_session_time(session["started_at"])
        except (TypeError, ValueError):
            return earliest

    return sorted((dict(row) for row in rows), key=started, reverse=True)


def session_duration_seconds(session: dict) -> int | None:
    """Return an ended session's duration in seconds, or None while it is open."""
    if not session.get("started_at") or not session.get("ended_at"):
        return None
    started = parse_session_time(session["started_at"])
    ended = parse_session_time(session["ended_at"])
    return int((ended - started).total_seconds())


class SessionRootConflictError(ValueError):
    """Raised when a session ID is registered again from a different worktree."""


class TerminalTaskLinkError(ValueError):
    """Raised when a new or changed session link would name a terminal task."""


def _refuse_terminal_link(conn: sqlite3.Connection, task_id: str) -> None:
    """Refuse a new session link to a terminal task; call under the write lock."""
    row = conn.execute("SELECT status FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is not None and row[0] in TERMINAL_STATUSES:
        raise TerminalTaskLinkError(f"Task {task_id} is {row[0]} and cannot be linked to a session")


def _begin_write(conn: sqlite3.Connection) -> None:
    """Take the database write lock, committing any work the caller left open."""
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")


def create_session(
    conn: sqlite3.Connection,
    session_id: str,
    task_id: str | None = None,
    transcript_path: str | None = None,
    model: str | None = None,
    worktree_root: str | None = None,
) -> dict:
    """Insert a session record and commit it, without any task activity.

    Use register_session for a session starting in a worktree.

    Args:
        conn: Database connection
        session_id: UUID from Claude Code
        task_id: Optional task being worked on (can be set later)
        transcript_path: Path to the transcript file
        model: Model name (e.g., "claude-sonnet-4")
        worktree_root: Worktree or project root the session started in

    Returns:
        The created session record.
    """
    conn.execute(
        """
        INSERT INTO sessions (id, task_id, started_at, transcript_path, model, worktree_root)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (session_id, task_id, session_now(), transcript_path, model, worktree_root),
    )
    conn.commit()
    return get_session(conn, session_id)


def register_session(
    conn: sqlite3.Connection,
    session_id: str,
    task_id: str | None = None,
    transcript_path: str | None = None,
    model: str | None = None,
    worktree_root: str | None = None,
) -> tuple[dict, bool]:
    """Register a starting session and its ``started`` activity in one transaction.

    A repeated registration of the same session in the same worktree returns the
    existing record unchanged, keeping its original start and task link (even to
    a task completed since), and logs no further activity. A new registration
    never links a terminal task.

    Returns:
        The session record and whether this call created it.

    Raises:
        SessionRootConflictError: The session is already registered in another root.
        TerminalTaskLinkError: A new session would be linked to a terminal task.
    """
    _begin_write(conn)
    try:
        existing = get_session(conn, session_id)
        if existing is None:
            if task_id:
                _refuse_terminal_link(conn, task_id)
            conn.execute(
                """
                INSERT INTO sessions
                    (id, task_id, started_at, transcript_path, model, worktree_root)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (session_id, task_id, session_now(), transcript_path, model, worktree_root),
            )
            if task_id:
                add_activity(
                    conn, task_id, "started", session_id=session_id, note="Session started"
                )
            conn.commit()
            return get_session(conn, session_id), True
        conn.rollback()
    except BaseException:
        conn.rollback()
        raise
    if existing["worktree_root"] != worktree_root:
        raise SessionRootConflictError(
            f"Session {session_id} is already registered in another worktree"
        )
    return existing, False


def get_session(conn: sqlite3.Connection, session_id: str) -> dict | None:
    """Get a session by ID."""
    cursor = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,))
    row = cursor.fetchone()
    if row is None:
        return None
    return dict(row)


def update_session(
    conn: sqlite3.Connection,
    session_id: str,
    **fields,
) -> dict | None:
    """Update session fields.

    Common updates:
    - task_id: When focus is determined
    - ended_at: When session ends cleanly
    - context_used_pct: Periodic updates from status line
    - total_cost_usd: Periodic updates from status line

    Changing ``task_id`` to a terminal task is refused; keeping an existing
    link to a task completed since is not a change.

    Returns:
        The updated session, or None if not found.

    Raises:
        TerminalTaskLinkError: ``task_id`` would newly name a terminal task.
    """
    if not fields:
        return get_session(conn, session_id)

    set_clause = ", ".join(f"{k} = ?" for k in fields.keys())
    values = list(fields.values()) + [session_id]

    _begin_write(conn)
    try:
        task_id = fields.get("task_id")
        if task_id is not None:
            current = conn.execute(
                "SELECT task_id FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if current is not None and current[0] != task_id:
                _refuse_terminal_link(conn, task_id)
        conn.execute(f"UPDATE sessions SET {set_clause} WHERE id = ?", values)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return get_session(conn, session_id)


def end_session(
    conn: sqlite3.Connection,
    session_id: str,
    context_used_pct: float | None = None,
    total_cost_usd: float | None = None,
) -> dict | None:
    """Mark a session as ended.

    Sets ended_at to current time. Called when session ends cleanly.
    If the session crashes (context exhaustion), ended_at remains NULL.
    """
    fields = {"ended_at": session_now()}
    if context_used_pct is not None:
        fields["context_used_pct"] = context_used_pct
    if total_cost_usd is not None:
        fields["total_cost_usd"] = total_cost_usd
    return update_session(conn, session_id, **fields)


def list_sessions(
    conn: sqlite3.Connection,
    task_id: str | None = None,
    include_ended: bool = True,
    limit: int = 50,
) -> list[dict]:
    """List sessions, optionally filtered by task.

    Args:
        conn: Database connection
        task_id: Filter to sessions for this task
        include_ended: Include ended sessions (default True)
        limit: Maximum number of sessions to return

    Returns:
        List of sessions, most recent first.
    """
    conditions = []
    params = []

    if task_id:
        conditions.append("task_id = ?")
        params.append(task_id)

    if not include_ended:
        conditions.append("ended_at IS NULL")

    where = " AND ".join(conditions) if conditions else "1=1"

    cursor = conn.execute(f"SELECT * FROM sessions WHERE {where}", params)
    sessions = _recent_sessions_first(cursor.fetchall())
    # A negative limit means no limit, as SQLite's LIMIT treats it.
    return sessions if limit < 0 else sessions[:limit]


def get_interrupted_sessions(
    conn: sqlite3.Connection, worktree_root: str | None = None
) -> list[dict]:
    """Get recovery suggestions for sessions that didn't end cleanly.

    A session is considered interrupted if:
    - ended_at is NULL
    - it started more than INTERRUPTED_SESSION_AGE ago (to avoid false positives
      for active sessions), comparing aware times so the local timezone does not matter
    - its linked task, if any, is not in a terminal status

    Args:
        conn: Database connection
        worktree_root: When given, only sessions that started in this root.
            Sessions recorded before the root was stored never match.

    Returns:
        List of interrupted sessions, most recent first.
    """
    query = f"""
        SELECT s.* FROM sessions s
        LEFT JOIN tasks t ON t.id = s.task_id
        WHERE s.ended_at IS NULL
          AND (t.id IS NULL OR t.status NOT IN ({_TERMINAL_STATUS_SQL}))
    """
    params: tuple = ()
    if worktree_root is not None:
        query += " AND s.worktree_root = ?"
        params = (worktree_root,)
    cutoff = datetime.now(UTC) - INTERRUPTED_SESSION_AGE
    interrupted = []
    for row in conn.execute(query, params).fetchall():
        session = dict(row)
        try:
            started = parse_session_time(session["started_at"])
        except (TypeError, ValueError):
            continue
        if started < cutoff:
            interrupted.append((started, session))
    interrupted.sort(key=lambda item: item[0], reverse=True)
    return [session for _, session in interrupted]


def get_active_session_for_task(
    conn: sqlite3.Connection,
    task_id: str,
) -> dict | None:
    """Get the currently active session for a task.

    Returns the most recent session for the task that hasn't ended.
    """
    cursor = conn.execute(
        "SELECT * FROM sessions WHERE task_id = ? AND ended_at IS NULL",
        (task_id,),
    )
    sessions = _recent_sessions_first(cursor.fetchall())
    return sessions[0] if sessions else None


def get_total_session_time(
    conn: sqlite3.Connection,
    task_id: str,
) -> int:
    """Get the summed duration of ended sessions linked to a task.

    Returns seconds. This is linked-session time: sessions can overlap and a
    session's whole interval counts, whether or not the task stayed in focus.
    """
    rows = conn.execute(
        "SELECT started_at, ended_at FROM sessions WHERE task_id = ? AND ended_at IS NOT NULL",
        (task_id,),
    ).fetchall()
    total = 0
    for row in rows:
        try:
            total += session_duration_seconds(dict(row)) or 0
        except (TypeError, ValueError):
            continue
    return total


# =============================================================================
# Work Queue operations
# =============================================================================


def queue_add(
    conn: sqlite3.Connection,
    task_id: str,
    top: bool = False,
    worktree_id: str | None = None,
) -> int:
    """Add a task to the work queue.

    Args:
        conn: Database connection
        task_id: Task ID to add
        top: If True, add at position 0 (front of queue)
        worktree_id: Worktree to scope this item to (None = unscoped)

    Returns:
        The position in the queue.

    Raises:
        ValueError: If task doesn't exist, is already in queue, or is in a
            terminal state (done/archived/closed).
    """
    # Check task exists
    task = get_task(conn, task_id)
    if not task:
        raise ValueError(f"Task {task_id} not found")

    # Reject terminal-state tasks: the queue is "what to work on next", so a
    # completed or archived task never belongs in it.
    if task["status"] in TERMINAL_STATUSES:
        raise ValueError(f"Task {task_id} is {task['status']} and cannot be added to the queue")

    # Use BEGIN IMMEDIATE to acquire write lock early, preventing concurrent
    # position races. Combined with busy_timeout, this provides serialized access.
    #
    # IMPORTANT: Only start and commit/rollback transaction if we're NOT already
    # in one. This prevents accidentally committing a caller's outer transaction.
    started_tx = False
    if not conn.in_transaction:
        try:
            conn.execute("BEGIN IMMEDIATE")
            started_tx = True
        except sqlite3.OperationalError as e:
            # "database is locked" is a real error - re-raise
            # Only swallow "cannot start a transaction within a transaction"
            if "within a transaction" not in str(e).lower():
                raise

    try:
        # Check not already in queue (inside transaction)
        cursor = conn.execute("SELECT 1 FROM work_queue WHERE task_id = ?", (task_id,))
        if cursor.fetchone():
            if started_tx:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.OperationalError:
                    pass
            raise ValueError(f"Task {task_id} is already in the queue")

        if top:
            # Shift all positions up by 1
            conn.execute("UPDATE work_queue SET position = position + 1")
            position = 0
            conn.execute(
                "INSERT INTO work_queue (task_id, position, worktree_id) VALUES (?, ?, ?)",
                (task_id, position, worktree_id),
            )
        else:
            # Use single-statement INSERT with subquery to atomically get next position
            # This avoids race between SELECT MAX and INSERT
            conn.execute(
                """
                INSERT INTO work_queue (task_id, position, worktree_id)
                SELECT ?, COALESCE(MAX(position), -1) + 1, ? FROM work_queue
                """,
                (task_id, worktree_id),
            )
            cursor = conn.execute("SELECT position FROM work_queue WHERE task_id = ?", (task_id,))
            position = cursor.fetchone()[0]

        if started_tx:
            conn.execute("COMMIT")
        return position
    except sqlite3.IntegrityError as e:
        if started_tx:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.OperationalError:
                pass
        # Concurrent insert hit PRIMARY KEY constraint - convert to user-friendly error
        raise ValueError(f"Task {task_id} is already in the queue") from e
    except Exception:
        if started_tx:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.OperationalError:
                pass
        raise


def queue_remove(
    conn: sqlite3.Connection,
    task_id: str,
    *,
    commit: bool = True,
) -> bool:
    """Remove a task from the work queue.

    Returns True if task was removed, False if not in queue.
    """
    # Use explicit transaction for multi-statement operation
    # All reads and mutations inside transaction to avoid TOCTOU race
    with conn if commit else nullcontext():
        cursor = conn.execute("SELECT position FROM work_queue WHERE task_id = ?", (task_id,))
        row = cursor.fetchone()
        if not row:
            return False

        position = row[0]

        # Delete the task
        conn.execute("DELETE FROM work_queue WHERE task_id = ?", (task_id,))

        # Shift positions down for all tasks after this one
        conn.execute(
            "UPDATE work_queue SET position = position - 1 WHERE position > ?",
            (position,),
        )
    return True


def queue_list(
    conn: sqlite3.Connection,
    project: str | None = None,
    worktree_id: str | None = None,
) -> list[dict]:
    """Get all tasks in the work queue, ordered by position.

    Args:
        conn: Database connection
        project: Filter to tasks in this project (None = all projects)
        worktree_id: Filter to this worktree (None = all worktrees)

    Returns list of queue entries with task details.
    """
    conditions = []
    params: list[str] = []

    if project:
        conditions.append("t.project = ?")
        params.append(project)
    if worktree_id:
        conditions.append("(q.worktree_id = ? OR q.worktree_id IS NULL)")
        params.append(worktree_id)

    where = ""
    if conditions:
        where = "WHERE " + " AND ".join(conditions)

    cursor = conn.execute(
        f"""
        SELECT q.task_id, q.position, q.added_at, q.worktree_id,
               t.title, t.project, t.status, t.priority, t.parent_id
        FROM work_queue q
        JOIN tasks t ON q.task_id = t.id
        {where}
        ORDER BY q.position ASC, q.added_at ASC, q.task_id ASC
        """,
        params,
    )
    return [dict(row) for row in cursor.fetchall()]


def queue_ready_tasks(
    conn: sqlite3.Connection,
    project: str | None = None,
    worktree_id: str | None = None,
    exclude: Collection[str] = (),
) -> list[dict]:
    """Return the actionable task for each queue item, in queue order.

    This is the one work-selection rule shared by ``queue next``, status
    ``next`` and ``suggest``. "Actionable" is the ``get_ready_tasks`` predicate
    (open, unblocked, not deferred, no active children) minus ``exclude``
    (tasks focused in other worktrees). A queued task that is not itself ready
    contributes the first ready task in its subtree, recursing through nested
    umbrellas. Each returned entry is ``{"task": ..., "queue_task_id": ...}``;
    a task reached from more than one queue item appears once.
    """
    queue = queue_list(conn, project=project, worktree_id=worktree_id)
    if not queue:
        return []

    # Compute the ready set once with the same predicate `ready` uses, scoped
    # to the queue's project so the commands never disagree.
    ready_by_id = {
        t["id"]: t for t in get_ready_tasks(conn, project=project) if t["id"] not in exclude
    }

    found: list[dict] = []
    seen: set[str] = set()
    for item in queue:
        task = _first_ready_in_subtree(conn, item["task_id"], ready_by_id)
        if task is not None and task["id"] not in seen:
            seen.add(task["id"])
            found.append({"task": task, "queue_task_id": item["task_id"]})
    return found


def queue_next(
    conn: sqlite3.Connection,
    project: str | None = None,
    worktree_id: str | None = None,
    exclude: Collection[str] = (),
) -> dict | None:
    """Get the next task to work on from the queue.

    Args:
        conn: Database connection
        project: Filter to tasks in this project (None = all projects)
        worktree_id: Filter to this worktree (None = all worktrees)
        exclude: Task IDs that are not eligible (focused in other worktrees)

    Returns the first entry of ``queue_ready_tasks``: leading queue items that
    are blocked, deferred or excluded are skipped, and an umbrella yields its
    first ready descendant. Returns None if no queue item is actionable.
    """
    candidates = queue_ready_tasks(conn, project=project, worktree_id=worktree_id, exclude=exclude)
    return candidates[0]["task"] if candidates else None


def _first_ready_in_subtree(
    conn: sqlite3.Connection,
    task_id: str,
    ready_by_id: dict[str, dict],
    _visited: set[str] | None = None,
) -> dict | None:
    """Return the first ready task at or below ``task_id`` in the tree.

    Walks children in priority order (as ``get_subtasks`` returns them),
    recursing through nested umbrellas. A task counts as ready only if it is in
    ``ready_by_id`` (the shared readiness predicate). The visited set guards
    against parent/child cycles.
    """
    if _visited is None:
        _visited = set()
    if task_id in _visited:
        return None
    _visited.add(task_id)

    # A ready leaf wins immediately; an umbrella is never itself in the ready
    # set (it has open children), so we fall through to its descendants.
    if task_id in ready_by_id:
        return ready_by_id[task_id]

    for sub in get_subtasks(conn, task_id):
        found = _first_ready_in_subtree(conn, sub["id"], ready_by_id, _visited)
        if found is not None:
            return found
    return None


def queue_clear(
    conn: sqlite3.Connection,
    project: str | None = None,
    worktree_id: str | None = None,
) -> int:
    """Clear the work queue.

    Args:
        conn: Database connection
        project: Clear only items for this project (None = clear all)
        worktree_id: Clear only items for this worktree (None = all worktrees)

    Returns the number of items removed.
    """
    conditions = []
    params: list[str] = []

    if project:
        conditions.append("t.project = ?")
        params.append(project)
    if worktree_id:
        conditions.append("(q.worktree_id = ? OR q.worktree_id IS NULL)")
        params.append(worktree_id)

    if conditions:
        where = " AND ".join(conditions)
        cursor = conn.execute(
            f"""
            SELECT COUNT(*) FROM work_queue q
            JOIN tasks t ON q.task_id = t.id
            WHERE {where}
            """,
            params,
        )
        count = cursor.fetchone()[0]
        conn.execute(
            f"""
            DELETE FROM work_queue WHERE task_id IN (
                SELECT q.task_id FROM work_queue q
                JOIN tasks t ON q.task_id = t.id
                WHERE {where}
            )
            """,
            params,
        )
    else:
        cursor = conn.execute("SELECT COUNT(*) FROM work_queue")
        count = cursor.fetchone()[0]
        conn.execute("DELETE FROM work_queue")
    conn.commit()
    # Renumber positions to close gaps after scoped deletion
    if conditions and count > 0:
        _renumber_queue_positions(conn)
    return count


def _renumber_queue_positions(conn: sqlite3.Connection) -> None:
    """Renumber all queue positions sequentially starting from 0.

    Used after project-scoped deletions to close gaps in position numbering.
    Preserves relative ordering.
    """
    cursor = conn.execute(
        "SELECT task_id FROM work_queue ORDER BY position ASC, added_at ASC, task_id ASC"
    )
    rows = cursor.fetchall()
    for i, row in enumerate(rows):
        conn.execute(
            "UPDATE work_queue SET position = ? WHERE task_id = ?",
            (i, row[0]),
        )
    conn.commit()


def queue_reorder(
    conn: sqlite3.Connection,
    task_id: str,
    new_position: int,
) -> int | None:
    """Move a task to a new position in the queue.

    Args:
        conn: Database connection
        task_id: Task ID to move
        new_position: Target position (0-indexed). Clamped to valid range.

    Returns:
        The actual (clamped) final position of the task, or None if the task
        is not in the queue. Callers should report this value rather than the
        requested position, which may have been clamped.

    Raises:
        ValueError: If new_position is negative.
    """
    # Validate bounds (can do outside transaction - just input validation)
    if new_position < 0:
        raise ValueError(f"Position must be non-negative, got {new_position}")

    # Use explicit transaction for all reads and mutations to avoid TOCTOU race
    with conn:
        cursor = conn.execute("SELECT position FROM work_queue WHERE task_id = ?", (task_id,))
        row = cursor.fetchone()
        if not row:
            return None

        old_position = row[0]

        # Clamp to valid range (0 to count-1)
        count = queue_count(conn)
        if new_position >= count:
            new_position = count - 1

        if old_position == new_position:
            return new_position
        # Shift other tasks
        if new_position < old_position:
            # Moving up: shift tasks between new and old down
            conn.execute(
                """
                UPDATE work_queue
                SET position = position + 1
                WHERE position >= ? AND position < ?
                """,
                (new_position, old_position),
            )
        else:
            # Moving down: shift tasks between old and new up
            conn.execute(
                """
                UPDATE work_queue
                SET position = position - 1
                WHERE position > ? AND position <= ?
                """,
                (old_position, new_position),
            )

        # Set new position
        conn.execute(
            "UPDATE work_queue SET position = ? WHERE task_id = ?",
            (new_position, task_id),
        )
    return new_position


def queue_count(
    conn: sqlite3.Connection,
    project: str | None = None,
    worktree_id: str | None = None,
) -> int:
    """Get the number of items in the work queue.

    Args:
        conn: Database connection
        project: Count only items for this project (None = count all)
        worktree_id: Count only items for this worktree (None = all worktrees)
    """
    conditions = []
    params: list[str] = []

    if project:
        conditions.append("t.project = ?")
        params.append(project)
    if worktree_id:
        conditions.append("(q.worktree_id = ? OR q.worktree_id IS NULL)")
        params.append(worktree_id)

    if conditions:
        where = " AND ".join(conditions)
        cursor = conn.execute(
            f"""
            SELECT COUNT(*) FROM work_queue q
            JOIN tasks t ON q.task_id = t.id
            WHERE {where}
            """,
            params,
        )
    else:
        cursor = conn.execute("SELECT COUNT(*) FROM work_queue")
    return cursor.fetchone()[0]


def queue_set(
    conn: sqlite3.Connection,
    task_ids: list[str],
    project: str | None = None,
    worktree_id: str | None = None,
) -> int:
    """Replace the queue with the given task IDs in order.

    When project is set, only replaces items for that project, preserving
    other projects' queue items in their relative order. When project is
    None (global), replaces the entire queue.

    When worktree_id is set, only replaces items for that project+worktree,
    preserving items from other worktrees.

    Atomically clears and inserts tasks at sequential positions.
    Validates all task IDs exist before making changes.

    Returns the number of items added.
    """
    # Validate all tasks exist and belong to the scoped project
    for tid in task_ids:
        task = get_task(conn, tid)
        if not task:
            raise ValueError(f"Task {tid} not found")
        if project and task["project"] != project:
            raise ValueError(f"Task {tid} belongs to project {task['project']}, not {project}")

    # Check for duplicates
    if len(task_ids) != len(set(task_ids)):
        raise ValueError("Duplicate task IDs in queue set")

    with conn:
        if project or worktree_id:
            # Scoped replacement: preserve items outside scope
            # Build conditions for items OUT of scope (to be preserved)
            out_conditions = []
            out_params: list[str] = []
            if project and worktree_id:
                # When both: preserve items from other projects OR
                # same project with different worktree.
                # NULL worktree_id rows are treated as legacy in-scope
                # (replaced, not preserved).
                out_where = "(t.project != ? OR q.worktree_id != ?)"
                out_params = [project, worktree_id]
            elif project:
                out_conditions.append("t.project != ?")
                out_params.append(project)
                out_where = " OR ".join(out_conditions)
            else:
                # worktree_id only. NULL rows are legacy in-scope.
                out_conditions.append("q.worktree_id != ?")
                out_params.append(worktree_id)
                out_where = " OR ".join(out_conditions)

            # 1. Get items outside scope in order (with their worktree_id)
            cursor = conn.execute(
                f"""
                SELECT q.task_id, q.worktree_id FROM work_queue q
                JOIN tasks t ON q.task_id = t.id
                WHERE {out_where}
                ORDER BY q.position ASC, q.added_at ASC, q.task_id ASC
                """,
                out_params,
            )
            other_items = [(row[0], row[1]) for row in cursor.fetchall()]

            # 2. Clear all items
            conn.execute("DELETE FROM work_queue")

            # 3. Re-insert: new scoped items first, then preserved items
            position = 0
            for tid in task_ids:
                conn.execute(
                    "INSERT INTO work_queue (task_id, position, worktree_id) VALUES (?, ?, ?)",
                    (tid, position, worktree_id),
                )
                position += 1
            for tid, wt_id in other_items:
                conn.execute(
                    "INSERT INTO work_queue (task_id, position, worktree_id) VALUES (?, ?, ?)",
                    (tid, position, wt_id),
                )
                position += 1
        else:
            # Global: replace everything
            conn.execute("DELETE FROM work_queue")
            for position, tid in enumerate(task_ids):
                conn.execute(
                    "INSERT INTO work_queue (task_id, position, worktree_id) VALUES (?, ?, ?)",
                    (tid, position, worktree_id),
                )

    return len(task_ids)
