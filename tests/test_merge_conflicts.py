"""Tests for bloon merge-conflicts command."""

import json
import sqlite3
import tempfile
import zipfile
from pathlib import Path

from click.testing import CliRunner

from bloon.cli import main
from bloon.db import create_project, create_task, get_connection, init_db


def _setup_canonical(tmpdir: str, tasks: list[dict] | None = None) -> Path:
    """Create a canonical bloon.db in tmpdir with optional tasks.

    Returns the path to the DB file.
    """
    db_path = Path(tmpdir) / "bloon.db"
    conn = get_connection(db_path)
    init_db(conn)

    # Create a default project
    create_project(conn, "test-project", "tp")

    if tasks:
        for task in tasks:
            create_task(
                conn,
                id=task["id"],
                title=task["title"],
                project=task.get("project", "test-project"),
                status=task.get("status", "open"),
                priority=task.get("priority", 2),
            )

    conn.close()
    return db_path


def _create_conflict_db(
    tmpdir: str,
    filename: str,
    tasks: list[dict],
) -> Path:
    """Create a conflict copy database with the given tasks.

    Returns the path to the conflict DB.
    """
    conflict_path = Path(tmpdir) / filename
    conn = sqlite3.connect(conflict_path)
    conn.execute("""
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
            started_at DATETIME
        )
    """)

    for task in tasks:
        cols = list(task.keys())
        placeholders = ", ".join(["?"] * len(cols))
        col_names = ", ".join(cols)
        conn.execute(
            f"INSERT INTO tasks ({col_names}) VALUES ({placeholders})",
            list(task.values()),
        )
    conn.commit()
    conn.close()
    return conflict_path


def _create_conflict_log(tmpdir: str, filename: str) -> Path:
    """Create a conflict log file."""
    log_path = Path(tmpdir) / filename
    log_path.write_text("some error log content\n")
    return log_path


class TestNoConflicts:
    """Test when no conflict files exist."""

    def test_no_conflicts_exits_cleanly(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(tmpdir)
            env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["merge-conflicts"], env=env)
            assert result.exit_code == 0
            assert "Nothing to do" in result.output

    def test_no_conflicts_json(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(tmpdir)
            env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["merge-conflicts", "--json"], env=env)
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data["status"] == "no_conflicts"


class TestSingleConflictWithOrphans:
    """Test merging a single conflict DB with unique tasks."""

    def test_orphans_get_merged(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            # Canonical has tp-1 and tp-2
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                    {"id": "tp-2", "title": "Task 2"},
                ],
            )

            # Conflict has tp-1 (dupe) + tp-3, tp-4 (orphans)
            _create_conflict_db(
                tmpdir,
                "bloon (User A's conflicted copy 2026-03-30).db",
                [
                    {"id": "tp-1", "title": "Task 1", "project": "test-project"},
                    {"id": "tp-3", "title": "Orphan task 3", "project": "test-project"},
                    {"id": "tp-4", "title": "Orphan task 4", "project": "test-project"},
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--apply", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            assert "Merged 2 task(s)" in result.output

            # Verify tasks are in canonical
            conn = get_connection(db_path)
            cursor = conn.execute("SELECT id FROM tasks ORDER BY id")
            ids = [row["id"] for row in cursor.fetchall()]
            conn.close()
            assert "tp-3" in ids
            assert "tp-4" in ids

    def test_orphans_json_output(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )

            _create_conflict_db(
                tmpdir,
                "bloon (User A's conflicted copy 2026-03-30).db",
                [
                    {"id": "tp-1", "title": "Task 1", "project": "test-project"},
                    {"id": "tp-5", "title": "New task", "project": "test-project"},
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--json", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data["tasks_merged"] == 1
            assert data["orphans_found"] == 1


class TestConflictWithOnlyDupes:
    """Test when conflict DB only contains tasks already in canonical."""

    def test_all_dupes_nothing_merged(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                    {"id": "tp-2", "title": "Task 2"},
                ],
            )

            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {"id": "tp-1", "title": "Task 1", "project": "test-project"},
                    {"id": "tp-2", "title": "Task 2", "project": "test-project"},
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main, ["merge-conflicts", "--no-archive", "--no-cleanup"], env=env
            )
            assert result.exit_code == 0
            assert "Orphaned tasks found: 0" in result.output
            assert "Clean tasks to merge: 0" in result.output


class TestMixedConflicts:
    """Test mixed scenario: orphans, dupes, suspected noise, and near-dupes.

    Under the data-safety contract, suspected noise and near-duplicates are
    reported but still merged by default (no silent deletion of distinct
    tasks). --drop-similar is the explicit opt-in to skip them.
    """

    def _canonical_and_conflict(self, tmpdir):
        db_path = _setup_canonical(
            tmpdir,
            tasks=[
                {"id": "tp-1", "title": "Task 1"},
                {
                    "id": "tp-2",
                    "title": "claude-patch: auto fix lint",
                    "status": "done",
                },
                {
                    "id": "tp-3",
                    "title": "Implement feature X",
                    "status": "done",
                },
            ],
        )
        _create_conflict_db(
            tmpdir,
            "bloon (User A's conflicted copy 2026-03-30).db",
            [
                # Dupe of tp-1 (not an orphan)
                {"id": "tp-1", "title": "Task 1", "project": "test-project"},
                # Suspected noise: claude-patch matching a done canonical title
                {
                    "id": "tp-10",
                    "title": "claude-patch: auto fix lint",
                    "project": "test-project",
                    "status": "open",
                },
                # Suspected duplicate: nearly identical to done tp-3
                {
                    "id": "tp-11",
                    "title": "Implement feature X",
                    "project": "test-project",
                    "status": "open",
                },
                # Clean orphan
                {
                    "id": "tp-12",
                    "title": "Brand new task",
                    "project": "test-project",
                    "status": "open",
                },
            ],
        )
        return db_path

    def test_suspected_are_reported_but_still_merged(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = self._canonical_and_conflict(tmpdir)
            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--apply", "--json", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data["suspected_noise"] == ["tp-10"]
            # tp-11 is a near-duplicate; tp-10's title also matches a done row
            assert "tp-11" in data["suspected_duplicates"]
            # All three orphans merged (nothing silently dropped)
            assert data["tasks_merged"] == 3

            conn = get_connection(db_path)
            for tid in ("tp-10", "tp-11", "tp-12"):
                assert (
                    conn.execute("SELECT 1 FROM tasks WHERE id = ?", (tid,)).fetchone() is not None
                )
            conn.close()

    def test_drop_similar_skips_suspected(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = self._canonical_and_conflict(tmpdir)
            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                [
                    "merge-conflicts",
                    "--apply",
                    "--drop-similar",
                    "--json",
                    "--no-archive",
                    "--no-cleanup",
                ],
                env=env,
            )
            assert result.exit_code == 0
            data = json.loads(result.output)
            # Only the clean orphan merged; suspected ones skipped
            assert data["tasks_merged"] == 1

            conn = get_connection(db_path)
            assert conn.execute("SELECT 1 FROM tasks WHERE id = 'tp-12'").fetchone() is not None
            assert conn.execute("SELECT 1 FROM tasks WHERE id = 'tp-10'").fetchone() is None
            assert conn.execute("SELECT 1 FROM tasks WHERE id = 'tp-11'").fetchone() is None
            conn.close()


class TestDryRun:
    """Test dry-run mode makes no changes."""

    def test_dry_run_no_changes(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )

            conflict_path = _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {"id": "tp-1", "title": "Task 1", "project": "test-project"},
                    {"id": "tp-20", "title": "New orphan", "project": "test-project"},
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(main, ["merge-conflicts", "--dry-run"], env=env)
            assert result.exit_code == 0
            assert "Dry run" in result.output
            assert "Would merge 1 task" in result.output

            # Verify no merge happened
            conn = get_connection(db_path)
            cursor = conn.execute("SELECT id FROM tasks WHERE id = 'tp-20'")
            assert cursor.fetchone() is None
            conn.close()

            # Verify conflict file still exists
            assert conflict_path.exists()

    def test_dry_run_json(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )

            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {"id": "tp-30", "title": "New task", "project": "test-project"},
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(main, ["merge-conflicts", "--dry-run", "--json"], env=env)
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data["status"] == "dry_run"
            assert data["tasks_merged"] == 1


class TestIdempotent:
    """Test that running merge-conflicts twice produces same result."""

    def test_second_run_finds_nothing(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )

            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {"id": "tp-1", "title": "Task 1", "project": "test-project"},
                    {"id": "tp-50", "title": "Orphan", "project": "test-project"},
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}

            # First run: merge + archive + cleanup
            result1 = runner.invoke(main, ["merge-conflicts", "--apply"], env=env)
            assert result1.exit_code == 0
            assert "Merged 1 task(s)" in result1.output

            # Second run: nothing to do
            result2 = runner.invoke(main, ["merge-conflicts", "--apply"], env=env)
            assert result2.exit_code == 0
            assert "Nothing to do" in result2.output


class TestArchiveAndCleanup:
    """Test archiving and cleanup of conflict files."""

    def test_archive_created(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )

            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {"id": "tp-60", "title": "Orphan", "project": "test-project"},
                ],
            )

            _create_conflict_log(
                tmpdir,
                "errors (User A's conflicted copy 2026-03-30).log",
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(main, ["merge-conflicts", "--apply", "--no-cleanup"], env=env)
            assert result.exit_code == 0
            assert "Archiving" in result.output
            assert "Verified: OK" in result.output

            # Check archive exists
            archives = list(Path(tmpdir).glob("bloon-conflict-archive-*.zip"))
            assert len(archives) == 1

            # Verify archive contents
            with zipfile.ZipFile(archives[0], "r") as zf:
                names = zf.namelist()
                assert any("conflicted" in n and n.endswith(".db") for n in names)
                assert any("conflicted" in n and n.endswith(".log") for n in names)

    def test_cleanup_removes_files(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )

            conflict_path = _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {"id": "tp-70", "title": "Orphan", "project": "test-project"},
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(main, ["merge-conflicts", "--apply"], env=env)
            assert result.exit_code == 0
            assert "Removing" in result.output
            assert "Freed:" in result.output

            # Conflict file should be gone
            assert not conflict_path.exists()
            # Archive should exist
            archives = list(Path(tmpdir).glob("bloon-conflict-archive-*.zip"))
            assert len(archives) == 1

    def test_no_archive_flag(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )

            conflict_path = _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {"id": "tp-80", "title": "Orphan", "project": "test-project"},
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main, ["merge-conflicts", "--no-archive", "--no-cleanup"], env=env
            )
            assert result.exit_code == 0

            # No archive created
            archives = list(Path(tmpdir).glob("bloon-conflict-archive-*.zip"))
            assert len(archives) == 0

            # Conflict file still exists (--no-cleanup)
            assert conflict_path.exists()


class TestOlderSchemaConflict:
    """Test handling conflict DBs with fewer columns (older schema)."""

    def test_fewer_columns_merged(self):
        """Conflict DB missing newer columns should still merge."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )

            # Create a conflict DB with only basic columns
            conflict_path = Path(tmpdir) / "bloon (conflicted copy 2026-01-01).db"
            conn = sqlite3.connect(conflict_path)
            conn.execute("""
                CREATE TABLE tasks (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    project TEXT NOT NULL,
                    status TEXT DEFAULT 'open',
                    priority INTEGER DEFAULT 2,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.execute(
                "INSERT INTO tasks (id, title, project) VALUES (?, ?, ?)",
                ("tp-90", "Old schema task", "test-project"),
            )
            conn.commit()
            conn.close()

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--apply", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            assert "Merged 1 task(s)" in result.output

            # Verify it was merged and given a uuid despite the old schema
            conn = get_connection(db_path)
            cursor = conn.execute("SELECT id, title, uuid FROM tasks WHERE id = 'tp-90'")
            row = cursor.fetchone()
            assert row is not None
            assert row["title"] == "Old schema task"
            assert row["uuid"]  # minted during merge
            conn.close()


class TestMultipleConflictDBs:
    """Test deduplication across multiple conflict DBs."""

    def test_latest_updated_at_wins(self):
        """Same orphan ID in two conflict DBs: keep latest updated_at."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )

            # Conflict 1: older version of tp-100
            _create_conflict_db(
                tmpdir,
                "bloon (User's conflicted copy 2026-03-28).db",
                [
                    {
                        "id": "tp-100",
                        "title": "Old version of task",
                        "project": "test-project",
                        "updated_at": "2026-03-28T10:00:00",
                    },
                ],
            )

            # Conflict 2: newer version of tp-100
            _create_conflict_db(
                tmpdir,
                "bloon (User's conflicted copy 2026-03-30).db",
                [
                    {
                        "id": "tp-100",
                        "title": "New version of task",
                        "project": "test-project",
                        "updated_at": "2026-03-30T12:00:00",
                    },
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--apply", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            assert "Merged 1 task(s)" in result.output

            # Verify the newer version was kept
            conn = get_connection(db_path)
            cursor = conn.execute("SELECT title FROM tasks WHERE id = 'tp-100'")
            row = cursor.fetchone()
            assert row is not None
            assert row["title"] == "New version of task"
            conn.close()


class TestConflictSelectionAndStatePreservation:
    """Regression tests for conflict-file selection and task state preservation."""

    def test_backup_db_is_not_treated_as_conflict(self):
        """Non-conflict .db files (backups, manual copies) should be ignored."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Canonical task"},
                ],
            )

            # Create a backup DB (should be ignored)
            backup_path = _create_conflict_db(
                tmpdir,
                "bloon_backup_20260330_120000.db",
                [{"id": "tp-900", "title": "Backup-only task", "project": "test-project"}],
            )

            # Create an actual conflict copy (should be processed)
            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [{"id": "tp-901", "title": "Conflict-only task", "project": "test-project"}],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--apply", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0

            conn = get_connection(db_path)
            # Conflict task should be merged
            assert conn.execute("SELECT 1 FROM tasks WHERE id = 'tp-901'").fetchone() is not None
            # Backup task should NOT be merged
            assert conn.execute("SELECT 1 FROM tasks WHERE id = 'tp-900'").fetchone() is None
            conn.close()
            # Backup file should still exist
            assert backup_path.exists()

    def test_started_at_is_preserved_for_in_progress_tasks(self):
        """Recovered in_progress tasks should preserve their started_at timestamp."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(tmpdir)
            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {
                        "id": "tp-910",
                        "title": "Recovered in-progress task",
                        "project": "test-project",
                        "status": "in_progress",
                        "started_at": "2026-03-30T09:00:00",
                    }
                ],
            )
            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--apply", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            conn = get_connection(db_path)
            row = conn.execute(
                "SELECT status, started_at FROM tasks WHERE id = 'tp-910'"
            ).fetchone()
            conn.close()
            assert row["status"] == "in_progress"
            assert row["started_at"] == "2026-03-30T09:00:00"


def _add_sessions_table(db_path: Path, sessions: list[dict] | None = None) -> None:
    """Add a sessions table to an existing database and optionally insert rows."""
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY,
            task_id TEXT,
            started_at DATETIME,
            ended_at DATETIME,
            transcript_path TEXT,
            model TEXT,
            context_used_pct REAL,
            total_cost_usd REAL
        )
    """)
    if sessions:
        for s in sessions:
            cols = list(s.keys())
            placeholders = ", ".join(["?"] * len(cols))
            col_names = ", ".join(cols)
            conn.execute(
                f"INSERT INTO sessions ({col_names}) VALUES ({placeholders})",
                list(s.values()),
            )
    conn.commit()
    conn.close()


def _add_task_attachments_table(db_path: Path, count: int = 0) -> None:
    """Add a task_attachments table to an existing database with dummy rows."""
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS task_attachments (
            task_id TEXT NOT NULL,
            hash TEXT NOT NULL,
            label TEXT,
            filename TEXT,
            mime_type TEXT,
            added_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (task_id, hash)
        )
    """)
    for i in range(count):
        conn.execute(
            "INSERT INTO task_attachments (task_id, hash) VALUES (?, ?)",
            (f"tp-{i}", f"hash-{i}"),
        )
    conn.commit()
    conn.close()


class TestStatusRollbacks:
    """Test detection and fixing of status rollbacks."""

    def test_rollback_detected_and_fixed(self):
        """Task done in conflict but open in canonical should be fixed."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            # Canonical has tp-1 as open
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )

            # Conflict has tp-1 as done, updated more recently than canonical
            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {
                        "id": "tp-1",
                        "title": "Task 1",
                        "project": "test-project",
                        "status": "done",
                        "completed_at": "2026-03-30T14:00:00",
                        "updated_at": "2027-01-01T00:00:00",
                    }
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--apply", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            assert "Status rollbacks fixed: 1" in result.output

            # Verify canonical task is now done
            conn = get_connection(db_path)
            row = conn.execute(
                "SELECT status, completed_at FROM tasks WHERE id = 'tp-1'"
            ).fetchone()
            # A provenance activity row naming the conflict file was written
            activity = conn.execute(
                "SELECT note FROM task_activity WHERE task_id = 'tp-1' "
                "AND event_type = 'status_changed'"
            ).fetchone()
            conn.close()
            assert row["status"] == "done"
            assert row["completed_at"] == "2026-03-30T14:00:00"
            assert activity is not None
            assert "conflicted copy" in activity["note"]

    def test_rollback_json_output(self):
        """JSON output should include status_rollbacks_fixed count."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                    {"id": "tp-2", "title": "Task 2"},
                ],
            )

            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {
                        "id": "tp-1",
                        "title": "Task 1",
                        "project": "test-project",
                        "status": "done",
                        "completed_at": "2026-03-30T14:00:00",
                        "updated_at": "2027-01-01T00:00:00",
                    },
                    {
                        "id": "tp-2",
                        "title": "Task 2",
                        "project": "test-project",
                        "status": "done",
                        "completed_at": "2026-03-30T15:00:00",
                        "updated_at": "2027-01-01T00:00:00",
                    },
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--apply", "--json", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data["status_rollbacks_fixed"] == 2

    def test_no_rollback_when_already_done(self):
        """Task done in both canonical and conflict should not be a rollback."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1", "status": "done"},
                ],
            )

            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {
                        "id": "tp-1",
                        "title": "Task 1",
                        "project": "test-project",
                        "status": "done",
                        "completed_at": "2026-03-30T14:00:00",
                    }
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--json", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data["status_rollbacks_fixed"] == 0

    def test_no_rollback_without_completed_at(self):
        """Conflict task marked done but without completed_at should be ignored."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )

            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {
                        "id": "tp-1",
                        "title": "Task 1",
                        "project": "test-project",
                        "status": "done",
                        # No completed_at
                    }
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--json", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data["status_rollbacks_fixed"] == 0


class TestMissingSessions:
    """Test detection and recovery of missing session records."""

    def test_missing_sessions_recovered(self):
        """Sessions in conflict but not in canonical should be recovered."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )
            # Add sessions table to canonical with one session
            _add_sessions_table(
                db_path,
                sessions=[
                    {"id": "sess-1", "task_id": "tp-1", "started_at": "2026-03-29T10:00:00"},
                ],
            )

            # Conflict has sess-1 (existing) + sess-2 (missing)
            conflict_path = _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [{"id": "tp-1", "title": "Task 1", "project": "test-project"}],
            )
            _add_sessions_table(
                conflict_path,
                sessions=[
                    {"id": "sess-1", "task_id": "tp-1", "started_at": "2026-03-29T10:00:00"},
                    {
                        "id": "sess-2",
                        "task_id": "tp-1",
                        "started_at": "2026-03-30T09:00:00",
                        "model": "claude-opus-4-20250514",
                    },
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--apply", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            assert "Sessions recovered: 1" in result.output

            # Verify session is in canonical
            conn = get_connection(db_path)
            row = conn.execute("SELECT id, model FROM sessions WHERE id = 'sess-2'").fetchone()
            conn.close()
            assert row is not None
            assert row["model"] == "claude-opus-4-20250514"

    def test_missing_sessions_json_output(self):
        """JSON output should include sessions_recovered count."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )
            _add_sessions_table(db_path)

            conflict_path = _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [{"id": "tp-1", "title": "Task 1", "project": "test-project"}],
            )
            _add_sessions_table(
                conflict_path,
                sessions=[
                    {"id": "sess-10", "task_id": "tp-1", "started_at": "2026-03-30T09:00:00"},
                    {"id": "sess-11", "task_id": "tp-1", "started_at": "2026-03-30T10:00:00"},
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--json", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data["sessions_recovered"] == 2

    def test_no_missing_sessions_when_all_present(self):
        """If canonical already has all sessions, count should be 0."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )
            _add_sessions_table(
                db_path,
                sessions=[
                    {"id": "sess-1", "task_id": "tp-1", "started_at": "2026-03-29T10:00:00"},
                ],
            )

            conflict_path = _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [{"id": "tp-1", "title": "Task 1", "project": "test-project"}],
            )
            _add_sessions_table(
                conflict_path,
                sessions=[
                    {"id": "sess-1", "task_id": "tp-1", "started_at": "2026-03-29T10:00:00"},
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--json", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data["sessions_recovered"] == 0

    def test_sessions_dedup_across_conflict_dbs(self):
        """Same missing session in two conflict DBs should only be counted once."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )
            _add_sessions_table(db_path)

            # Both conflicts have the same missing session
            for name in [
                "bloon (User's conflicted copy 2026-03-28).db",
                "bloon (User's conflicted copy 2026-03-30).db",
            ]:
                conflict_path = _create_conflict_db(
                    tmpdir,
                    name,
                    [{"id": "tp-1", "title": "Task 1", "project": "test-project"}],
                )
                _add_sessions_table(
                    conflict_path,
                    sessions=[
                        {"id": "sess-dup", "task_id": "tp-1", "started_at": "2026-03-28T09:00:00"},
                    ],
                )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--json", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data["sessions_recovered"] == 1


class TestAttachmentGaps:
    """Test attachment gap warnings."""

    def test_attachment_gap_warning(self):
        """Conflict DB with more attachments than canonical should warn."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )
            _add_task_attachments_table(db_path, count=2)

            conflict_path = _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [{"id": "tp-1", "title": "Task 1", "project": "test-project"}],
            )
            _add_task_attachments_table(conflict_path, count=5)

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            assert "Attachment warnings:" in result.output
            assert "5 attachments" in result.output

    def test_attachment_gap_json_output(self):
        """JSON output should include attachment_warnings list."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )
            _add_task_attachments_table(db_path, count=1)

            conflict_path = _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [{"id": "tp-1", "title": "Task 1", "project": "test-project"}],
            )
            _add_task_attachments_table(conflict_path, count=3)

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--json", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert len(data["attachment_warnings"]) == 1
            assert data["attachment_warnings"][0]["conflict_count"] == 3
            assert data["attachment_warnings"][0]["canonical_count"] == 1

    def test_no_attachment_gap_when_equal(self):
        """No warning when conflict has same or fewer attachments."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )
            _add_task_attachments_table(db_path, count=3)

            conflict_path = _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [{"id": "tp-1", "title": "Task 1", "project": "test-project"}],
            )
            _add_task_attachments_table(conflict_path, count=2)

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--json", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert len(data["attachment_warnings"]) == 0


class TestDryRunNewChecks:
    """Test dry-run mode for the new reconciliation checks."""

    def test_dry_run_shows_rollbacks_without_fixing(self):
        """Dry run should report rollbacks but not apply fixes."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )

            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {
                        "id": "tp-1",
                        "title": "Task 1",
                        "project": "test-project",
                        "status": "done",
                        "completed_at": "2026-03-30T14:00:00",
                        "updated_at": "2027-01-01T00:00:00",
                    }
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--dry-run", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            assert "Would fix 1 rollback" in result.output

            # Verify canonical task is still open
            conn = get_connection(db_path)
            row = conn.execute("SELECT status FROM tasks WHERE id = 'tp-1'").fetchone()
            conn.close()
            assert row["status"] == "open"

    def test_dry_run_shows_sessions_without_recovering(self):
        """Dry run should report missing sessions but not insert them."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )
            _add_sessions_table(db_path)

            conflict_path = _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [{"id": "tp-1", "title": "Task 1", "project": "test-project"}],
            )
            _add_sessions_table(
                conflict_path,
                sessions=[
                    {"id": "sess-dry", "task_id": "tp-1", "started_at": "2026-03-30T09:00:00"},
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--dry-run", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            assert "Would recover 1 session" in result.output

            # Verify session was NOT inserted
            conn = get_connection(db_path)
            row = conn.execute("SELECT id FROM sessions WHERE id = 'sess-dry'").fetchone()
            conn.close()
            assert row is None

    def test_dry_run_json_includes_new_fields(self):
        """Dry run JSON output should include new reconciliation fields."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )
            _add_sessions_table(db_path)

            conflict_path = _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {
                        "id": "tp-1",
                        "title": "Task 1",
                        "project": "test-project",
                        "status": "done",
                        "completed_at": "2026-03-30T14:00:00",
                        "updated_at": "2027-01-01T00:00:00",
                    },
                ],
            )
            _add_sessions_table(
                conflict_path,
                sessions=[
                    {"id": "sess-dry2", "task_id": "tp-1", "started_at": "2026-03-30T09:00:00"},
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--dry-run", "--json", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data["status"] == "dry_run"
            assert data["status_rollbacks_fixed"] == 1
            assert data["sessions_recovered"] == 1
            assert "attachment_warnings" in data


# ---------------------------------------------------------------------------
# bl-599 data-safety regression tests
# ---------------------------------------------------------------------------


def _task_uuid(db_path: Path, task_id: str) -> str:
    """Read the uuid of a task in a database."""
    conn = get_connection(db_path)
    row = conn.execute("SELECT uuid FROM tasks WHERE id = ?", (task_id,)).fetchone()
    conn.close()
    return row["uuid"]


def _set_task_fields(db_path: Path, task_id: str, **fields) -> None:
    """Directly set columns on a task row (test fixture control)."""
    conn = get_connection(db_path)
    assignments = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(
        f"UPDATE tasks SET {assignments} WHERE id = ?",
        (*fields.values(), task_id),
    )
    conn.commit()
    conn.close()


def _add_cloud_deletes(db_path: Path, tombstones: list[tuple[str, str]]) -> None:
    """Create a cloud_deletes journal and add (uuid, friendly_id) tombstones."""
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS cloud_deletes (
            task_uuid TEXT PRIMARY KEY,
            task_id TEXT,
            deleted_at TEXT DEFAULT (datetime('now')),
            snapshot TEXT
        )
    """)
    for task_uuid, task_id in tombstones:
        conn.execute(
            "INSERT OR REPLACE INTO cloud_deletes (task_uuid, task_id) VALUES (?, ?)",
            (task_uuid, task_id),
        )
    conn.commit()
    conn.close()


def _build_full_conflict_db(tmpdir: str, filename: str) -> tuple[Path, "sqlite3.Connection"]:
    """Create a conflict DB with the full canonical schema (uuid + deps).

    Returns (path, open connection). Caller must populate and close.
    """
    path = Path(tmpdir) / filename
    conn = get_connection(path)
    init_db(conn)
    create_project(conn, "test-project", "tp")
    return path, conn


class TestUuidKeyedIdentity:
    """Conflict identity is resolved by uuid, never the friendly id."""

    def test_same_id_different_task_does_not_clobber(self):
        """A conflict row reusing a friendly id for a different task (different
        uuid) must not mark the canonical task done or drop it; the conflict
        task is reminted and inserted as its own task."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Rewrite auth middleware"},
                ],
            )
            canonical_uuid = _task_uuid(db_path, "tp-1")

            # Conflict: same friendly id tp-1 but a DIFFERENT uuid + title, done
            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {
                        "id": "tp-1",
                        "uuid": "11111111-1111-1111-1111-111111111111",
                        "title": "Buy milk",
                        "project": "test-project",
                        "status": "done",
                        "completed_at": "2026-03-30T14:00:00",
                        "updated_at": "2027-01-01T00:00:00",
                    }
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--apply", "--json", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            data = json.loads(result.output)
            # The colliding conflict task was reminted, not merged onto tp-1
            assert len(data["reminted_ids"]) == 1
            assert data["reminted_ids"][0]["old_id"] == "tp-1"
            new_id = data["reminted_ids"][0]["new_id"]
            assert new_id != "tp-1"

            conn = get_connection(db_path)
            # Canonical tp-1 is untouched: still open, original title + uuid
            canon = conn.execute(
                "SELECT title, status, uuid FROM tasks WHERE id = 'tp-1'"
            ).fetchone()
            assert canon["status"] == "open"
            assert canon["title"] == "Rewrite auth middleware"
            assert canon["uuid"] == canonical_uuid
            # The conflict task exists under its new id with its own uuid
            other = conn.execute("SELECT title, uuid FROM tasks WHERE id = ?", (new_id,)).fetchone()
            assert other["title"] == "Buy milk"
            assert other["uuid"] == "11111111-1111-1111-1111-111111111111"
            conn.close()

    def test_uuid_is_preserved_through_merge(self):
        """A genuinely new orphan is inserted carrying its original uuid."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )
            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {
                        "id": "tp-50",
                        "uuid": "22222222-2222-2222-2222-222222222222",
                        "title": "New orphan",
                        "project": "test-project",
                    }
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--apply", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            conn = get_connection(db_path)
            row = conn.execute("SELECT uuid FROM tasks WHERE id = 'tp-50'").fetchone()
            conn.close()
            assert row["uuid"] == "22222222-2222-2222-2222-222222222222"

    def test_uuid_match_is_not_an_orphan(self):
        """Same uuid with a drifted friendly id is the same task, not an orphan."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )
            canonical_uuid = _task_uuid(db_path, "tp-1")

            # Conflict has the same uuid under a different friendly id
            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {
                        "id": "tp-999",
                        "uuid": canonical_uuid,
                        "title": "Task 1",
                        "project": "test-project",
                    }
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--apply", "--json", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data["orphans_found"] == 0
            assert data["tasks_merged"] == 0
            conn = get_connection(db_path)
            # No spurious tp-999 created
            assert conn.execute("SELECT 1 FROM tasks WHERE id = 'tp-999'").fetchone() is None
            conn.close()


class TestStatusRepairGuards:
    """Status repair does not overwrite a newer canonical row or un-archive."""

    def test_reopen_after_done_survives_merge(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )
            canonical_uuid = _task_uuid(db_path, "tp-1")
            # Canonical was reopened recently (open, newer updated_at)
            _set_task_fields(
                db_path,
                "tp-1",
                status="open",
                updated_at="2027-06-01T00:00:00",
                completed_at=None,
            )

            # Conflict says done, but with an OLDER updated_at (stale)
            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {
                        "id": "tp-1",
                        "uuid": canonical_uuid,
                        "title": "Task 1",
                        "project": "test-project",
                        "status": "done",
                        "completed_at": "2026-03-30T14:00:00",
                        "updated_at": "2026-03-30T14:00:00",
                    }
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--apply", "--json", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data["status_rollbacks_fixed"] == 0
            reasons = [s["reason"] for s in data["status_repairs_skipped"]]
            assert "canonical_newer" in reasons

            conn = get_connection(db_path)
            row = conn.execute("SELECT status FROM tasks WHERE id = 'tp-1'").fetchone()
            conn.close()
            assert row["status"] == "open"  # reopen survived

    def test_archived_task_is_not_unarchived(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )
            canonical_uuid = _task_uuid(db_path, "tp-1")
            _set_task_fields(
                db_path,
                "tp-1",
                status="archived",
                updated_at="2026-01-01T00:00:00",
            )

            # Conflict says done and is newer, but must not un-archive
            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {
                        "id": "tp-1",
                        "uuid": canonical_uuid,
                        "title": "Task 1",
                        "project": "test-project",
                        "status": "done",
                        "completed_at": "2026-03-30T14:00:00",
                        "updated_at": "2027-01-01T00:00:00",
                    }
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--apply", "--json", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data["status_rollbacks_fixed"] == 0
            reasons = [s["reason"] for s in data["status_repairs_skipped"]]
            assert "archived" in reasons

            conn = get_connection(db_path)
            row = conn.execute("SELECT status FROM tasks WHERE id = 'tp-1'").fetchone()
            conn.close()
            assert row["status"] == "archived"


class TestDependentRowCopy:
    """Dependent rows are copied parents-first in a single transaction."""

    def test_dependent_rows_copied(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Canonical"},
                ],
            )

            # Build a full-schema conflict DB with a parent + child orphan and
            # comments, refs, activity, work_log, a link, and an attachment.
            path, conn = _build_full_conflict_db(tmpdir, "bloon (conflicted copy 2026-03-30).db")
            create_task(conn, id="tp-20", title="Parent orphan", project="test-project")
            create_task(
                conn, id="tp-21", title="Child orphan", project="test-project", parent_id="tp-20"
            )

            conn.execute(
                "INSERT INTO task_comments (task_id, body) VALUES (?, ?)",
                ("tp-20", "a comment on the parent"),
            )
            conn.execute(
                "INSERT INTO task_refs (task_id, ref_type, ref_value) VALUES (?, ?, ?)",
                ("tp-20", "url", "https://example.test/doc"),
            )
            conn.execute(
                "INSERT INTO task_activity (task_id, event_type, note) VALUES (?, ?, ?)",
                ("tp-20", "note", "an activity note"),
            )
            conn.execute(
                "INSERT INTO task_work_log (task_id, event_type, note) VALUES (?, ?, ?)",
                ("tp-20", "started", "began work"),
            )
            conn.execute(
                "INSERT INTO task_links (source_task_id, target_task_id, link_type) "
                "VALUES (?, ?, ?)",
                ("tp-20", "tp-21", "relates_to"),
            )
            conn.execute(
                "INSERT INTO attachments (hash, content, size, compression) "
                "VALUES (?, ?, ?, 'none')",
                ("deadbeef" * 8, b"file bytes", 10),
            )
            conn.execute(
                "INSERT INTO task_attachments (task_id, hash, filename) VALUES (?, ?, ?)",
                ("tp-20", "deadbeef" * 8, "notes.txt"),
            )
            conn.commit()
            conn.close()

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--apply", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0

            conn = get_connection(db_path)
            # Both tasks merged, child still points at parent
            parent = conn.execute("SELECT id FROM tasks WHERE id = 'tp-20'").fetchone()
            child = conn.execute("SELECT parent_id FROM tasks WHERE id = 'tp-21'").fetchone()
            assert parent is not None
            assert child["parent_id"] == "tp-20"
            # Dependent rows copied
            assert (
                conn.execute("SELECT 1 FROM task_comments WHERE task_id = 'tp-20'").fetchone()
                is not None
            )
            assert (
                conn.execute("SELECT 1 FROM task_refs WHERE task_id = 'tp-20'").fetchone()
                is not None
            )
            assert (
                conn.execute(
                    "SELECT 1 FROM task_activity WHERE task_id = 'tp-20' AND event_type = 'note'"
                ).fetchone()
                is not None
            )
            assert (
                conn.execute("SELECT 1 FROM task_work_log WHERE task_id = 'tp-20'").fetchone()
                is not None
            )
            assert (
                conn.execute(
                    "SELECT 1 FROM task_links WHERE source_task_id = 'tp-20' "
                    "AND target_task_id = 'tp-21'"
                ).fetchone()
                is not None
            )
            assert (
                conn.execute("SELECT 1 FROM task_attachments WHERE task_id = 'tp-20'").fetchone()
                is not None
            )
            assert (
                conn.execute(
                    "SELECT 1 FROM attachments WHERE hash = ?", ("deadbeef" * 8,)
                ).fetchone()
                is not None
            )
            conn.close()


class TestTombstoneConsultation:
    """Tombstoned deletes are not resurrected by an additive merge."""

    def test_tombstoned_orphan_is_not_resurrected(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )
            deleted_uuid = "33333333-3333-3333-3333-333333333333"
            _add_cloud_deletes(db_path, [(deleted_uuid, "tp-40")])

            # Conflict re-introduces the deleted task (same uuid)
            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {
                        "id": "tp-40",
                        "uuid": deleted_uuid,
                        "title": "Deleted task",
                        "project": "test-project",
                    }
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--apply", "--json", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data["tombstoned_skipped"] == 1
            assert data["tasks_merged"] == 0

            conn = get_connection(db_path)
            assert conn.execute("SELECT 1 FROM tasks WHERE id = 'tp-40'").fetchone() is None
            conn.close()


class TestBackupAndSchemaGuard:
    """A backup is taken before writes; a newer conflict schema is refused."""

    def test_backup_created_on_apply(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )
            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [{"id": "tp-60", "title": "Orphan", "project": "test-project"}],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--apply", "--no-archive", "--no-cleanup"],
                env=env,
            )
            assert result.exit_code == 0
            backups = list(Path(tmpdir).glob("bloon_backup_*.db"))
            assert len(backups) == 1

    def test_no_backup_on_dry_run(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )
            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [{"id": "tp-60", "title": "Orphan", "project": "test-project"}],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(main, ["merge-conflicts"], env=env)
            assert result.exit_code == 0
            backups = list(Path(tmpdir).glob("bloon_backup_*.db"))
            assert len(backups) == 0

    def test_newer_conflict_schema_is_refused(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )
            # Conflict DB with a schema_version higher than canonical
            conflict_path = _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [{"id": "tp-70", "title": "Orphan", "project": "test-project"}],
            )
            conn = sqlite3.connect(conflict_path)
            conn.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY)")
            conn.execute("INSERT INTO schema_version (version) VALUES (9999)")
            conn.commit()
            conn.close()

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main,
                ["merge-conflicts", "--apply", "--json", "--no-archive", "--no-cleanup"],
                env=env,
            )
            # Refused: exit non-zero, nothing merged
            assert result.exit_code == 1
            conn = get_connection(db_path)
            assert conn.execute("SELECT 1 FROM tasks WHERE id = 'tp-70'").fetchone() is None
            conn.close()


class TestNonDestructiveDefault:
    """Without --apply the command writes nothing."""

    def test_default_is_dry_run(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )
            conflict_path = _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [{"id": "tp-80", "title": "Orphan", "project": "test-project"}],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(main, ["merge-conflicts"], env=env)
            assert result.exit_code == 0
            assert "--apply" in result.output

            conn = get_connection(db_path)
            assert conn.execute("SELECT 1 FROM tasks WHERE id = 'tp-80'").fetchone() is None
            conn.close()
            # Conflict file untouched
            assert conflict_path.exists()

    def test_apply_and_dry_run_conflict(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(
                tmpdir,
                tasks=[
                    {"id": "tp-1", "title": "Task 1"},
                ],
            )
            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [{"id": "tp-81", "title": "Orphan", "project": "test-project"}],
            )
            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(main, ["merge-conflicts", "--apply", "--dry-run"], env=env)
            assert result.exit_code != 0
