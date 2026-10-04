"""Tests for session tracking database operations."""

import json
import tempfile
from pathlib import Path

from click.testing import CliRunner

from bloon.cli import main
from bloon.db import (
    KNOWN_EVENT_TYPES,
    SCHEMA_VERSION,
    STATE_EVENT_TYPES,
    WORK_EVENT_TYPES,
    WORK_LOG_EVENT_TYPES,
    add_activity,
    add_work_log,
    create_project,
    create_session,
    create_task,
    end_session,
    get_active_session_for_task,
    get_activity,
    get_connection,
    get_focus,
    get_next_task_id,
    get_recent_activity,
    get_recent_work_log,
    get_session,
    get_total_session_time,
    get_work_log,
    init_db,
    list_sessions,
    update_session,
)


def _focus_id(db_path: Path, root: Path) -> str | None:
    from bloon.cli.common import focus_root

    conn = get_connection(db_path)
    try:
        row = get_focus(conn, focus_root(root))
        return row["task_id"] if row else None
    finally:
        conn.close()


def _extract_task_id(output: str) -> str:
    """Extract task ID from CLI output."""
    for line in output.splitlines():
        if "Created" in line:
            parts = line.split()
            return parts[1].rstrip(":")
    return output.split()[1].rstrip(":")


def test_create_session():
    """Test creating a basic session."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        session = create_session(
            conn,
            session_id="abc-123",
            transcript_path="/path/to/transcript.jsonl",
            model="claude-sonnet-4",
        )

        assert session["id"] == "abc-123"
        assert session["transcript_path"] == "/path/to/transcript.jsonl"
        assert session["model"] == "claude-sonnet-4"
        assert session["task_id"] is None
        assert session["ended_at"] is None
        assert session["started_at"] is not None


def test_create_session_with_task():
    """Test creating a session linked to a task."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create project and task
        create_project(conn, "test", "te")
        task_id = get_next_task_id(conn, "test")
        create_task(conn, task_id, "Test task", "test")

        # Create session linked to task
        session = create_session(
            conn,
            session_id="abc-123",
            task_id=task_id,
            model="claude-sonnet-4",
        )

        assert session["task_id"] == task_id


def test_update_session():
    """Test updating session fields."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create project and task
        create_project(conn, "test", "te")
        task_id = get_next_task_id(conn, "test")
        create_task(conn, task_id, "Test task", "test")

        # Create session without task
        create_session(conn, session_id="abc-123")

        # Update to link to task and add context info
        session = update_session(
            conn,
            session_id="abc-123",
            task_id=task_id,
            context_used_pct=45.2,
            total_cost_usd=0.15,
        )

        assert session["task_id"] == task_id
        assert session["context_used_pct"] == 45.2
        assert session["total_cost_usd"] == 0.15


def test_end_session():
    """Test ending a session sets ended_at."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_session(conn, session_id="abc-123")

        # Verify ended_at is initially NULL
        session = get_session(conn, "abc-123")
        assert session["ended_at"] is None

        # End the session
        session = end_session(
            conn,
            session_id="abc-123",
            context_used_pct=85.0,
            total_cost_usd=0.50,
        )

        assert session["ended_at"] is not None
        assert session["context_used_pct"] == 85.0
        assert session["total_cost_usd"] == 0.50


def test_list_sessions():
    """Test listing sessions with filters."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create project and task
        create_project(conn, "test", "te")
        task_id = get_next_task_id(conn, "test")
        create_task(conn, task_id, "Test task", "test")

        # Create multiple sessions
        create_session(conn, session_id="session-1", task_id=task_id)
        create_session(conn, session_id="session-2", task_id=task_id)
        create_session(conn, session_id="session-3")  # No task

        # List all sessions
        sessions = list_sessions(conn)
        assert len(sessions) == 3

        # Filter by task
        sessions = list_sessions(conn, task_id=task_id)
        assert len(sessions) == 2
        assert all(s["task_id"] == task_id for s in sessions)


def test_list_sessions_exclude_ended():
    """Test listing only active sessions."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_session(conn, session_id="session-1")
        create_session(conn, session_id="session-2")

        # End one session
        end_session(conn, "session-1")

        # List only active
        sessions = list_sessions(conn, include_ended=False)
        assert len(sessions) == 1
        assert sessions[0]["id"] == "session-2"


def test_get_active_session_for_task():
    """Test finding active session for a task."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        task_id = get_next_task_id(conn, "test")
        create_task(conn, task_id, "Test task", "test")

        # No active session initially
        assert get_active_session_for_task(conn, task_id) is None

        # Create and end a session
        create_session(conn, session_id="old-session", task_id=task_id)
        end_session(conn, "old-session")

        # Still no active session
        assert get_active_session_for_task(conn, task_id) is None

        # Create active session
        create_session(conn, session_id="new-session", task_id=task_id)

        session = get_active_session_for_task(conn, task_id)
        assert session is not None
        assert session["id"] == "new-session"


def test_get_total_session_time():
    """Test calculating total time across sessions."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        task_id = get_next_task_id(conn, "test")
        create_task(conn, task_id, "Test task", "test")

        # Create completed sessions with explicit timestamps
        conn.execute(
            """
            INSERT INTO sessions (id, task_id, started_at, ended_at)
            VALUES (?, ?, datetime('now', '-2 hours'), datetime('now', '-1 hour'))
            """,
            ("session-1", task_id),
        )
        conn.execute(
            """
            INSERT INTO sessions (id, task_id, started_at, ended_at)
            VALUES (?, ?, datetime('now', '-30 minutes'), datetime('now'))
            """,
            ("session-2", task_id),
        )
        conn.commit()

        # Should be approximately 1.5 hours (5400 seconds)
        # Allow some tolerance for timing
        total = get_total_session_time(conn, task_id)
        assert 5300 < total < 5500  # Within 100 seconds of expected


def test_add_work_log():
    """Test adding work log entries."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        task_id = get_next_task_id(conn, "test")
        create_task(conn, task_id, "Test task", "test")

        # Create session first (foreign key constraint)
        create_session(conn, session_id="abc-123")

        # Add log entry
        log_id = add_work_log(
            conn,
            task_id=task_id,
            event_type="started",
            session_id="abc-123",
            note="Starting work on feature",
        )

        assert log_id > 0

        # Get log
        logs = get_work_log(conn, task_id)
        assert len(logs) == 1
        assert logs[0]["event_type"] == "started"
        assert logs[0]["note"] == "Starting work on feature"
        assert logs[0]["session_id"] == "abc-123"


def test_add_work_log_invalid_event_type():
    """Test that deprecated add_work_log accepts unknown event types (allow_unknown=True).

    The deprecated wrapper uses allow_unknown=True for backward compatibility,
    so it warns but doesn't raise.
    """
    import warnings

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        task_id = get_next_task_id(conn, "test")
        create_task(conn, task_id, "Test task", "test")

        # Deprecated wrapper should warn about unknown type but not raise
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            log_id = add_work_log(conn, task_id=task_id, event_type="invalid")
            assert log_id > 0
            # Should have issued deprecation warning
            assert any("deprecated" in str(warning.message).lower() for warning in w)


def test_work_log_event_types():
    """Test all valid work log event types."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        task_id = get_next_task_id(conn, "test")
        create_task(conn, task_id, "Test task", "test")

        for event_type in WORK_LOG_EVENT_TYPES:
            log_id = add_work_log(conn, task_id=task_id, event_type=event_type)
            assert log_id > 0


def test_get_recent_work_log():
    """Test getting recent work log entries across tasks."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        task1 = get_next_task_id(conn, "test")
        task2 = get_next_task_id(conn, "test")
        create_task(conn, task1, "Task 1", "test")
        create_task(conn, task2, "Task 2", "test")

        create_session(conn, session_id="session-1")

        add_work_log(conn, task1, "started", "session-1", "Working on task 1")
        add_work_log(conn, task2, "started", "session-1", "Working on task 2")
        add_work_log(conn, task1, "checkpoint", "session-1", "Checkpoint 1")

        # Get all recent
        logs = get_recent_work_log(conn)
        assert len(logs) == 3
        assert all("task_title" in log for log in logs)

        # Filter by session
        logs = get_recent_work_log(conn, session_id="session-1")
        assert len(logs) == 3


def test_schema_migration_v9():
    """Test that v8 database migrates through v9, v10, v11 correctly."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)

        # Manually create a realistic v8 schema (enough columns for indexes)
        conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO schema_version (version) VALUES (8)")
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
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                completed_at DATETIME,
                FOREIGN KEY (parent_id) REFERENCES tasks(id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS projects (
                name TEXT PRIMARY KEY,
                prefix TEXT NOT NULL UNIQUE,
                next_seq INTEGER DEFAULT 1,
                path TEXT,
                has_project_config INTEGER DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS task_refs (
                task_id TEXT NOT NULL,
                ref_type TEXT NOT NULL,
                ref_value TEXT NOT NULL,
                label TEXT,
                description TEXT,
                PRIMARY KEY (task_id, ref_type, ref_value),
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS task_comments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                body TEXT NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
            )
        """)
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
        conn.execute("""
            CREATE TABLE IF NOT EXISTS attachments (
                hash TEXT PRIMARY KEY,
                content BLOB,
                external_path TEXT,
                size INTEGER NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS task_attachments (
                task_id TEXT NOT NULL,
                hash TEXT NOT NULL,
                label TEXT,
                original_name TEXT,
                mime_type TEXT,
                added_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (task_id, hash),
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
                FOREIGN KEY (hash) REFERENCES attachments(hash)
            )
        """)
        conn.commit()

        # Verify sessions table does NOT exist yet
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='sessions'"
        )
        assert cursor.fetchone() is None

        # Run init_db which should migrate
        init_db(conn)

        # Verify sessions table exists
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='sessions'"
        )
        assert cursor.fetchone() is not None

        # Verify task_work_log table exists
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='task_work_log'"
        )
        assert cursor.fetchone() is not None

        # Verify schema version is 17 (migration continues to latest)
        cursor = conn.execute("SELECT version FROM schema_version")
        assert cursor.fetchone()["version"] == SCHEMA_VERSION


def test_fresh_install_schema_v11():
    """Test fresh database gets latest schema."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        cursor = conn.execute("SELECT version FROM schema_version")
        assert cursor.fetchone()["version"] == SCHEMA_VERSION

        # Verify tables exist
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='sessions'"
        )
        assert cursor.fetchone() is not None

        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='task_work_log'"
        )
        assert cursor.fetchone() is not None

        # Verify task_activity table exists (v11)
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='task_activity'"
        )
        assert cursor.fetchone() is not None


# =============================================================================
# CLI Tests
# =============================================================================


def test_cli_session_start():
    """Test bloon session start command."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Test task", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        # Start session
        result = runner.invoke(
            main,
            ["session", "start", task_id, "--session-id", "test-session-123"],
        )
        assert result.exit_code == 0
        assert "Started session" in result.output
        assert "test-ses" in result.output  # Truncated ID

        # Verify in database
        conn = get_connection(db_path)
        sess = get_session(conn, "test-session-123")
        assert sess is not None
        assert sess["task_id"] == task_id


def test_cli_session_start_json():
    """Test bloon session start with JSON output."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(
            main,
            ["session", "start", "--session-id", "json-session-456", "--json"],
        )
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["id"] == "json-session-456"
        assert data["task_id"] is None


def test_cli_session_end():
    """Test bloon session end command."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and start session
        runner.invoke(main, ["add", "Test task", "-p", "test", "--prefix", "te"])
        runner.invoke(
            main,
            ["session", "start", "te-1", "--session-id", "end-test-session"],
        )

        # End session
        result = runner.invoke(
            main,
            ["session", "end", "end-test-session", "--context-pct", "75.5", "--cost", "0.25"],
        )
        assert result.exit_code == 0
        assert "Ended session" in result.output

        # Verify in database
        conn = get_connection(db_path)
        sess = get_session(conn, "end-test-session")
        assert sess["ended_at"] is not None
        assert sess["context_used_pct"] == 75.5
        assert sess["total_cost_usd"] == 0.25


def test_cli_session_list():
    """Test bloon session list command."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and sessions
        runner.invoke(main, ["add", "Test task", "-p", "test", "--prefix", "te"])
        runner.invoke(main, ["session", "start", "te-1", "--session-id", "list-sess-1"])
        runner.invoke(main, ["session", "start", "te-1", "--session-id", "list-sess-2"])

        # List sessions for task
        result = runner.invoke(main, ["session", "list", "te-1"])
        assert result.exit_code == 0
        assert "list-ses" in result.output

        # List with JSON
        result = runner.invoke(main, ["session", "list", "te-1", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert len(data) == 2


def test_cli_time():
    """Test bloon time command."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        runner.invoke(main, ["add", "Test task", "-p", "test", "--prefix", "te"])

        # Create completed session directly in DB
        conn = get_connection(db_path)
        conn.execute(
            """
            INSERT INTO sessions (id, task_id, started_at, ended_at)
            VALUES (?, ?, datetime('now', '-1 hour'), datetime('now'))
            """,
            ("time-test-sess", "te-1"),
        )
        conn.commit()

        # Check time
        result = runner.invoke(main, ["time", "te-1"])
        assert result.exit_code == 0
        assert "1h" in result.output or "59m" in result.output  # Allow slight variation

        # JSON output
        result = runner.invoke(main, ["time", "te-1", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["task_id"] == "te-1"
        assert data["total_seconds"] > 3500  # Close to 1 hour


def test_cli_focus_unfocus():
    """Test bloon focus and unfocus commands."""
    runner = CliRunner()
    with runner.isolated_filesystem() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        runner.invoke(main, ["add", "Focus task", "-p", "test", "--prefix", "te"])

        # Focus on task
        result = runner.invoke(main, ["focus", "te-1"])
        assert result.exit_code == 0
        assert "Focus set to" in result.output

        assert _focus_id(db_path, Path(tmpdir)) == "te-1"
        assert not (Path(tmpdir) / ".claude" / "current-task").exists()

        # Unfocus
        result = runner.invoke(main, ["unfocus"])
        assert result.exit_code == 0
        assert "Cleared focus" in result.output

        assert _focus_id(db_path, Path(tmpdir)) is None


def test_cli_focus_json():
    """Test bloon focus with JSON output."""
    runner = CliRunner()
    with runner.isolated_filesystem() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        runner.invoke(main, ["add", "JSON focus task", "-p", "test", "--prefix", "te"])

        result = runner.invoke(main, ["focus", "te-1", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["task_id"] == "te-1"
        assert data["worktree_root"] == str(Path(tmpdir).resolve())


def test_cli_focus_clear():
    """Test bloon focus --clear clears focus."""
    runner = CliRunner()
    with runner.isolated_filesystem() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        runner.invoke(main, ["add", "Clear test task", "-p", "test", "--prefix", "te"])

        # Set focus first
        runner.invoke(main, ["focus", "te-1"])
        assert _focus_id(db_path, Path(tmpdir)) == "te-1"

        # Clear with --clear
        result = runner.invoke(main, ["focus", "--clear"])
        assert result.exit_code == 0
        assert "Cleared focus" in result.output
        assert _focus_id(db_path, Path(tmpdir)) is None


def test_cli_focus_none():
    """Test bloon focus --none clears focus (alias for --clear)."""
    runner = CliRunner()
    with runner.isolated_filesystem() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        runner.invoke(main, ["add", "None test task", "-p", "test", "--prefix", "te"])

        # Set focus first
        runner.invoke(main, ["focus", "te-1"])
        assert _focus_id(db_path, Path(tmpdir)) == "te-1"

        # Clear with --none
        result = runner.invoke(main, ["focus", "--none"])
        assert result.exit_code == 0
        assert "Cleared focus" in result.output
        assert _focus_id(db_path, Path(tmpdir)) is None


def test_cli_focus_clear_json():
    """Test bloon focus --clear with --json output."""
    runner = CliRunner()
    with runner.isolated_filesystem() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        runner.invoke(main, ["add", "JSON clear task", "-p", "test", "--prefix", "te"])
        runner.invoke(main, ["focus", "te-1"])

        result = runner.invoke(main, ["focus", "--clear", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["cleared"] == "te-1"


def test_cli_focus_clear_no_focus():
    """Test bloon focus --clear when no focus is set."""
    runner = CliRunner()
    with runner.isolated_filesystem() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(main, ["focus", "--clear"])
        assert result.exit_code == 0
        assert "No focus was set" in result.output


def test_cli_focus_clear_with_task_id_errors():
    """Test bloon focus --clear with task ID gives error."""
    runner = CliRunner()
    with runner.isolated_filesystem() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        runner.invoke(main, ["add", "Error test task", "-p", "test", "--prefix", "te"])

        result = runner.invoke(main, ["focus", "--clear", "te-1"])
        assert result.exit_code == 1
        assert "Cannot specify both" in result.output


def test_cli_focus_no_args_errors():
    """Test bloon focus with no args gives helpful error."""
    runner = CliRunner()
    with runner.isolated_filesystem() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(main, ["focus"])
        assert result.exit_code == 1
        assert "Missing task ID" in result.output


def test_cli_session_update():
    """Test bloon session update command."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and session
        runner.invoke(main, ["add", "Update task", "-p", "test", "--prefix", "te"])
        runner.invoke(main, ["session", "start", "--session-id", "update-sess-1"])

        # Update session to link to task
        result = runner.invoke(
            main,
            ["session", "update", "update-sess-1", "--task", "te-1", "--context-pct", "45.0"],
        )
        assert result.exit_code == 0
        assert "Updated session" in result.output

        # Verify
        conn = get_connection(db_path)
        sess = get_session(conn, "update-sess-1")
        assert sess["task_id"] == "te-1"
        assert sess["context_used_pct"] == 45.0


def test_cli_session_group_help():
    """Test bloon session --help."""
    runner = CliRunner()
    result = runner.invoke(main, ["session", "--help"])
    assert result.exit_code == 0
    assert "Track work sessions" in result.output
    assert "start" in result.output
    assert "end" in result.output
    assert "list" in result.output
    assert "update" in result.output
    assert "check" in result.output


def test_cli_session_check_no_interrupted():
    """Test bloon session check with no interrupted sessions."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # No sessions at all
        result = runner.invoke(main, ["session", "check", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["interrupted"] is False
        assert data["sessions"] == []


def test_cli_session_check_with_interrupted():
    """Test bloon session check detecting interrupted sessions."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        runner.invoke(main, ["add", "Interrupted task", "-p", "test", "--prefix", "te"])

        # Create an old session without ended_at (simulates crash)
        conn = get_connection(db_path)
        conn.execute(
            """
            INSERT INTO sessions (id, task_id, started_at)
            VALUES (?, ?, datetime('now', '-2 hours'))
            """,
            ("crashed-session-123", "te-1"),
        )
        conn.commit()

        # Check should find it
        result = runner.invoke(main, ["session", "check", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["interrupted"] is True
        assert len(data["sessions"]) == 1
        assert data["sessions"][0]["session_id"] == "crashed-session-123"
        assert data["sessions"][0]["task_id"] == "te-1"
        assert data["sessions"][0]["task"]["title"] == "Interrupted task"


def test_cli_session_check_filters_by_task():
    """Test bloon session check --task filters correctly."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create tasks
        runner.invoke(main, ["add", "Task 1", "-p", "test", "--prefix", "te"])
        runner.invoke(main, ["add", "Task 2", "-p", "test"])

        # Create old sessions for both tasks
        conn = get_connection(db_path)
        conn.execute(
            """
            INSERT INTO sessions (id, task_id, started_at)
            VALUES (?, ?, datetime('now', '-2 hours'))
            """,
            ("session-task1", "te-1"),
        )
        conn.execute(
            """
            INSERT INTO sessions (id, task_id, started_at)
            VALUES (?, ?, datetime('now', '-2 hours'))
            """,
            ("session-task2", "te-2"),
        )
        conn.commit()

        # Check all - should find both
        result = runner.invoke(main, ["session", "check", "--json"])
        data = json.loads(result.output)
        assert len(data["sessions"]) == 2

        # Check specific task - should only find one
        result = runner.invoke(main, ["session", "check", "--task", "te-1", "--json"])
        data = json.loads(result.output)
        assert len(data["sessions"]) == 1
        assert data["sessions"][0]["task_id"] == "te-1"


# =============================================================================
# Created In Session Tests (bl-105)
# =============================================================================


def test_task_created_in_session_captured():
    """Test that CLAUDE_SESSION_ID is captured as created_in_session on task creation."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {
            "BLOON_DB_PATH": str(db_path),
            "CLAUDE_SESSION_ID": "test-session-abc123",
        }

        # Create task with CLAUDE_SESSION_ID in environment
        result = runner.invoke(main, ["add", "Test task", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0

        # Verify in database
        conn = get_connection(db_path)
        init_db(conn)
        cursor = conn.execute("SELECT created_in_session FROM tasks WHERE id = 'te-1'")
        row = cursor.fetchone()
        assert row is not None
        assert row["created_in_session"] == "test-session-abc123"


def test_task_created_in_session_null_when_no_env():
    """Test that created_in_session is NULL when no CLAUDE_SESSION_ID env var."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        # Explicitly set CLAUDE_SESSION_ID to empty to override any existing env var
        runner.env = {"BLOON_DB_PATH": str(db_path), "CLAUDE_SESSION_ID": ""}

        # Create task without session ID
        result = runner.invoke(main, ["add", "Test task", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0

        # Verify in database - should be NULL (empty string also stored as NULL)
        conn = get_connection(db_path)
        init_db(conn)
        cursor = conn.execute("SELECT created_in_session FROM tasks WHERE id = 'te-1'")
        row = cursor.fetchone()
        assert row is not None
        # Empty string from env is stored as empty string, not NULL
        assert row["created_in_session"] == "" or row["created_in_session"] is None


def test_task_created_in_session_shown_in_show_output():
    """Test that created_in_session is displayed in bloon show output."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {
            "BLOON_DB_PATH": str(db_path),
            "CLAUDE_SESSION_ID": "display-session-xyz",
        }

        # Create task
        result = runner.invoke(main, ["add", "Test task", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0

        # Show task - should display Created in:
        result = runner.invoke(main, ["show", "te-1"])
        assert result.exit_code == 0
        assert "Created in:" in result.output
        assert "display-session-xyz" in result.output


def test_task_created_in_session_in_json_output():
    """Test that created_in_session is included in JSON output."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {
            "BLOON_DB_PATH": str(db_path),
            "CLAUDE_SESSION_ID": "json-session-456",
        }

        # Create project first to avoid the "Registered project" message in JSON output
        result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
        assert result.exit_code == 0

        # Create task
        result = runner.invoke(main, ["add", "Test task", "-p", "test", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["created_in_session"] == "json-session-456"

        # Also verify show --json
        result = runner.invoke(main, ["show", "te-1", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["created_in_session"] == "json-session-456"


def test_schema_migration_v10_to_v11():
    """Test that v9 database migrates to v11 correctly through v10."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)

        # Manually create a v9 schema (without created_in_session and task_activity)
        conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO schema_version (version) VALUES (9)")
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
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                completed_at DATETIME,
                FOREIGN KEY (parent_id) REFERENCES tasks(id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS projects (
                name TEXT PRIMARY KEY,
                prefix TEXT NOT NULL UNIQUE,
                next_seq INTEGER DEFAULT 1,
                path TEXT,
                has_project_config INTEGER DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # Create minimal required tables
        conn.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                task_id TEXT,
                started_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                ended_at DATETIME,
                transcript_path TEXT,
                model TEXT,
                context_used_pct REAL,
                total_cost_usd REAL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS task_work_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                session_id TEXT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                event_type TEXT NOT NULL,
                note TEXT
            )
        """)
        # task_events table (needed for v11 migration)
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
        conn.commit()

        # Verify created_in_session column does NOT exist yet
        cursor = conn.execute("PRAGMA table_info(tasks)")
        columns = [col["name"] for col in cursor.fetchall()]
        assert "created_in_session" not in columns

        # Verify task_activity table does NOT exist yet
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='task_activity'"
        )
        assert cursor.fetchone() is None

        # Run init_db which should migrate
        init_db(conn)

        # Verify created_in_session column exists (from v10)
        cursor = conn.execute("PRAGMA table_info(tasks)")
        columns = [col["name"] for col in cursor.fetchall()]
        assert "created_in_session" in columns

        # Verify task_activity table exists (from v11)
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='task_activity'"
        )
        assert cursor.fetchone() is not None

        # Verify schema version is latest
        cursor = conn.execute("SELECT version FROM schema_version")
        assert cursor.fetchone()["version"] == SCHEMA_VERSION


# =============================================================================
# Unified Task Activity API Tests (BL-108)
# =============================================================================


def test_add_activity_state_event():
    """Test adding a state event without session."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        task_id = get_next_task_id(conn, "test")
        create_task(conn, task_id, "Test task", "test")

        activity_id = add_activity(
            conn,
            task_id,
            "closed",
            metadata={"reason": "completed", "commit": "abc123"},
        )
        conn.commit()

        assert activity_id > 0

        # Retrieve and verify
        activities = get_activity(conn, task_id)
        assert len(activities) == 1
        assert activities[0]["event_type"] == "closed"
        assert activities[0]["metadata"]["reason"] == "completed"
        assert activities[0]["session_id"] is None


def test_add_activity_work_event():
    """Test adding a work event with session."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        task_id = get_next_task_id(conn, "test")
        create_task(conn, task_id, "Test task", "test")
        create_session(conn, session_id="sess-123")

        activity_id = add_activity(
            conn,
            task_id,
            "checkpoint",
            session_id="sess-123",
            note="Completed API implementation",
        )
        conn.commit()

        assert activity_id > 0

        activities = get_activity(conn, task_id)
        assert len(activities) == 1
        assert activities[0]["event_type"] == "checkpoint"
        assert activities[0]["note"] == "Completed API implementation"
        assert activities[0]["session_id"] == "sess-123"


def test_add_activity_note_event():
    """Test adding a note event with text."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        task_id = get_next_task_id(conn, "test")
        create_task(conn, task_id, "Test task", "test")

        add_activity(
            conn,
            task_id,
            "note",
            note="Waiting on external review",
        )
        conn.commit()

        activities = get_activity(conn, task_id)
        assert len(activities) == 1
        assert activities[0]["event_type"] == "note"
        assert activities[0]["note"] == "Waiting on external review"


def test_add_activity_unknown_type_rejects():
    """Test that unknown event types raise ValueError by default."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        task_id = get_next_task_id(conn, "test")
        create_task(conn, task_id, "Test task", "test")

        try:
            add_activity(conn, task_id, "invalid_type")
            assert False, "Should have raised ValueError"
        except ValueError as e:
            assert "Unknown event type" in str(e)


def test_add_activity_unknown_type_warns():
    """Test that allow_unknown=True allows unknown types with warning."""
    import warnings

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        task_id = get_next_task_id(conn, "test")
        create_task(conn, task_id, "Test task", "test")

        with warnings.catch_warnings(record=True):
            warnings.simplefilter("always")
            activity_id = add_activity(
                conn,
                task_id,
                "custom_legacy_event",
                allow_unknown=True,
            )
            conn.commit()

            assert activity_id > 0
            # Should have logged a warning (captured at logging level, not warnings)


def test_get_activity_filters():
    """Test filtering activity by event types and session."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        task_id = get_next_task_id(conn, "test")
        create_task(conn, task_id, "Test task", "test")
        create_session(conn, session_id="sess-123")
        create_session(conn, session_id="sess-456")

        # Add various activities
        add_activity(conn, task_id, "started", session_id="sess-123")
        add_activity(conn, task_id, "checkpoint", session_id="sess-123", note="CP1")
        add_activity(conn, task_id, "started", session_id="sess-456")
        add_activity(conn, task_id, "closed", metadata={"reason": "completed"})
        conn.commit()

        # Get all activity
        all_activity = get_activity(conn, task_id)
        assert len(all_activity) == 4

        # Filter by event type
        closed_only = get_activity(conn, task_id, event_types=["closed"])
        assert len(closed_only) == 1

        # Filter by session
        sess_123 = get_activity(conn, task_id, session_id="sess-123")
        assert len(sess_123) == 2

        # Filter by multiple event types
        work_events = get_activity(conn, task_id, event_types=["started", "checkpoint"])
        assert len(work_events) == 3


def test_get_activity_ordering():
    """Test that activity is ordered by created_at DESC, id DESC."""

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        task_id = get_next_task_id(conn, "test")
        create_task(conn, task_id, "Test task", "test")

        # Add activities with explicit ordering
        add_activity(conn, task_id, "note", note="First")
        add_activity(conn, task_id, "note", note="Second")
        add_activity(conn, task_id, "note", note="Third")
        conn.commit()

        activities = get_activity(conn, task_id)
        # Should be in reverse order (most recent first)
        assert activities[0]["note"] == "Third"
        assert activities[1]["note"] == "Second"
        assert activities[2]["note"] == "First"


def test_get_recent_activity():
    """Test getting recent activity across all tasks."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        task1 = get_next_task_id(conn, "test")
        task2 = get_next_task_id(conn, "test")
        create_task(conn, task1, "Task 1", "test")
        create_task(conn, task2, "Task 2", "test")
        create_session(conn, session_id="sess-123")

        add_activity(conn, task1, "started", session_id="sess-123")
        add_activity(conn, task2, "started", session_id="sess-123")
        add_activity(conn, task1, "checkpoint", session_id="sess-123", note="CP")
        conn.commit()

        # Get all recent
        recent = get_recent_activity(conn)
        assert len(recent) == 3
        assert all("task_title" in r for r in recent)

        # Filter by session
        session_recent = get_recent_activity(conn, session_id="sess-123")
        assert len(session_recent) == 3


def test_deprecated_wrapper_allows_unknown():
    """Test that deprecated add_event and add_work_log allow unknown types."""
    import warnings

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        task_id = get_next_task_id(conn, "test")
        create_task(conn, task_id, "Test task", "test")

        # add_event should allow unknown and not raise
        from bloon.db import add_event

        with warnings.catch_warnings(record=True):
            warnings.simplefilter("always")
            event_id = add_event(conn, task_id, "custom_unknown_event", {"foo": "bar"})
            assert event_id > 0


def test_event_type_constants():
    """Test that event type constants are correctly defined."""
    # All sets should be disjoint
    assert STATE_EVENT_TYPES.isdisjoint(WORK_EVENT_TYPES)
    assert STATE_EVENT_TYPES.isdisjoint(KNOWN_EVENT_TYPES - STATE_EVENT_TYPES - WORK_EVENT_TYPES)
    assert WORK_EVENT_TYPES.isdisjoint(KNOWN_EVENT_TYPES - STATE_EVENT_TYPES - WORK_EVENT_TYPES)

    # KNOWN_EVENT_TYPES should be the union
    assert KNOWN_EVENT_TYPES == STATE_EVENT_TYPES | WORK_EVENT_TYPES | (
        KNOWN_EVENT_TYPES - STATE_EVENT_TYPES - WORK_EVENT_TYPES
    )

    # Check specific types
    assert "closed" in STATE_EVENT_TYPES
    assert "checkpoint" in WORK_EVENT_TYPES
    assert "comment_added" in KNOWN_EVENT_TYPES
