"""Tests for bloon merge-conflicts command."""

import json
import os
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
            db_path = _setup_canonical(tmpdir, tasks=[
                {"id": "tp-1", "title": "Task 1"},
                {"id": "tp-2", "title": "Task 2"},
            ])

            # Conflict has tp-1 (dupe) + tp-3, tp-4 (orphans)
            _create_conflict_db(
                tmpdir,
                "bloon (User's conflicted copy 2026-03-30).db",
                [
                    {"id": "tp-1", "title": "Task 1", "project": "test-project"},
                    {"id": "tp-3", "title": "Orphan task 3", "project": "test-project"},
                    {"id": "tp-4", "title": "Orphan task 4", "project": "test-project"},
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main, ["merge-conflicts", "--no-archive", "--no-cleanup"], env=env
            )
            assert result.exit_code == 0
            assert "Inserted: 2" in result.output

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
            db_path = _setup_canonical(tmpdir, tasks=[
                {"id": "tp-1", "title": "Task 1"},
            ])

            _create_conflict_db(
                tmpdir,
                "bloon (User's conflicted copy 2026-03-30).db",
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
            db_path = _setup_canonical(tmpdir, tasks=[
                {"id": "tp-1", "title": "Task 1"},
                {"id": "tp-2", "title": "Task 2"},
            ])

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
    """Test mixed scenario: orphans, dupes, noise, and stale tasks."""

    def test_mixed_dedup_and_filter(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            # Canonical: has tp-1 (open) and a done claude-patch task
            db_path = _setup_canonical(tmpdir, tasks=[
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
            ])

            _create_conflict_db(
                tmpdir,
                "bloon (User's conflicted copy 2026-03-30).db",
                [
                    # Dupe of tp-1 (not an orphan)
                    {"id": "tp-1", "title": "Task 1", "project": "test-project"},
                    # Noise: claude-patch task with same title as done canonical
                    {
                        "id": "tp-10",
                        "title": "claude-patch: auto fix lint",
                        "project": "test-project",
                        "status": "open",
                    },
                    # Stale: nearly identical to done tp-3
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

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main, ["merge-conflicts", "--no-archive", "--no-cleanup"], env=env
            )
            assert result.exit_code == 0
            assert "Auto-generated noise: 1" in result.output
            assert "Stale (superseded): 1" in result.output
            assert "Clean tasks to merge: 1" in result.output
            assert "Inserted: 1" in result.output

            # Verify only the clean orphan was merged
            conn = get_connection(db_path)
            cursor = conn.execute("SELECT id FROM tasks WHERE id = 'tp-12'")
            assert cursor.fetchone() is not None
            # Noise task should NOT be in canonical
            cursor = conn.execute("SELECT id FROM tasks WHERE id = 'tp-10'")
            assert cursor.fetchone() is None
            conn.close()


class TestDryRun:
    """Test dry-run mode makes no changes."""

    def test_dry_run_no_changes(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(tmpdir, tasks=[
                {"id": "tp-1", "title": "Task 1"},
            ])

            conflict_path = _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {"id": "tp-1", "title": "Task 1", "project": "test-project"},
                    {"id": "tp-20", "title": "New orphan", "project": "test-project"},
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main, ["merge-conflicts", "--dry-run"], env=env
            )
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
            db_path = _setup_canonical(tmpdir, tasks=[
                {"id": "tp-1", "title": "Task 1"},
            ])

            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {"id": "tp-30", "title": "New task", "project": "test-project"},
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main, ["merge-conflicts", "--dry-run", "--json"], env=env
            )
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data["status"] == "dry_run"
            assert data["tasks_merged"] == 1


class TestIdempotent:
    """Test that running merge-conflicts twice produces same result."""

    def test_second_run_finds_nothing(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(tmpdir, tasks=[
                {"id": "tp-1", "title": "Task 1"},
            ])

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
            result1 = runner.invoke(main, ["merge-conflicts"], env=env)
            assert result1.exit_code == 0
            assert "Inserted: 1" in result1.output

            # Second run: nothing to do
            result2 = runner.invoke(main, ["merge-conflicts"], env=env)
            assert result2.exit_code == 0
            assert "Nothing to do" in result2.output


class TestArchiveAndCleanup:
    """Test archiving and cleanup of conflict files."""

    def test_archive_created(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(tmpdir, tasks=[
                {"id": "tp-1", "title": "Task 1"},
            ])

            _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {"id": "tp-60", "title": "Orphan", "project": "test-project"},
                ],
            )

            _create_conflict_log(
                tmpdir,
                "errors (User's conflicted copy 2026-03-30).log",
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main, ["merge-conflicts", "--no-cleanup"], env=env
            )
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
            db_path = _setup_canonical(tmpdir, tasks=[
                {"id": "tp-1", "title": "Task 1"},
            ])

            conflict_path = _create_conflict_db(
                tmpdir,
                "bloon (conflicted copy 2026-03-30).db",
                [
                    {"id": "tp-70", "title": "Orphan", "project": "test-project"},
                ],
            )

            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(main, ["merge-conflicts"], env=env)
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
            db_path = _setup_canonical(tmpdir, tasks=[
                {"id": "tp-1", "title": "Task 1"},
            ])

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
            db_path = _setup_canonical(tmpdir, tasks=[
                {"id": "tp-1", "title": "Task 1"},
            ])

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
                main, ["merge-conflicts", "--no-archive", "--no-cleanup"], env=env
            )
            assert result.exit_code == 0
            assert "Inserted: 1" in result.output

            # Verify it was merged
            conn = get_connection(db_path)
            cursor = conn.execute("SELECT id, title FROM tasks WHERE id = 'tp-90'")
            row = cursor.fetchone()
            assert row is not None
            assert row["title"] == "Old schema task"
            conn.close()


class TestMultipleConflictDBs:
    """Test deduplication across multiple conflict DBs."""

    def test_latest_updated_at_wins(self):
        """Same orphan ID in two conflict DBs: keep latest updated_at."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = _setup_canonical(tmpdir, tasks=[
                {"id": "tp-1", "title": "Task 1"},
            ])

            # Conflict 1: older version of tp-100
            _create_conflict_db(
                tmpdir,
                "bloon (alex's conflicted copy 2026-03-28).db",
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
                "bloon (alex's conflicted copy 2026-03-30).db",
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
                main, ["merge-conflicts", "--no-archive", "--no-cleanup"], env=env
            )
            assert result.exit_code == 0
            assert "Inserted: 1" in result.output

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
            db_path = _setup_canonical(tmpdir, tasks=[
                {"id": "tp-1", "title": "Canonical task"},
            ])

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
                main, ["merge-conflicts", "--no-archive", "--no-cleanup"], env=env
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
                [{
                    "id": "tp-910", "title": "Recovered in-progress task",
                    "project": "test-project", "status": "in_progress",
                    "started_at": "2026-03-30T09:00:00",
                }],
            )
            env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(
                main, ["merge-conflicts", "--no-archive", "--no-cleanup"], env=env
            )
            assert result.exit_code == 0
            conn = get_connection(db_path)
            row = conn.execute(
                "SELECT status, started_at FROM tasks WHERE id = 'tp-910'"
            ).fetchone()
            conn.close()
            assert row["status"] == "in_progress"
            assert row["started_at"] == "2026-03-30T09:00:00"
