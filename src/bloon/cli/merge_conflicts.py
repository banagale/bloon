"""Bloon CLI - Merge Dropbox conflict copies of the bloon database.

Detects Dropbox conflict copies of the bloon SQLite database, deduplicates
tasks, merges orphaned tasks into the canonical database, archives conflict
files into a dated zip, and removes the originals.

Data-safety contract (see bl-599):

* Conflict identity is resolved by ``tasks.uuid``, never the friendly id.
  Friendly ids are minted per file (per machine), so the same id names
  different tasks across machines. The uuid is the stable sync identity.
* The command is non-destructive by default (dry-run). ``--apply`` is required
  to write anything to the canonical database or touch conflict files.
* No task is ever deleted by title similarity. Near-duplicates and
  auto-generated noise are reported only, unless ``--drop-similar`` is passed.
* Status repair never overwrites a newer canonical row and never un-archives.
  A reopen after done survives a merge. Every repair writes a provenance
  activity row naming the conflict file it came from.
* Dependent rows (comments, attachments, references, links, activity,
  work_log) are copied parents-first within a single transaction.
* The canonical database is backed up before any write, and a conflict DB with
  a newer schema is refused rather than silently column-intersected.
* Tombstoned deletes (``cloud_deletes``) are consulted so an additive merge
  does not resurrect a deliberately deleted task.
"""

import json
import logging
import sqlite3
import uuid as uuid_module
import zipfile
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

import click

from bloon.cli.common import console, format_size, get_db
from bloon.cli.main import main
from bloon.config import get_db_path
from bloon.db import (
    add_activity,
    backup_database,
)

logger = logging.getLogger(__name__)

# Columns in the canonical tasks table (order matters for INSERT).
# uuid is first-class: it is the identity a merge is keyed on and must be
# carried through so cloud sync can still address the recovered task.
TASKS_COLUMNS = [
    "id",
    "uuid",
    "title",
    "project",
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
    "created_in_session",
    "expectations",
    "created_at",
    "updated_at",
    "completed_at",
    "started_at",
]

SESSIONS_COLUMNS = [
    "id",
    "task_id",
    "started_at",
    "ended_at",
    "transcript_path",
    "model",
    "context_used_pct",
    "total_cost_usd",
]

# Dependent tables copied for a newly-merged orphan task, in FK-safe order.
# For AUTOINCREMENT-keyed tables the ``id`` column is deliberately omitted so
# the canonical database assigns fresh ids (the source ids would collide with
# canonical rows). ``task_id`` is remapped to the final canonical id.
#
# task_links is handled separately: it references two tasks and is only copied
# when both endpoints resolve. task_attachments is handled separately because
# it also requires the content-addressed attachments blob to be present first.
_DEPENDENT_TABLE_COLUMNS = {
    "task_refs": ["task_id", "ref_type", "ref_value", "label", "description"],
    "task_comments": ["task_id", "body", "created_at"],
    "task_activity": ["task_id", "event_type", "session_id", "metadata", "note", "created_at"],
    "task_work_log": ["task_id", "session_id", "timestamp", "event_type", "note"],
}

_ATTACHMENT_BLOB_COLUMNS = ["hash", "content", "external_path", "size", "compression", "created_at"]

_TASK_ATTACHMENT_COLUMNS = ["task_id", "hash", "label", "filename", "mime_type", "added_at"]

TITLE_SIMILARITY_THRESHOLD = 0.95


def _is_conflict_copy_db(name: str, canonical_name: str) -> bool:
    """Return True only for Dropbox/Maestral conflicted DB copies."""
    lower_name = name.lower()
    if name == canonical_name or not lower_name.endswith(".db"):
        return False
    return "conflicted" in lower_name and "copy" in lower_name


def _find_conflict_files(db_dir: Path, canonical_name: str) -> tuple[list[Path], list[Path]]:
    """Find Dropbox conflict database and log files in db_dir.

    Returns (conflict_dbs, conflict_logs).
    """
    conflict_dbs = []
    conflict_logs = []

    for f in sorted(db_dir.iterdir()):
        if not f.is_file():
            continue

        name = f.name

        # Skip the canonical DB itself
        if name == canonical_name:
            continue

        # Skip WAL/SHM journal files
        if name.endswith((".db-wal", ".db-shm", ".db-journal")):
            continue

        # Skip zip archives
        if name.endswith(".zip"):
            continue

        # Only treat actual Dropbox/Maestral conflicted copies as merge candidates
        if _is_conflict_copy_db(name, canonical_name):
            conflict_dbs.append(f)
            continue

        # Conflict .log files with "conflicted" in name
        if "conflicted" in name.lower() and name.endswith(".log"):
            conflict_logs.append(f)
            continue

    return conflict_dbs, conflict_logs


def _open_ro(path: Path) -> sqlite3.Connection | None:
    """Open a conflict DB read-only. Returns None if it cannot be opened."""
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return conn
    except sqlite3.Error:
        logger.warning("Cannot open conflict DB: %s", path)
        return None


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    cursor = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,))
    return cursor.fetchone() is not None


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def _schema_version(conn: sqlite3.Connection) -> int | None:
    """Return the schema_version of a database, or None if not recorded."""
    try:
        if not _table_exists(conn, "schema_version"):
            return None
        row = conn.execute("SELECT version FROM schema_version LIMIT 1").fetchone()
        return row["version"] if row else None
    except sqlite3.Error:
        return None


def _get_conflict_tasks(conn: sqlite3.Connection) -> list[dict]:
    """Extract all tasks from an already-open conflict DB connection.

    Returns list of task dicts (every TASKS_COLUMNS key present, missing ones
    filled with None). Returns empty list if the DB has no tasks table.
    """
    try:
        if not _table_exists(conn, "tasks"):
            return []

        available_cols = _table_columns(conn, "tasks")
        select_cols = [c for c in TASKS_COLUMNS if c in available_cols]
        if not select_cols or "id" not in available_cols:
            return []

        cursor = conn.execute(f"SELECT {', '.join(select_cols)} FROM tasks")
        tasks = []
        for row in cursor.fetchall():
            task = {col: row[col] for col in select_cols}
            for col in TASKS_COLUMNS:
                task.setdefault(col, None)
            tasks.append(task)
        return tasks
    except sqlite3.Error:
        logger.warning("Error reading tasks from conflict DB")
        return []


def _get_canonical_task_index(conn: sqlite3.Connection) -> dict:
    """Build canonical identity indexes used for conflict resolution.

    Returns a dict with:
      ids:        set of friendly ids in canonical
      by_uuid:    uuid -> {id, status, completed_at, updated_at}
      by_project: project -> list of {id, title, status} (similarity reports)
    """
    ids: set[str] = set()
    by_uuid: dict[str, dict] = {}
    by_project: dict[str, list[dict]] = {}

    cursor = conn.execute(
        "SELECT id, uuid, title, project, status, completed_at, updated_at FROM tasks"
    )
    for row in cursor.fetchall():
        ids.add(row["id"])
        if row["uuid"]:
            by_uuid[row["uuid"]] = {
                "id": row["id"],
                "status": row["status"],
                "completed_at": row["completed_at"],
                "updated_at": row["updated_at"],
            }
        proj = row["project"] or ""
        by_project.setdefault(proj, []).append(
            {"id": row["id"], "title": row["title"], "status": row["status"]}
        )

    return {"ids": ids, "by_uuid": by_uuid, "by_project": by_project}


def _get_tombstoned_uuids(conn: sqlite3.Connection) -> set[str]:
    """Return the set of task uuids tombstoned in cloud_deletes.

    An additive merge must not resurrect a task the delete journal recorded as
    intentionally removed. Returns an empty set when no journal exists.
    """
    try:
        if not _table_exists(conn, "cloud_deletes"):
            return set()
        cols = _table_columns(conn, "cloud_deletes")
        if "task_uuid" not in cols:
            return set()
        cursor = conn.execute("SELECT task_uuid FROM cloud_deletes WHERE task_uuid IS NOT NULL")
        return {row["task_uuid"] for row in cursor.fetchall()}
    except sqlite3.Error:
        return set()


def _is_claude_patch_noise(task: dict, canonical_conn: sqlite3.Connection) -> bool:
    """Whether a task looks like auto-generated claude-patch noise.

    Reporting only: a match no longer deletes anything.
    """
    title = task.get("title", "") or ""
    if "claude-patch" not in title.lower():
        return False
    cursor = canonical_conn.execute(
        "SELECT id FROM tasks WHERE title = ? AND status = 'done'",
        (title,),
    )
    return cursor.fetchone() is not None


def _is_suspected_duplicate(task: dict, canonical_by_project: dict[str, list[dict]]) -> bool:
    """Whether an open orphan is highly similar to a done canonical task.

    Reporting only: a match no longer deletes anything. Distinct tasks that
    merely share a title shape are preserved.
    """
    if task.get("status") != "open":
        return False
    project = task.get("project", "") or ""
    orphan_title = task.get("title", "") or ""
    for canonical_task in canonical_by_project.get(project, []):
        if canonical_task.get("status") != "done":
            continue
        ratio = SequenceMatcher(None, orphan_title, canonical_task.get("title", "") or "").ratio()
        if ratio > TITLE_SIMILARITY_THRESHOLD:
            return True
    return False


def _get_canonical_session_ids(conn: sqlite3.Connection) -> set[str]:
    """Get all session IDs from canonical DB (empty set if no sessions table)."""
    try:
        if not _table_exists(conn, "sessions"):
            return set()
        cursor = conn.execute("SELECT id FROM sessions")
        return {row["id"] for row in cursor.fetchall()}
    except sqlite3.Error:
        return set()


def _find_missing_sessions(
    conflict_conns: dict[Path, sqlite3.Connection],
    canonical_session_ids: set[str],
) -> dict[str, dict]:
    """Find session records in conflict DBs missing from canonical.

    Deduplicates across conflict DBs, keeping the latest started_at.
    """
    missing: dict[str, dict] = {}

    for conn in conflict_conns.values():
        try:
            if not _table_exists(conn, "sessions"):
                continue
            available_cols = _table_columns(conn, "sessions")
            select_cols = [c for c in SESSIONS_COLUMNS if c in available_cols]
            if not select_cols or "id" not in available_cols:
                continue

            cursor = conn.execute(f"SELECT {', '.join(select_cols)} FROM sessions")
            for row in cursor.fetchall():
                sid = row["id"]
                if sid in canonical_session_ids:
                    continue
                session = {col: row[col] for col in select_cols}
                for col in SESSIONS_COLUMNS:
                    session.setdefault(col, None)
                if sid in missing:
                    if (session.get("started_at") or "") > (missing[sid].get("started_at") or ""):
                        missing[sid] = session
                else:
                    missing[sid] = session
        except sqlite3.Error:
            logger.warning("Error reading sessions from a conflict DB")

    return missing


def _merge_sessions(canonical_conn: sqlite3.Connection, sessions: list[dict]) -> int:
    """Insert missing sessions into canonical DB (INSERT OR IGNORE)."""
    if not sessions:
        return 0
    placeholders = ", ".join(["?"] * len(SESSIONS_COLUMNS))
    cols = ", ".join(SESSIONS_COLUMNS)
    sql = f"INSERT OR IGNORE INTO sessions ({cols}) VALUES ({placeholders})"
    inserted = 0
    for session in sessions:
        values = [session.get(col) for col in SESSIONS_COLUMNS]
        cursor = canonical_conn.execute(sql, values)
        if cursor.rowcount > 0:
            inserted += 1
    return inserted


def _get_canonical_attachment_count(conn: sqlite3.Connection) -> int:
    """Count attachments in canonical DB (0 if no table)."""
    try:
        if not _table_exists(conn, "task_attachments"):
            return 0
        return conn.execute("SELECT COUNT(*) FROM task_attachments").fetchone()[0]
    except sqlite3.Error:
        return 0


def _check_attachment_gaps(
    conflict_conns: dict[Path, sqlite3.Connection],
    canonical_count: int,
) -> list[dict]:
    """Warn when a conflict DB has more attachments than canonical."""
    warnings: list[dict] = []
    for path, conn in conflict_conns.items():
        try:
            if not _table_exists(conn, "task_attachments"):
                continue
            conflict_count = conn.execute("SELECT COUNT(*) FROM task_attachments").fetchone()[0]
            if conflict_count > canonical_count:
                warnings.append(
                    {
                        "file": path.name,
                        "conflict_count": conflict_count,
                        "canonical_count": canonical_count,
                    }
                )
        except sqlite3.Error:
            pass
    return warnings


def _check_schema_mismatches(
    canonical_conn: sqlite3.Connection,
    conflict_conns: dict[Path, sqlite3.Connection],
) -> list[dict]:
    """Detect conflict DBs whose schema cannot be safely merged.

    A conflict DB with a *newer* schema version, or with tasks columns the
    canonical schema does not have, risks silently dropping data if we merge by
    intersecting columns. Such a DB is reported as a hard mismatch and blocks
    ``--apply``.
    """
    mismatches: list[dict] = []
    canonical_version = _schema_version(canonical_conn)
    canonical_task_cols = _table_columns(canonical_conn, "tasks")

    for path, conn in conflict_conns.items():
        conflict_version = _schema_version(conn)
        reasons = []
        if (
            conflict_version is not None
            and canonical_version is not None
            and conflict_version > canonical_version
        ):
            reasons.append(
                f"conflict schema v{conflict_version} is newer than canonical v{canonical_version}"
            )
        if _table_exists(conn, "tasks"):
            extra = _table_columns(conn, "tasks") - canonical_task_cols
            if extra:
                reasons.append(
                    "conflict tasks table has columns absent from canonical: "
                    + ", ".join(sorted(extra))
                )
        if reasons:
            mismatches.append({"file": path.name, "reasons": reasons})

    return mismatches


def _resolve_conflict_identity(
    conflict_conns: dict[Path, sqlite3.Connection],
    canonical: dict,
    tombstoned: set[str],
) -> dict:
    """Classify every conflict task by uuid-first identity.

    Returns a dict with:
      orphans:  dict uuid -> (task, source_path)  (new tasks to insert)
      matched:  list of (canonical_id, task, source_path) (same task, exists)
      tombstoned_count: int
      total: int
    """
    orphans: dict[str, tuple[dict, Path]] = {}
    matched: list[tuple[str, dict, Path]] = []
    tombstoned_count = 0
    total = 0

    canonical_ids = canonical["ids"]
    canonical_by_uuid = canonical["by_uuid"]

    for path, conn in conflict_conns.items():
        for task in _get_conflict_tasks(conn):
            total += 1
            tid = task.get("id")
            row_uuid = task.get("uuid")

            if row_uuid:
                if row_uuid in canonical_by_uuid:
                    # Same task (uuid match). Use canonical's friendly id.
                    matched.append((canonical_by_uuid[row_uuid]["id"], task, path))
                    continue
                if row_uuid in tombstoned:
                    tombstoned_count += 1
                    continue
                # Genuinely new task; dedup across conflict DBs by uuid.
                key = row_uuid
            else:
                # No uuid on the conflict row (pre-uuid DB). Fall back to the
                # friendly id: if canonical already has that id it is the same
                # task, otherwise it is new and we mint a uuid for it. Dedup by
                # the friendly id, not the freshly minted uuid, so the same
                # legacy task in two conflict DBs collapses to one entry.
                if tid in canonical_ids:
                    matched.append((tid, task, path))
                    continue
                task["uuid"] = str(uuid_module.uuid4())
                key = f"__id__:{tid}"

            # Orphan: dedup across conflict DBs, keep the latest updated_at.
            if key in orphans:
                existing = orphans[key][0]
                if (task.get("updated_at") or "") > (existing.get("updated_at") or ""):
                    orphans[key] = (task, path)
            else:
                orphans[key] = (task, path)

    return {
        "orphans": orphans,
        "matched": matched,
        "tombstoned_count": tombstoned_count,
        "total": total,
    }


def _plan_status_repairs(
    matched: list[tuple[str, dict, Path]],
    canonical_by_uuid: dict[str, dict],
    canonical: dict,
    canonical_conn: sqlite3.Connection,
) -> tuple[list[dict], list[dict]]:
    """Decide which matched tasks warrant a status repair.

    A repair applies only when the conflict says done (with completed_at) and
    the canonical row is genuinely stale. It never overwrites a newer canonical
    row and never un-archives; a reopen after done therefore survives.

    Returns (repairs, skipped) where each repair is
    {canonical_id, title, from_status, completed_at, conflict_updated_at, source}
    and each skipped is {canonical_id, reason}.
    """
    repairs: list[dict] = []
    skipped: list[dict] = []
    # Track the best repair per canonical id (latest completed_at wins).
    best: dict[str, dict] = {}

    # Look up canonical status/updated_at by friendly id for the no-uuid path.
    canonical_by_id = {info["id"]: info for info in canonical_by_uuid.values()}

    for canonical_id, task, path in matched:
        if task.get("status") != "done" or not task.get("completed_at"):
            continue

        info = canonical_by_id.get(canonical_id)
        if info is None:
            # No-uuid match path: read the canonical row fresh.
            row = canonical_conn.execute(
                "SELECT status, completed_at, updated_at FROM tasks WHERE id = ?",
                (canonical_id,),
            ).fetchone()
            if row is None:
                continue
            info = {
                "status": row["status"],
                "completed_at": row["completed_at"],
                "updated_at": row["updated_at"],
            }

        if info["status"] == "done":
            continue  # already done, nothing to repair
        if info["status"] == "archived":
            skipped.append({"canonical_id": canonical_id, "reason": "archived"})
            continue
        canonical_updated = info.get("updated_at") or ""
        conflict_updated = task.get("updated_at") or ""
        if canonical_updated and canonical_updated >= conflict_updated:
            # Canonical was touched at least as recently (e.g. a deliberate
            # reopen after the conflict's done). Do not clobber it.
            skipped.append({"canonical_id": canonical_id, "reason": "canonical_newer"})
            continue

        candidate = {
            "canonical_id": canonical_id,
            "title": task.get("title"),
            "from_status": info["status"],
            "completed_at": task.get("completed_at"),
            "conflict_updated_at": conflict_updated,
            "source": path.name,
        }
        prior = best.get(canonical_id)
        if prior is None or (candidate["completed_at"] or "") > (prior["completed_at"] or ""):
            best[canonical_id] = candidate

    repairs = list(best.values())
    return repairs, skipped


def _copy_dependent_rows(
    canonical_conn: sqlite3.Connection,
    source_conn: sqlite3.Connection,
    id_map: dict[str, str],
    canonical_ids_after: set[str],
) -> None:
    """Copy dependent rows for merged tasks from one source DB, parents-first.

    ``id_map`` maps source friendly id -> final canonical friendly id for the
    tasks merged from this source. ``canonical_ids_after`` is the set of all
    friendly ids present in canonical after the task inserts (used to decide
    whether a link endpoint resolves). Task rows must already be inserted.
    """
    source_ids = list(id_map.keys())
    if not source_ids:
        return

    # Content-addressed attachment blobs first (task_attachments FKs them).
    if _table_exists(source_conn, "attachments") and _table_exists(source_conn, "task_attachments"):
        placeholders = ", ".join(["?"] * len(source_ids))
        hashes = {
            row["hash"]
            for row in source_conn.execute(
                f"SELECT DISTINCT hash FROM task_attachments WHERE task_id IN ({placeholders})",
                source_ids,
            )
        }
        for h in hashes:
            blob = source_conn.execute(
                f"SELECT {', '.join(_ATTACHMENT_BLOB_COLUMNS)} FROM attachments WHERE hash = ?",
                (h,),
            ).fetchone()
            if blob is None:
                continue
            cols = ", ".join(_ATTACHMENT_BLOB_COLUMNS)
            marks = ", ".join(["?"] * len(_ATTACHMENT_BLOB_COLUMNS))
            canonical_conn.execute(
                f"INSERT OR IGNORE INTO attachments ({cols}) VALUES ({marks})",
                [blob[c] for c in _ATTACHMENT_BLOB_COLUMNS],
            )

        # task_attachments links
        for src_id in source_ids:
            for row in source_conn.execute(
                f"SELECT {', '.join(_TASK_ATTACHMENT_COLUMNS)} "
                f"FROM task_attachments WHERE task_id = ?",
                (src_id,),
            ):
                values = [row[c] for c in _TASK_ATTACHMENT_COLUMNS]
                values[0] = id_map[src_id]  # remap task_id
                cols = ", ".join(_TASK_ATTACHMENT_COLUMNS)
                marks = ", ".join(["?"] * len(_TASK_ATTACHMENT_COLUMNS))
                canonical_conn.execute(
                    f"INSERT OR IGNORE INTO task_attachments ({cols}) VALUES ({marks})",
                    values,
                )

    # Simple task_id-keyed dependent tables.
    for table, columns in _DEPENDENT_TABLE_COLUMNS.items():
        if not _table_exists(source_conn, table):
            continue
        available = _table_columns(source_conn, table)
        use_cols = [c for c in columns if c in available]
        if "task_id" not in use_cols:
            continue
        for src_id in source_ids:
            for row in source_conn.execute(
                f"SELECT {', '.join(use_cols)} FROM {table} WHERE task_id = ?",
                (src_id,),
            ):
                values = [row[c] for c in use_cols]
                values[use_cols.index("task_id")] = id_map[src_id]
                cols = ", ".join(use_cols)
                marks = ", ".join(["?"] * len(use_cols))
                canonical_conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", values)

    # task_links: copy only when both endpoints resolve.
    if _table_exists(source_conn, "task_links"):
        for src_id in source_ids:
            for row in source_conn.execute(
                "SELECT source_task_id, target_task_id, link_type, created_at "
                "FROM task_links WHERE source_task_id = ? OR target_task_id = ?",
                (src_id, src_id),
            ):
                src = id_map.get(row["source_task_id"], row["source_task_id"])
                tgt = id_map.get(row["target_task_id"], row["target_task_id"])
                if src not in canonical_ids_after or tgt not in canonical_ids_after:
                    continue
                canonical_conn.execute(
                    "INSERT OR IGNORE INTO task_links "
                    "(source_task_id, target_task_id, link_type, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (src, tgt, row["link_type"], row["created_at"]),
                )


def _topo_order_tasks(orphan_tasks: list[dict], canonical_ids: set[str]) -> list[dict]:
    """Order orphan tasks so a parent is always inserted before its child.

    Tasks whose parent already exists in canonical (or has no parent) go first;
    then their children, and so on. Any task whose parent never resolves is
    still emitted (its parent_id is nulled at insert time).
    """
    by_id = {t["id"]: t for t in orphan_tasks}
    ordered: list[dict] = []
    placed: set[str] = set()

    remaining = list(orphan_tasks)
    progress = True
    while remaining and progress:
        progress = False
        still: list[dict] = []
        for task in remaining:
            parent = task.get("parent_id")
            parent_ready = (
                not parent
                or parent in canonical_ids
                or parent in placed
                or parent not in by_id  # external/unresolved parent
            )
            if parent_ready:
                ordered.append(task)
                placed.add(task["id"])
                progress = True
            else:
                still.append(task)
        remaining = still

    # Any cycle survivors: emit in stable order (parent will be nulled).
    ordered.extend(remaining)
    return ordered


def _apply_merge(
    canonical_conn: sqlite3.Connection,
    db_path: Path,
    orphan_entries: list[tuple[dict, Path]],
    id_map: dict[str, str],
    repairs: list[dict],
    missing_sessions: list[dict],
    conflict_conns: dict[Path, sqlite3.Connection],
    canonical_ids: set[str],
    project_counters: dict[str, list],
) -> dict:
    """Write all merge results in a single transaction after backing up.

    Returns a dict of applied counts plus the backup path.
    """
    backup_path = backup_database(db_path, canonical_conn)

    merged_at = datetime.now().isoformat()
    inserted = 0
    skipped = 0
    repairs_applied = 0
    sessions_recovered = 0

    # Group orphan tasks by source so dependent rows read from the right DB.
    ordered_tasks = _topo_order_tasks([e[0] for e in orphan_entries], canonical_ids)
    source_by_id = {e[0]["id"]: e[1] for e in orphan_entries}

    # Final canonical id set after the task inserts (for link resolution).
    canonical_ids_after = set(canonical_ids)
    for task in ordered_tasks:
        canonical_ids_after.add(id_map.get(task["id"], task["id"]))

    placeholders = ", ".join(["?"] * len(TASKS_COLUMNS))
    cols = ", ".join(TASKS_COLUMNS)
    insert_sql = f"INSERT OR IGNORE INTO tasks ({cols}) VALUES ({placeholders})"

    canonical_conn.execute("BEGIN IMMEDIATE")
    try:
        # 1. Insert orphan task rows parents-first.
        inserted_source_ids: set[str] = set()
        for task in ordered_tasks:
            src_id = task["id"]
            final_id = id_map.get(src_id, src_id)
            parent = task.get("parent_id")
            final_parent = None
            if parent:
                final_parent = id_map.get(parent, parent)
                if final_parent not in canonical_ids_after:
                    # Parent never resolved: orphan under root rather than abort.
                    final_parent = None
            blocked_by = _remap_blocked_by(task.get("blocked_by"), id_map)

            values = []
            for col in TASKS_COLUMNS:
                if col == "id":
                    values.append(final_id)
                elif col == "parent_id":
                    values.append(final_parent)
                elif col == "blocked_by":
                    values.append(blocked_by)
                elif col == "updated_at":
                    # Stamp as changed now so cloud push selects the recovery.
                    values.append(merged_at)
                else:
                    values.append(task.get(col))
            cursor = canonical_conn.execute(insert_sql, values)
            if cursor.rowcount > 0:
                inserted += 1
                inserted_source_ids.add(src_id)
            else:
                skipped += 1

        # 2. Copy dependent rows for the tasks we actually inserted, per source.
        per_source: dict[Path, dict[str, str]] = {}
        for src_id in inserted_source_ids:
            path = source_by_id[src_id]
            per_source.setdefault(path, {})[src_id] = id_map.get(src_id, src_id)
        for path, sub_map in per_source.items():
            _copy_dependent_rows(canonical_conn, conflict_conns[path], sub_map, canonical_ids_after)

        # 3. Apply guarded status repairs with a provenance activity row each.
        for repair in repairs:
            canonical_conn.execute(
                "UPDATE tasks SET status = 'done', completed_at = ?, updated_at = ? WHERE id = ?",
                (repair["completed_at"], merged_at, repair["canonical_id"]),
            )
            add_activity(
                canonical_conn,
                task_id=repair["canonical_id"],
                event_type="status_changed",
                metadata={
                    "from": repair["from_status"],
                    "to": "done",
                    "reason": "conflict_merge",
                    "conflict_file": repair["source"],
                },
                note=(
                    f"Status repaired to done during merge-conflicts "
                    f"from conflict copy {repair['source']}"
                ),
            )
            repairs_applied += 1

        # 4. Recover missing sessions.
        sessions_recovered = _merge_sessions(canonical_conn, missing_sessions)

        # 5. Advance projects.next_seq past any reminted friendly ids.
        for project, (_prefix, next_number) in project_counters.items():
            canonical_conn.execute(
                "UPDATE projects SET next_seq = ? WHERE name = ? AND next_seq < ?",
                (next_number, project, next_number),
            )

        canonical_conn.commit()
    except Exception:
        canonical_conn.rollback()
        raise

    return {
        "backup_path": backup_path,
        "inserted": inserted,
        "skipped": skipped,
        "repairs_applied": repairs_applied,
        "sessions_recovered": sessions_recovered,
    }


def _project_seq_base(conn: sqlite3.Connection, project: str | None) -> tuple[str, int] | None:
    """Compute the next free (prefix, number) for a project without writing.

    Mirrors db._allocate_next_task_id but performs no UPDATE, so it is safe to
    call during planning outside a transaction. Returns None when the project
    is not registered in canonical (its friendly ids cannot be reminted).
    """
    if not project:
        return None
    row = conn.execute(
        "SELECT prefix, next_seq FROM projects WHERE name = ?", (project,)
    ).fetchone()
    if row is None:
        return None
    prefix = row["prefix"]
    seq = row["next_seq"]
    cursor = conn.execute(
        "SELECT MAX(CAST(SUBSTR(id, ?) AS INTEGER)) FROM tasks "
        "WHERE id LIKE ? AND SUBSTR(id, ?) GLOB '[0-9]*'",
        (len(prefix) + 2, f"{prefix}-%", len(prefix) + 2),
    )
    max_existing = cursor.fetchone()[0] or 0
    return prefix, max(seq, max_existing + 1)


def _remap_blocked_by(blocked_by: str | None, id_map: dict[str, str]) -> str | None:
    """Rewrite reminted ids inside a comma-separated blocked_by list."""
    if not blocked_by:
        return blocked_by
    parts = [p.strip() for p in blocked_by.split(",") if p.strip()]
    remapped = [id_map.get(p, p) for p in parts]
    return ",".join(remapped) if remapped else blocked_by


def _archive_files(db_dir: Path, files: list[Path], date_str: str) -> tuple[Path | None, int]:
    """Create a verified zip archive of conflict files."""
    archive_name = f"bloon-conflict-archive-{date_str}.zip"
    archive_path = db_dir / archive_name
    counter = 1
    while archive_path.exists():
        counter += 1
        archive_name = f"bloon-conflict-archive-{date_str}-{counter}.zip"
        archive_path = db_dir / archive_name

    try:
        with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in files:
                zf.write(f, f.name)
        with zipfile.ZipFile(archive_path, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                logger.error("Corrupt zip entry: %s", bad)
                return None, 0
        return archive_path, archive_path.stat().st_size
    except (OSError, zipfile.BadZipFile) as e:
        logger.error("Failed to create archive: %s", e)
        return None, 0


def _remove_files(files: list[Path]) -> int:
    """Remove conflict files, returning total bytes freed."""
    total = 0
    for f in files:
        try:
            size = f.stat().st_size
            f.unlink()
            total += size
        except OSError as e:
            logger.warning("Failed to remove %s: %s", f, e)
    return total


@main.command("merge-conflicts")
@click.option(
    "--apply",
    "apply_",
    is_flag=True,
    help="Write changes to the canonical DB. Without this the run is a preview.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Preview without making changes (the default; explicit for clarity).",
)
@click.option(
    "--drop-similar",
    is_flag=True,
    help="Skip merging tasks flagged as near-duplicate/noise (default: keep and report).",
)
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
@click.option("--no-archive", is_flag=True, help="Skip archiving conflict files.")
@click.option("--no-cleanup", is_flag=True, help="Skip removing originals after archive.")
def merge_conflicts(apply_, dry_run, drop_similar, as_json, no_archive, no_cleanup):
    """Detect and merge Dropbox conflict copies of the bloon database.

    Non-destructive by default: run without flags to preview, add --apply to
    write. Conflict identity is resolved by task uuid, never the friendly id.
    """
    if apply_ and dry_run:
        raise click.UsageError("--apply and --dry-run are mutually exclusive.")

    dry_run = not apply_

    db_path = get_db_path()
    db_dir = db_path.parent
    canonical_name = db_path.name

    if not as_json:
        console.print(f"\nScanning {db_dir}/ for conflict copies...")

    conflict_dbs, conflict_logs = _find_conflict_files(db_dir, canonical_name)
    all_conflict_files = conflict_dbs + conflict_logs

    if not conflict_dbs and not conflict_logs:
        if as_json:
            click.echo(json.dumps({"status": "no_conflicts", "dir": str(db_dir)}))
        else:
            console.print(f"No conflict copies found in {db_dir}. Nothing to do.")
        return

    if not as_json:
        console.print(
            f"Found {len(conflict_dbs)} conflict database(s), {len(conflict_logs)} conflict log(s)"
        )

    canonical_conn = get_db()
    conflict_conns: dict[Path, sqlite3.Connection] = {}
    for path in conflict_dbs:
        conn = _open_ro(path)
        if conn is not None:
            conflict_conns[path] = conn

    try:
        return _run_merge(
            canonical_conn,
            db_path,
            db_dir,
            conflict_dbs,
            conflict_logs,
            all_conflict_files,
            conflict_conns,
            dry_run,
            drop_similar,
            as_json,
            no_archive,
            no_cleanup,
        )
    finally:
        for conn in conflict_conns.values():
            conn.close()
        canonical_conn.close()


def _run_merge(
    canonical_conn,
    db_path,
    db_dir,
    conflict_dbs,
    conflict_logs,
    all_conflict_files,
    conflict_conns,
    dry_run,
    drop_similar,
    as_json,
    no_archive,
    no_cleanup,
):
    """Core merge logic. The connection is closed by the caller."""
    canonical = _get_canonical_task_index(canonical_conn)
    canonical_count = len(canonical["ids"])
    tombstoned = _get_tombstoned_uuids(canonical_conn)

    # Schema safety: refuse to apply a newer/wider conflict schema.
    schema_mismatches = _check_schema_mismatches(canonical_conn, conflict_conns)

    # Identity resolution keyed on uuid.
    resolution = _resolve_conflict_identity(conflict_conns, canonical, tombstoned)
    orphans = resolution["orphans"]

    # Flag (never silently drop) suspected duplicates and noise.
    suspected_noise: list[str] = []
    suspected_duplicates: list[str] = []
    orphan_entries: list[tuple[dict, Path]] = []
    for task, source in orphans.values():
        is_noise = _is_claude_patch_noise(task, canonical_conn)
        is_dupe = _is_suspected_duplicate(task, canonical["by_project"])
        if is_noise:
            suspected_noise.append(task.get("id"))
        if is_dupe:
            suspected_duplicates.append(task.get("id"))
        if (is_noise or is_dupe) and drop_similar:
            continue  # explicit opt-in to skip these
        orphan_entries.append((task, source))

    # Resolve friendly-id collisions for the tasks we will insert. Numbers are
    # computed here (read-only) and projects.next_seq is advanced inside the
    # apply transaction so planning never opens a write transaction.
    id_map: dict[str, str] = {}
    remint_notes: list[dict] = []
    reserved_ids = set(canonical["ids"])
    project_counters: dict[str, list] = {}  # project -> [prefix, next_number]
    unresolved_project: list[str] = []
    insertable_entries: list[tuple[dict, Path]] = []
    for task, source in orphan_entries:
        src_id = task.get("id")
        if src_id in reserved_ids:
            # Same friendly id already names a different task in canonical.
            project = task.get("project")
            if project not in project_counters:
                base = _project_seq_base(canonical_conn, project)
                if base is None:
                    unresolved_project.append(src_id)
                    continue
                project_counters[project] = [base[0], base[1]]
            prefix, num = project_counters[project]
            new_id = f"{prefix}-{num}"
            num += 1
            while new_id in reserved_ids:
                new_id = f"{prefix}-{num}"
                num += 1
            project_counters[project][1] = num
            id_map[src_id] = new_id
            remint_notes.append({"old_id": src_id, "new_id": new_id})
            reserved_ids.add(new_id)
        else:
            reserved_ids.add(src_id)
        insertable_entries.append((task, source))
    orphan_entries = insertable_entries

    # Status repairs (guarded, uuid-keyed).
    repairs, repairs_skipped = _plan_status_repairs(
        resolution["matched"], canonical["by_uuid"], canonical, canonical_conn
    )

    # Missing sessions.
    canonical_session_ids = _get_canonical_session_ids(canonical_conn)
    missing_sessions = _find_missing_sessions(conflict_conns, canonical_session_ids)

    # Attachment gap warnings (informational).
    canonical_attachment_count = _get_canonical_attachment_count(canonical_conn)
    attachment_warnings = _check_attachment_gaps(conflict_conns, canonical_attachment_count)

    hard_mismatch = bool(schema_mismatches)

    # ----- Reporting -----
    if not as_json:
        console.print("\nAnalyzing tasks...")
        console.print(f"  Canonical: {canonical_count:,} tasks")
        console.print(f"  Conflicts scanned: {len(conflict_dbs)} database(s)")
        console.print(f"  Orphaned tasks found: {len(orphans)}")
        console.print(f"  Tombstoned (skipped): {resolution['tombstoned_count']}")
        console.print(f"  Clean tasks to merge: {len(orphan_entries)}")
        if suspected_noise:
            verb = "skipped" if drop_similar else "flagged, still merged"
            console.print(f"  Suspected noise: {len(suspected_noise)} ({verb})")
        if suspected_duplicates:
            verb = "skipped" if drop_similar else "flagged, still merged"
            console.print(f"  Suspected duplicates: {len(suspected_duplicates)} ({verb})")
        if remint_notes:
            console.print(f"  Friendly-id collisions reminted: {len(remint_notes)}")
            for note in remint_notes:
                console.print(f"    {note['old_id']} -> {note['new_id']}")
        if unresolved_project:
            console.print(
                f"  [yellow]Skipped[/yellow] (unknown project, cannot remint): "
                f"{len(unresolved_project)}"
            )

    if hard_mismatch:
        if not as_json:
            console.print("\n[red]Schema mismatch:[/red] refusing to apply.")
            for m in schema_mismatches:
                console.print(f"  {m['file']}: {'; '.join(m['reasons'])}")
        else:
            click.echo(
                json.dumps(
                    {
                        "status": "schema_mismatch",
                        "dir": str(db_dir),
                        "schema_mismatches": schema_mismatches,
                    },
                    indent=2,
                )
            )
        # Refuse: exit non-zero, write nothing, touch no files.
        raise SystemExit(1)

    # ----- Apply or preview -----
    applied = {
        "backup_path": None,
        "inserted": 0,
        "skipped": 0,
        "repairs_applied": 0,
        "sessions_recovered": 0,
    }

    if dry_run:
        inserted = len(orphan_entries)
        repairs_applied = len(repairs)
        sessions_recovered = len(missing_sessions)
        if not as_json:
            if orphan_entries:
                console.print(
                    f"\n[yellow]Dry run:[/yellow] Would merge {len(orphan_entries)} task(s)"
                )
            if repairs:
                console.print(f"[yellow]Dry run:[/yellow] Would fix {len(repairs)} rollback(s)")
            if missing_sessions:
                console.print(
                    f"[yellow]Dry run:[/yellow] Would recover {len(missing_sessions)} session(s)"
                )
            console.print("\nRun again with [bold]--apply[/bold] to write these changes.")
    else:
        if orphan_entries or repairs or missing_sessions:
            applied = _apply_merge(
                canonical_conn,
                db_path,
                orphan_entries,
                id_map,
                repairs,
                list(missing_sessions.values()),
                conflict_conns,
                set(canonical["ids"]),
                project_counters,
            )
        inserted = applied["inserted"]
        repairs_applied = applied["repairs_applied"]
        sessions_recovered = applied["sessions_recovered"]
        if not as_json:
            console.print(f"\nMerged {inserted} task(s) into canonical.")
            if applied["backup_path"]:
                console.print(f"  Backup: {Path(applied['backup_path']).name}")
            if repairs_applied:
                console.print(f"  Status rollbacks fixed: {repairs_applied}")
            if sessions_recovered:
                console.print(f"  Sessions recovered: {sessions_recovered}")

    if attachment_warnings and not as_json:
        console.print("\nAttachment warnings:")
        for warn in attachment_warnings:
            console.print(
                f"  {warn['file']}: {warn['conflict_count']} attachments "
                f"vs {warn['canonical_count']} in canonical"
            )

    # ----- Archive + cleanup (apply only) -----
    archive_path = None
    archive_size = 0
    freed = 0
    date_str = datetime.now().strftime("%Y-%m-%d")

    if not dry_run:
        if all_conflict_files and not no_archive:
            if not as_json:
                console.print(f"\nArchiving {len(all_conflict_files)} conflict file(s)...")
            archive_path, archive_size = _archive_files(db_dir, all_conflict_files, date_str)
            if archive_path and not as_json:
                console.print(f"  Created: {archive_path.name} ({format_size(archive_size)})")
                console.print("  Verified: OK")

        if all_conflict_files and not no_cleanup:
            if no_archive and not archive_path and not as_json:
                console.print(
                    "\n[yellow]Warning:[/yellow] Removing conflict files with no "
                    "archive backup (--no-archive was set)"
                )
            if archive_path or no_archive:
                if not as_json:
                    console.print(
                        f"\nRemoving {len(all_conflict_files)} original conflict file(s)..."
                    )
                # Close read-only handles before unlinking.
                for conn in conflict_conns.values():
                    conn.close()
                conflict_conns.clear()
                freed = _remove_files(all_conflict_files)
                if not as_json:
                    console.print(f"  Freed: {format_size(freed)}")
    else:
        if all_conflict_files and not no_archive and not as_json:
            console.print(
                f"\n[yellow]Dry run:[/yellow] Would archive {len(all_conflict_files)} file(s)"
            )
        if all_conflict_files and not no_cleanup:
            freed = sum(f.stat().st_size for f in all_conflict_files if f.exists())
            if not as_json:
                console.print(
                    f"[yellow]Dry run:[/yellow] Would remove "
                    f"{len(all_conflict_files)} file(s), freeing {format_size(freed)}"
                )

    # ----- Summary -----
    result = {
        "status": "dry_run" if dry_run else "complete",
        "dir": str(db_dir),
        "canonical_tasks": canonical_count,
        "conflict_dbs": len(conflict_dbs),
        "conflict_logs": len(conflict_logs),
        "orphans_found": len(orphans),
        "tombstoned_skipped": resolution["tombstoned_count"],
        "suspected_noise": suspected_noise,
        "suspected_duplicates": suspected_duplicates,
        "reminted_ids": remint_notes,
        "unresolved_project_skipped": unresolved_project,
        "schema_mismatches": schema_mismatches,
        "tasks_merged": inserted,
        "tasks_already_existed": applied["skipped"],
        "status_rollbacks_fixed": repairs_applied,
        "status_repairs_skipped": repairs_skipped,
        "sessions_recovered": sessions_recovered,
        "attachment_warnings": attachment_warnings,
        "backup": Path(applied["backup_path"]).name if applied["backup_path"] else None,
        "files_archived": len(all_conflict_files) if archive_path else 0,
        "archive_name": archive_path.name if archive_path else None,
        "archive_size": archive_size,
        "files_removed": len(all_conflict_files) if freed > 0 and not dry_run else 0,
        "space_freed": freed,
    }

    if as_json:
        click.echo(json.dumps(result, indent=2))
    elif not dry_run:
        console.print("\n[bold]Summary:[/bold]")
        console.print(f"  Tasks merged: {inserted}")
        console.print(f"  Tombstoned skipped: {resolution['tombstoned_count']}")
        console.print(f"  Status rollbacks fixed: {repairs_applied}")
        console.print(f"  Sessions recovered: {sessions_recovered}")
        if archive_path:
            console.print(f"  Files archived: {len(all_conflict_files)}")
        if freed > 0:
            console.print(f"  Space freed: {format_size(freed)}")
        console.print()
