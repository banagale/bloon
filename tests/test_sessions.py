"""Tests for session tracking database operations."""

import tempfile
from pathlib import Path

from bloon.db import (
    add_work_log,
    create_project,
    create_session,
    create_task,
    end_session,
    get_active_session_for_task,
    get_connection,
    get_interrupted_sessions,
    get_next_task_id,
    get_session,
    get_total_session_time,
    get_work_log,
    get_recent_work_log,
    init_db,
    list_sessions,
    update_session,
    WORK_LOG_EVENT_TYPES,
)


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
    """Test that invalid event types are rejected."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        task_id = get_next_task_id(conn, "test")
        create_task(conn, task_id, "Test task", "test")

        try:
            add_work_log(conn, task_id=task_id, event_type="invalid")
            assert False, "Should have raised ValueError"
        except ValueError as e:
            assert "invalid" in str(e).lower()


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
    """Test that v8 database migrates to v9 correctly."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)

        # Manually create a realistic v8 schema (enough columns for indexes)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY)"
        )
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
                notes TEXT,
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

        # Verify schema version is 9
        cursor = conn.execute("SELECT version FROM schema_version")
        assert cursor.fetchone()["version"] == 9


def test_fresh_install_schema_v9():
    """Test fresh database gets schema v9."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        cursor = conn.execute("SELECT version FROM schema_version")
        assert cursor.fetchone()["version"] == 9

        # Verify tables exist
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='sessions'"
        )
        assert cursor.fetchone() is not None

        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='task_work_log'"
        )
        assert cursor.fetchone() is not None
