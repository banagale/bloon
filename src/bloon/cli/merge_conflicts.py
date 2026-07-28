"""Bloon CLI - Merge Dropbox conflict copies of the bloon database.

Detects Dropbox conflict copies of the bloon SQLite database, deduplicates
tasks, merges orphaned tasks into the canonical database, archives conflict
files into a dated zip, and removes the originals.
"""

import json
import logging
import sqlite3
import zipfile
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

import click

from bloon.cli.common import console, format_size, get_db
from bloon.cli.main import main
from bloon.config import get_db_path

logger = logging.getLogger(__name__)

# Columns in the canonical tasks table (order matters for INSERT)
TASKS_COLUMNS = [
    "id", "title", "project", "status", "priority", "due", "defer",
    "owner", "tags", "blocked_by", "parent_id", "description",
    "done_when", "session_id", "session_source", "state_reason",
    "created_in_session", "expectations", "created_at", "updated_at",
    "completed_at", "started_at",
]

SESSIONS_COLUMNS = [
    "id", "task_id", "started_at", "ended_at", "transcript_path",
    "model", "context_used_pct", "total_cost_usd",
]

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


def _get_conflict_tasks(conflict_path: Path) -> list[dict]:
    """Open a conflict DB read-only and extract all tasks.

    Returns list of task dicts. Returns empty list if the DB has no tasks table
    or is unreadable.
    """
    try:
        conn = sqlite3.connect(f"file:{conflict_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error:
        logger.warning("Cannot open conflict DB: %s", conflict_path)
        return []

    try:
        # Check if tasks table exists
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='tasks'"
        )
        if cursor.fetchone() is None:
            return []

        # Get available columns in this conflict DB's tasks table
        cursor = conn.execute("PRAGMA table_info(tasks)")
        available_cols = {row["name"] for row in cursor.fetchall()}

        # Select only columns that exist in this DB
        select_cols = [c for c in TASKS_COLUMNS if c in available_cols]
        if not select_cols or "id" not in available_cols:
            return []

        cursor = conn.execute(f"SELECT {', '.join(select_cols)} FROM tasks")
        tasks = []
        for row in cursor.fetchall():
            task = {}
            for col in select_cols:
                task[col] = row[col]
            # Fill missing columns with None
            for col in TASKS_COLUMNS:
                if col not in task:
                    task[col] = None
            tasks.append(task)
        return tasks
    except sqlite3.Error:
        logger.warning("Error reading tasks from: %s", conflict_path)
        return []
    finally:
        conn.close()


def _get_canonical_task_ids(conn: sqlite3.Connection) -> set[str]:
    """Get all task IDs from canonical DB."""
    cursor = conn.execute("SELECT id FROM tasks")
    return {row["id"] for row in cursor.fetchall()}


def _get_canonical_tasks_by_project(conn: sqlite3.Connection) -> dict[str, list[dict]]:
    """Get canonical tasks grouped by project for similarity checking."""
    cursor = conn.execute("SELECT id, title, status, project FROM tasks")
    by_project: dict[str, list[dict]] = {}
    for row in cursor.fetchall():
        task = dict(row)
        proj = task.get("project", "")
        if proj not in by_project:
            by_project[proj] = []
        by_project[proj].append(task)
    return by_project


def _is_claude_patch_noise(task: dict, canonical_conn: sqlite3.Connection) -> bool:
    """Check if a task is auto-generated claude-patch noise.

    Returns True if the task title contains 'claude-patch' (case-insensitive)
    and the canonical DB has a done task with the exact same title.
    """
    title = task.get("title", "")
    if "claude-patch" not in title.lower():
        return False

    cursor = canonical_conn.execute(
        "SELECT id FROM tasks WHERE title = ? AND status = 'done'",
        (title,),
    )
    return cursor.fetchone() is not None


def _is_stale_duplicate(
    task: dict, canonical_by_project: dict[str, list[dict]]
) -> bool:
    """Check if orphan is a stale duplicate of a done canonical task.

    Returns True if canonical has a task in the same project with >0.95 title
    similarity where the canonical match is done and the orphan is open.
    """
    if task.get("status") != "open":
        return False

    project = task.get("project", "")
    project_tasks = canonical_by_project.get(project, [])
    orphan_title = task.get("title", "")

    for canonical_task in project_tasks:
        if canonical_task.get("status") != "done":
            continue
        ratio = SequenceMatcher(
            None, orphan_title, canonical_task.get("title", "")
        ).ratio()
        if ratio > TITLE_SIMILARITY_THRESHOLD:
            return True

    return False


def _dedup_orphans(
    orphans_by_id: dict[str, list[tuple[dict, Path]]],
) -> dict[str, tuple[dict, Path]]:
    """When the same orphan ID appears in multiple conflict DBs, keep latest.

    Returns dict mapping task_id -> (best_task, source_path).
    """
    best: dict[str, tuple[dict, Path]] = {}
    for task_id, entries in orphans_by_id.items():
        if len(entries) == 1:
            best[task_id] = entries[0]
            continue
        # Pick the one with the latest updated_at
        def sort_key(entry):
            t = entry[0].get("updated_at") or ""
            return t

        entries.sort(key=sort_key, reverse=True)
        best[task_id] = entries[0]
    return best


def _get_canonical_task_statuses(conn: sqlite3.Connection) -> dict[str, dict]:
    """Get task ID -> {status, completed_at} for all canonical tasks."""
    cursor = conn.execute("SELECT id, status, completed_at FROM tasks")
    return {
        row["id"]: {"status": row["status"], "completed_at": row["completed_at"]}
        for row in cursor.fetchall()
    }


def _find_status_rollbacks(
    conflict_dbs: list[Path],
    canonical_statuses: dict[str, dict],
) -> dict[str, dict]:
    """Find tasks marked done in conflict copies but not done in canonical.

    Returns dict mapping task_id -> {title, canonical_status, completed_at, source}.
    When the same task appears in multiple conflict DBs, keeps the one with
    the latest completed_at.
    """
    rollbacks: dict[str, dict] = {}

    for conflict_path in conflict_dbs:
        try:
            conn = sqlite3.connect(f"file:{conflict_path}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
        except sqlite3.Error:
            continue

        try:
            cursor = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='tasks'"
            )
            if cursor.fetchone() is None:
                continue

            cursor = conn.execute(
                "SELECT id, title, status, completed_at FROM tasks"
            )
            for row in cursor.fetchall():
                tid = row["id"]
                if tid not in canonical_statuses:
                    continue  # Orphan, handled separately
                if row["status"] != "done" or not row["completed_at"]:
                    continue
                if canonical_statuses[tid]["status"] == "done":
                    continue  # Already done in canonical

                entry = {
                    "title": row["title"],
                    "canonical_status": canonical_statuses[tid]["status"],
                    "completed_at": row["completed_at"],
                    "source": conflict_path,
                }
                # Dedup: keep latest completed_at
                if tid in rollbacks:
                    if (entry["completed_at"] or "") > (rollbacks[tid]["completed_at"] or ""):
                        rollbacks[tid] = entry
                else:
                    rollbacks[tid] = entry
        except sqlite3.Error:
            logger.warning("Error reading tasks from: %s", conflict_path)
        finally:
            conn.close()

    return rollbacks


def _fix_status_rollbacks(
    canonical_conn: sqlite3.Connection,
    rollbacks: dict[str, dict],
) -> int:
    """Apply status rollback fixes to canonical DB.

    Returns count of tasks updated.
    """
    fixed = 0
    for tid, info in rollbacks.items():
        canonical_conn.execute(
            "UPDATE tasks SET status = 'done', completed_at = ? WHERE id = ?",
            (info["completed_at"], tid),
        )
        fixed += 1
    canonical_conn.commit()
    return fixed


def _get_canonical_session_ids(conn: sqlite3.Connection) -> set[str]:
    """Get all session IDs from canonical DB.

    Returns empty set if sessions table doesn't exist.
    """
    try:
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='sessions'"
        )
        if cursor.fetchone() is None:
            return set()
        cursor = conn.execute("SELECT id FROM sessions")
        return {row["id"] for row in cursor.fetchall()}
    except sqlite3.Error:
        return set()


def _find_missing_sessions(
    conflict_dbs: list[Path],
    canonical_session_ids: set[str],
) -> dict[str, dict]:
    """Find session records in conflict DBs that don't exist in canonical.

    Returns dict mapping session_id -> session dict (with all columns).
    Deduplicates across conflict DBs, keeping the version with the latest
    started_at.
    """
    missing: dict[str, dict] = {}

    for conflict_path in conflict_dbs:
        try:
            conn = sqlite3.connect(f"file:{conflict_path}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
        except sqlite3.Error:
            continue

        try:
            cursor = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='sessions'"
            )
            if cursor.fetchone() is None:
                continue

            # Get available columns
            cursor = conn.execute("PRAGMA table_info(sessions)")
            available_cols = {row["name"] for row in cursor.fetchall()}
            select_cols = [c for c in SESSIONS_COLUMNS if c in available_cols]

            if not select_cols or "id" not in available_cols:
                continue

            cursor = conn.execute(f"SELECT {', '.join(select_cols)} FROM sessions")
            for row in cursor.fetchall():
                sid = row["id"]
                if sid in canonical_session_ids:
                    continue

                session = {}
                for col in select_cols:
                    session[col] = row[col]
                # Fill missing columns with None
                for col in SESSIONS_COLUMNS:
                    if col not in session:
                        session[col] = None

                # Dedup: keep latest started_at
                if sid in missing:
                    if (session.get("started_at") or "") > (missing[sid].get("started_at") or ""):
                        missing[sid] = session
                else:
                    missing[sid] = session
        except sqlite3.Error:
            logger.warning("Error reading sessions from: %s", conflict_path)
        finally:
            conn.close()

    return missing


def _merge_sessions(
    canonical_conn: sqlite3.Connection,
    sessions: list[dict],
) -> int:
    """Insert missing sessions into canonical DB.

    Returns count of sessions inserted. Uses INSERT OR IGNORE for idempotency.
    """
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

    canonical_conn.commit()
    return inserted


def _get_canonical_attachment_count(conn: sqlite3.Connection) -> int:
    """Get count of attachments in canonical DB.

    Returns 0 if attachments table doesn't exist.
    """
    try:
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='task_attachments'"
        )
        if cursor.fetchone() is None:
            return 0
        cursor = conn.execute("SELECT COUNT(*) FROM task_attachments")
        return cursor.fetchone()[0]
    except sqlite3.Error:
        return 0


def _check_attachment_gaps(
    conflict_dbs: list[Path],
    canonical_count: int,
) -> list[dict]:
    """Check if any conflict DB has more attachments than canonical.

    Returns list of warning dicts: {file, conflict_count, canonical_count}.
    """
    warnings: list[dict] = []

    for conflict_path in conflict_dbs:
        try:
            conn = sqlite3.connect(f"file:{conflict_path}?mode=ro", uri=True)
        except sqlite3.Error:
            continue

        try:
            cursor = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='task_attachments'"
            )
            if cursor.fetchone() is None:
                continue
            cursor = conn.execute("SELECT COUNT(*) FROM task_attachments")
            conflict_count = cursor.fetchone()[0]
            if conflict_count > canonical_count:
                warnings.append({
                    "file": conflict_path.name,
                    "conflict_count": conflict_count,
                    "canonical_count": canonical_count,
                })
        except sqlite3.Error:
            pass
        finally:
            conn.close()

    return warnings


def _merge_tasks(
    canonical_conn: sqlite3.Connection, tasks: list[dict]
) -> tuple[int, int]:
    """Insert tasks into canonical DB.

    Returns (inserted_count, skipped_count).
    Uses INSERT OR IGNORE for idempotency.
    """
    inserted = 0
    skipped = 0
    placeholders = ", ".join(["?"] * len(TASKS_COLUMNS))
    cols = ", ".join(TASKS_COLUMNS)
    sql = f"INSERT OR IGNORE INTO tasks ({cols}) VALUES ({placeholders})"

    # A recovered row carries the source DB's updated_at, which is older than
    # this machine's push watermark, so cloud sync would never select it and
    # the recovery would stay local forever. Stamp it as changed now. The
    # AFTER UPDATE trigger cannot do this: an INSERT is not an update, and
    # stamping every insert would clobber the timestamps a pull must preserve.
    merged_at = datetime.now().isoformat()
    for task in tasks:
        values = [
            merged_at if col == "updated_at" else task.get(col)
            for col in TASKS_COLUMNS
        ]
        cursor = canonical_conn.execute(sql, values)
        if cursor.rowcount > 0:
            inserted += 1
        else:
            skipped += 1

    canonical_conn.commit()
    return inserted, skipped


def _archive_files(
    db_dir: Path, files: list[Path], date_str: str
) -> tuple[Path | None, int]:
    """Create a zip archive of conflict files.

    Returns (archive_path, archive_size) or (None, 0) on failure.
    """
    archive_name = f"bloon-conflict-archive-{date_str}.zip"
    archive_path = db_dir / archive_name

    # Handle existing archive (append a counter)
    counter = 1
    while archive_path.exists():
        counter += 1
        archive_name = f"bloon-conflict-archive-{date_str}-{counter}.zip"
        archive_path = db_dir / archive_name

    try:
        with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in files:
                zf.write(f, f.name)

        # Verify the archive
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
@click.option("--dry-run", is_flag=True, help="Preview without making changes.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
@click.option("--no-archive", is_flag=True, help="Skip archiving conflict files.")
@click.option("--no-cleanup", is_flag=True, help="Skip removing originals after archive.")
def merge_conflicts(dry_run, as_json, no_archive, no_cleanup):
    """Detect and merge Dropbox conflict copies of the bloon database."""
    db_path = get_db_path()
    db_dir = db_path.parent
    canonical_name = db_path.name

    if not as_json:
        console.print(f"\nScanning {db_dir}/ for conflict copies...")

    # Step 1: Find conflict files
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
            f"Found {len(conflict_dbs)} conflict database(s), "
            f"{len(conflict_logs)} conflict log(s)"
        )

    # Step 2: Get canonical state
    canonical_conn = get_db()
    try:
        _run_merge(
            canonical_conn, db_dir, conflict_dbs, conflict_logs,
            all_conflict_files, dry_run, as_json, no_archive, no_cleanup,
        )
    finally:
        canonical_conn.close()


def _run_merge(
    canonical_conn, db_dir, conflict_dbs, conflict_logs,
    all_conflict_files, dry_run, as_json, no_archive, no_cleanup,
):
    """Core merge logic, called with a connection that will be closed by caller."""
    canonical_ids = _get_canonical_task_ids(canonical_conn)
    canonical_count = len(canonical_ids)
    canonical_by_project = _get_canonical_tasks_by_project(canonical_conn)

    # Step 3: Scan conflict DBs for orphans
    # orphans_by_id maps task_id -> list of (task_dict, source_path)
    orphans_by_id: dict[str, list[tuple[dict, Path]]] = {}
    total_conflict_tasks = 0

    for conflict_path in conflict_dbs:
        tasks = _get_conflict_tasks(conflict_path)
        total_conflict_tasks += len(tasks)
        for task in tasks:
            tid = task.get("id")
            if tid and tid not in canonical_ids:
                if tid not in orphans_by_id:
                    orphans_by_id[tid] = []
                orphans_by_id[tid].append((task, conflict_path))

    # Step 4: Dedup across conflict DBs
    best_orphans = _dedup_orphans(orphans_by_id)

    # Step 5: Filter noise and stale duplicates
    noise_count = 0
    stale_count = 0
    clean_tasks = []

    for task_id, (task, source) in best_orphans.items():
        if _is_claude_patch_noise(task, canonical_conn):
            noise_count += 1
            continue
        if _is_stale_duplicate(task, canonical_by_project):
            stale_count += 1
            continue
        clean_tasks.append(task)

    if not as_json:
        console.print("\nAnalyzing tasks...")
        console.print(f"  Canonical: {canonical_count:,} tasks")
        console.print(f"  Conflicts scanned: {len(conflict_dbs)} database(s)")
        console.print(f"  Orphaned tasks found: {len(best_orphans)}")
        console.print("\nDedup results:")
        console.print(f"  Auto-generated noise: {noise_count} (skipped)")
        console.print(f"  Stale (superseded): {stale_count} (skipped)")
        console.print(f"  Clean tasks to merge: {len(clean_tasks)}")

    # Step 6: Merge orphaned tasks
    inserted = 0
    merge_skipped = 0
    if clean_tasks and not dry_run:
        if not as_json:
            console.print(f"\nMerging {len(clean_tasks)} task(s) into canonical...")
        inserted, merge_skipped = _merge_tasks(canonical_conn, clean_tasks)
        if not as_json:
            console.print(f"  Inserted: {inserted}")
            console.print(f"  Skipped (already exist): {merge_skipped}")
    elif clean_tasks and dry_run:
        inserted = len(clean_tasks)
        merge_skipped = 0
        if not as_json:
            console.print(
                f"\n[yellow]Dry run:[/yellow] Would merge {len(clean_tasks)} task(s)"
            )

    # Step 6b: Detect and fix status rollbacks
    canonical_statuses = _get_canonical_task_statuses(canonical_conn)
    rollbacks = _find_status_rollbacks(conflict_dbs, canonical_statuses)
    rollbacks_fixed = 0

    if rollbacks:
        if not as_json:
            console.print(f"\nStatus rollbacks detected: {len(rollbacks)}")
            for tid, info in rollbacks.items():
                console.print(
                    f"  {tid}: {info['title']} "
                    f"(canonical={info['canonical_status']}, conflict=done)"
                )

        if not dry_run:
            rollbacks_fixed = _fix_status_rollbacks(canonical_conn, rollbacks)
            if not as_json:
                console.print(f"  Fixed: {rollbacks_fixed}")
        else:
            rollbacks_fixed = len(rollbacks)
            if not as_json:
                console.print(
                    f"  [yellow]Dry run:[/yellow] Would fix {len(rollbacks)} rollback(s)"
                )

    # Step 6c: Recover missing sessions
    canonical_session_ids = _get_canonical_session_ids(canonical_conn)
    missing_sessions = _find_missing_sessions(conflict_dbs, canonical_session_ids)
    sessions_recovered = 0

    if missing_sessions:
        if not as_json:
            console.print(f"\nMissing sessions found: {len(missing_sessions)}")

        if not dry_run:
            sessions_recovered = _merge_sessions(
                canonical_conn, list(missing_sessions.values())
            )
            if not as_json:
                console.print(f"  Recovered: {sessions_recovered}")
        else:
            sessions_recovered = len(missing_sessions)
            if not as_json:
                console.print(
                    f"  [yellow]Dry run:[/yellow] Would recover "
                    f"{len(missing_sessions)} session(s)"
                )

    # Step 6d: Check attachment gaps (informational only)
    canonical_attachment_count = _get_canonical_attachment_count(canonical_conn)
    attachment_warnings = _check_attachment_gaps(conflict_dbs, canonical_attachment_count)

    if attachment_warnings and not as_json:
        console.print("\nAttachment warnings:")
        for warn in attachment_warnings:
            console.print(
                f"  {warn['file']}: {warn['conflict_count']} attachments "
                f"vs {warn['canonical_count']} in canonical"
            )

    # Step 7: Archive
    archive_path = None
    archive_size = 0
    date_str = datetime.now().strftime("%Y-%m-%d")

    if all_conflict_files and not no_archive and not dry_run:
        if not as_json:
            console.print(f"\nArchiving {len(all_conflict_files)} conflict file(s)...")
        archive_path, archive_size = _archive_files(
            db_dir, all_conflict_files, date_str
        )
        if archive_path and not as_json:
            console.print(f"  Created: {archive_path.name} ({format_size(archive_size)})")
            console.print("  Verified: OK")
    elif all_conflict_files and not no_archive and dry_run:
        if not as_json:
            console.print(
                f"\n[yellow]Dry run:[/yellow] Would archive "
                f"{len(all_conflict_files)} file(s)"
            )

    # Step 8: Cleanup
    freed = 0
    if all_conflict_files and not no_cleanup and not dry_run:
        # Only cleanup if archive was created, or user explicitly opted out
        if no_archive and not archive_path and not as_json:
            console.print(
                "\n[yellow]Warning:[/yellow] Removing conflict files with no archive backup "
                "(--no-archive was set)"
            )
        if archive_path or no_archive:
            if not as_json:
                console.print(
                    f"\nRemoving {len(all_conflict_files)} original conflict file(s)..."
                )
            freed = _remove_files(all_conflict_files)
            if not as_json:
                console.print(f"  Freed: {format_size(freed)}")
    elif all_conflict_files and not no_cleanup and dry_run:
        freed = sum(f.stat().st_size for f in all_conflict_files if f.exists())
        if not as_json:
            console.print(
                f"\n[yellow]Dry run:[/yellow] Would remove "
                f"{len(all_conflict_files)} file(s), freeing {format_size(freed)}"
            )

    # Summary
    skipped_total = noise_count + stale_count
    result = {
        "status": "dry_run" if dry_run else "complete",
        "dir": str(db_dir),
        "canonical_tasks": canonical_count,
        "conflict_dbs": len(conflict_dbs),
        "conflict_logs": len(conflict_logs),
        "orphans_found": len(best_orphans),
        "noise_skipped": noise_count,
        "stale_skipped": stale_count,
        "tasks_merged": inserted,
        "tasks_already_existed": merge_skipped,
        "status_rollbacks_fixed": rollbacks_fixed,
        "sessions_recovered": sessions_recovered,
        "attachment_warnings": attachment_warnings,
        "files_archived": len(all_conflict_files) if archive_path else 0,
        "archive_name": archive_path.name if archive_path else None,
        "archive_size": archive_size,
        "files_removed": len(all_conflict_files) if freed > 0 else 0,
        "space_freed": freed,
    }

    if as_json:
        click.echo(json.dumps(result, indent=2))
    elif not dry_run:
        console.print("\n[bold]Summary:[/bold]")
        console.print(f"  Tasks merged: {inserted}")
        console.print(
            f"  Tasks skipped: {skipped_total} "
            f"({noise_count} noise, {stale_count} stale)"
        )
        console.print(f"  Status rollbacks fixed: {rollbacks_fixed}")
        console.print(f"  Sessions recovered: {sessions_recovered}")
        if archive_path:
            console.print(f"  Files archived: {len(all_conflict_files)}")
        if freed > 0:
            console.print(f"  Space freed: {format_size(freed)}")
        console.print()
