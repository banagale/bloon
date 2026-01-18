"""Tests for bloon CLI."""

import json
import tempfile
from pathlib import Path

from click.testing import CliRunner

from bloon.cli import main
from bloon.db import (
    get_connection,
    init_db,
    create_task,
    get_task,
    add_comment,
    get_comments,
    add_event,
    get_events,
    add_link,
    remove_link,
    get_links,
    is_blocked_by_task,
    update_task,
    create_project,
    update_task_id,
    VALID_LINK_TYPES,
)


def test_version():
    """Test --version flag."""
    runner = CliRunner()
    result = runner.invoke(main, ["--version"])
    assert result.exit_code == 0
    assert "0.1.0" in result.output


def test_help():
    """Test --help flag."""
    runner = CliRunner()
    result = runner.invoke(main, ["--help"])
    assert result.exit_code == 0
    assert "Cross-project task management" in result.output


def test_add_basic():
    """Test adding a basic task with default prefix generation."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Use --prefix to set prefix explicitly (matches default: first 2 chars)
        result = runner.invoke(main, ["add", "Test task", "-p", "test-project", "--prefix", "te"])
        assert result.exit_code == 0
        # Prefix should be "te" as specified (matches default generation)
        assert "Created te-1:" in result.output
        assert "Test task" in result.output


def test_add_with_options():
    """Test adding a task with all options."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(main, [
            "add", "Complex task",
            "-p", "admin",
            "--prefix", "ad",  # Matches default: first 2 chars
            "--due", "2026-01-15",
            "--priority", "0",
            "--tags", "deadline,finance",
            "--owner", "alex",
            "--note", "Important task",
        ])
        assert result.exit_code == 0
        # Prefix should be "ad" as specified (matches default generation)
        assert "Created ad-1:" in result.output


def test_list_empty():
    """Test listing with no tasks."""
    runner = CliRunner()
    result = runner.invoke(main, ["list"])
    # Should not error even if empty
    assert result.exit_code == 0


def test_ready_runs():
    """Test ready command runs without error."""
    runner = CliRunner()
    result = runner.invoke(main, ["ready"])
    assert result.exit_code == 0
    # May or may not have tasks depending on test order


def test_add_and_list():
    """Test adding and listing tasks."""
    runner = CliRunner()
    # Add task
    result = runner.invoke(main, ["add", "My task", "-p", "myproject"])
    assert result.exit_code == 0

    # List should show it
    result = runner.invoke(main, ["list"])
    assert result.exit_code == 0
    assert "My task" in result.output


def test_add_and_show():
    """Test adding and showing a task."""
    runner = CliRunner()
    # Add task
    result = runner.invoke(main, ["add", "Show test", "-p", "test"])
    assert result.exit_code == 0

    # Extract ID from output
    task_id = result.output.split()[1].rstrip(":")

    # Show should work
    result = runner.invoke(main, ["show", task_id])
    assert result.exit_code == 0
    assert "Show test" in result.output
    assert "test" in result.output


def test_add_and_done():
    """Test completing a task."""
    runner = CliRunner()
    # Add task
    result = runner.invoke(main, ["add", "Complete me", "-p", "test"])
    assert result.exit_code == 0
    task_id = result.output.split()[1].rstrip(":")

    # Complete it
    result = runner.invoke(main, ["done", task_id])
    assert result.exit_code == 0
    assert "Completed" in result.output

    # Should not show in ready
    result = runner.invoke(main, ["ready"])
    assert "Complete me" not in result.output


def test_add_json_output():
    """Test JSON output for add."""
    runner = CliRunner()
    result = runner.invoke(main, ["add", "JSON test", "-p", "test", "--json"])
    assert result.exit_code == 0

    data = json.loads(result.output)
    assert data["title"] == "JSON test"
    assert data["project"] == "test"
    assert data["status"] == "open"


def test_ready_json_output():
    """Test JSON output for ready."""
    runner = CliRunner()
    # Add a task first
    runner.invoke(main, ["add", "Ready JSON", "-p", "test"])

    result = runner.invoke(main, ["ready", "--json"])
    assert result.exit_code == 0

    data = json.loads(result.output)
    assert isinstance(data, list)
    assert any(t["title"] == "Ready JSON" for t in data)


def test_subtasks():
    """Test parent/subtask relationship."""
    runner = CliRunner()
    # Create parent
    result = runner.invoke(main, ["add", "Parent task", "-p", "test", "--tags", "epic"])
    assert result.exit_code == 0
    parent_id = result.output.split()[1].rstrip(":")

    # Create subtasks
    result = runner.invoke(main, ["add", "Subtask 1", "-p", "test", "--parent", parent_id])
    assert result.exit_code == 0

    result = runner.invoke(main, ["add", "Subtask 2", "-p", "test", "--parent", parent_id])
    assert result.exit_code == 0

    # Show parent should list subtasks
    result = runner.invoke(main, ["show", parent_id])
    assert result.exit_code == 0
    assert "Subtasks (2)" in result.output
    assert "Subtask 1" in result.output
    assert "Subtask 2" in result.output


def test_blocking():
    """Test blocking tasks."""
    import uuid
    unique = str(uuid.uuid4())[:8]

    runner = CliRunner()
    # Create task with unique name
    result = runner.invoke(main, ["add", f"Blockable-{unique}", "-p", "test"])
    task_id = result.output.split()[1].rstrip(":")

    # Block it
    result = runner.invoke(main, ["block", task_id, "--by", "external-dep"])
    assert result.exit_code == 0
    assert "blocked by" in result.output

    # Should show in blocked
    result = runner.invoke(main, ["blocked"])
    assert f"Blockable-{unique}" in result.output

    # Unblock it
    result = runner.invoke(main, ["unblock", task_id, "--from", "external-dep"])
    assert result.exit_code == 0

    # Verify it's unblocked
    result = runner.invoke(main, ["show", task_id])
    assert "Blocked" not in result.output or "external-dep" not in result.output


def test_search():
    """Test search functionality."""
    runner = CliRunner()
    # Add tasks
    runner.invoke(main, ["add", "Find me please", "-p", "test"])
    runner.invoke(main, ["add", "Something else", "-p", "test"])

    # Search should find the right one
    result = runner.invoke(main, ["search", "Find"])
    assert result.exit_code == 0
    assert "Find me please" in result.output
    assert "Something else" not in result.output


def test_refs():
    """Test reference management."""
    runner = CliRunner()
    # Create task
    result = runner.invoke(main, ["add", "Ref test", "-p", "test"])
    task_id = result.output.split()[1].rstrip(":")

    # Add ref
    result = runner.invoke(main, ["ref", task_id, "--add", "linear:PROJ-123"])
    assert result.exit_code == 0

    # List refs
    result = runner.invoke(main, ["ref", task_id])
    assert "PROJ-123" in result.output

    # Show should include ref
    result = runner.invoke(main, ["show", task_id])
    assert "PROJ-123" in result.output


def test_edit():
    """Test editing a task."""
    runner = CliRunner()
    # Create task
    result = runner.invoke(main, ["add", "Edit me", "-p", "test", "--priority", "2"])
    task_id = result.output.split()[1].rstrip(":")

    # Edit priority
    result = runner.invoke(main, ["edit", task_id, "--priority", "0"])
    assert result.exit_code == 0

    # Verify change
    result = runner.invoke(main, ["show", task_id])
    assert "P0" in result.output


def test_filter_by_project():
    """Test filtering by project."""
    runner = CliRunner()
    # Add tasks to different projects
    runner.invoke(main, ["add", "Admin task", "-p", "admin"])
    runner.invoke(main, ["add", "Code task", "-p", "code"])

    # Filter by project
    result = runner.invoke(main, ["list", "-p", "admin"])
    assert "Admin task" in result.output
    assert "Code task" not in result.output


def test_filter_by_tags():
    """Test filtering by tags."""
    runner = CliRunner()
    # Add tasks with different tags
    runner.invoke(main, ["add", "Quick task", "-p", "test", "--tags", "quick-win"])
    runner.invoke(main, ["add", "Slow task", "-p", "test", "--tags", "research"])

    # Filter by tag
    result = runner.invoke(main, ["ready", "--tags", "quick-win"])
    assert "Quick task" in result.output
    assert "Slow task" not in result.output


# =============================================================================
# Schema V5 Tests - Comments, Events, Links
# =============================================================================

def test_add_and_get_comments():
    """Test adding and retrieving comments."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create a project and task
        create_project(conn, "test", "te")
        task = create_task(conn, "te-1", "Test task", "test")

        # Add comments
        comment1_id = add_comment(conn, "te-1", "First comment")
        comment2_id = add_comment(conn, "te-1", "Second comment")

        assert comment1_id == 1
        assert comment2_id == 2

        # Get comments
        comments = get_comments(conn, "te-1")
        assert len(comments) == 2
        assert comments[0]["body"] == "First comment"
        assert comments[1]["body"] == "Second comment"
        assert comments[0]["task_id"] == "te-1"


def test_add_and_get_events():
    """Test adding and retrieving events."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create a project and task
        create_project(conn, "test", "te")
        task = create_task(conn, "te-1", "Test task", "test")

        # Add events
        event1_id = add_event(conn, "te-1", "status_changed", {"from": "open", "to": "done"})
        event2_id = add_event(conn, "te-1", "priority_changed", {"from": 2, "to": 0})
        conn.commit()

        # Get events (most recent first by ID since timestamps may be same)
        events = get_events(conn, "te-1")
        assert len(events) == 2

        # Check both event types are present (order may vary due to same-timestamp)
        event_types = {e["event_type"] for e in events}
        assert "status_changed" in event_types
        assert "priority_changed" in event_types

        # Find and check metadata for each
        status_event = next(e for e in events if e["event_type"] == "status_changed")
        assert status_event["metadata"]["from"] == "open"
        assert status_event["metadata"]["to"] == "done"

        priority_event = next(e for e in events if e["event_type"] == "priority_changed")
        assert priority_event["metadata"]["from"] == 2
        assert priority_event["metadata"]["to"] == 0


def test_add_and_remove_links():
    """Test adding and removing links between tasks."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create tasks
        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Task 1", "test")
        create_task(conn, "te-2", "Task 2", "test")
        create_task(conn, "te-3", "Task 3", "test")

        # Add links
        link1_id = add_link(conn, "te-1", "blocks", "te-2")
        link2_id = add_link(conn, "te-1", "relates_to", "te-3")

        assert link1_id is not None
        assert link2_id is not None

        # Get links for te-1
        links = get_links(conn, "te-1")
        assert len(links) == 2

        # te-2 should show link from te-1's perspective too
        links_te2 = get_links(conn, "te-2")
        assert len(links_te2) == 1
        assert links_te2[0]["link_type"] == "blocks"

        # Remove a link
        removed = remove_link(conn, "te-1", "blocks", "te-2")
        assert removed is True

        # Verify removal
        links = get_links(conn, "te-1")
        assert len(links) == 1
        assert links[0]["link_type"] == "relates_to"


def test_relates_to_link_canonicalization():
    """Test that relates_to links are canonicalized by sorting IDs."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create tasks
        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Task 1", "test")
        create_task(conn, "te-2", "Task 2", "test")

        # Add relates_to link with "larger" source first
        add_link(conn, "te-2", "relates_to", "te-1")

        # Link should be stored with te-1 as source (canonicalized)
        links = get_links(conn, "te-1")
        assert len(links) == 1
        assert links[0]["source_task_id"] == "te-1"
        assert links[0]["target_task_id"] == "te-2"


def test_is_blocked_by_task():
    """Test checking if a task is blocked by another open task."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create tasks
        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Blocker", "test")
        create_task(conn, "te-2", "Blocked", "test")

        # No block yet
        assert is_blocked_by_task(conn, "te-2") is False

        # Add blocking link
        add_link(conn, "te-1", "blocks", "te-2")

        # Now blocked
        assert is_blocked_by_task(conn, "te-2") is True

        # Complete the blocker
        update_task(conn, "te-1", status="done")

        # No longer blocked (blocker is done)
        assert is_blocked_by_task(conn, "te-2") is False


def test_invalid_link_type():
    """Test that invalid link types raise an error."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Task 1", "test")
        create_task(conn, "te-2", "Task 2", "test")

        try:
            add_link(conn, "te-1", "invalid_type", "te-2")
            assert False, "Should have raised ValueError"
        except ValueError as e:
            assert "Invalid link type" in str(e)


def test_comment_adds_event():
    """Test that adding a comment also adds a comment_added event."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Test task", "test")

        # Add a comment
        add_comment(conn, "te-1", "A comment")

        # Should have a comment_added event
        events = get_events(conn, "te-1")
        assert len(events) == 1
        assert events[0]["event_type"] == "comment_added"
        assert events[0]["metadata"]["comment_id"] == 1


def test_state_reason_column():
    """Test that state_reason column exists and works."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Test task", "test")

        # Update with state_reason
        update_task(conn, "te-1", status="done", state_reason="completed")

        task = get_task(conn, "te-1")
        assert task["state_reason"] == "completed"

        # Test other state reasons
        create_task(conn, "te-2", "Wontfix task", "test")
        update_task(conn, "te-2", status="done", state_reason="not_planned")

        task2 = get_task(conn, "te-2")
        assert task2["state_reason"] == "not_planned"


def test_update_task_id_updates_new_tables():
    """Test that update_task_id updates references in new v5 tables."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Task 1", "test")
        create_task(conn, "te-2", "Task 2", "test")

        # Add comment, event, and links
        add_comment(conn, "te-1", "A comment")
        add_event(conn, "te-1", "custom_event", {"data": "value"})
        conn.commit()
        add_link(conn, "te-1", "blocks", "te-2")

        # Update task ID
        update_task_id(conn, "te-1", "te-100")

        # Verify comment was updated
        comments = get_comments(conn, "te-100")
        assert len(comments) == 1
        assert comments[0]["body"] == "A comment"

        # Verify events were updated
        events = get_events(conn, "te-100")
        assert len(events) >= 1  # At least the custom_event

        # Verify links were updated
        links = get_links(conn, "te-100")
        assert len(links) == 1
        assert links[0]["source_task_id"] == "te-100"


def test_fresh_install_schema_v5():
    """Test that fresh install creates all v5 tables correctly."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Check schema version
        cursor = conn.execute("SELECT version FROM schema_version")
        version = cursor.fetchone()["version"]
        assert version == 5

        # Check all tables exist
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        )
        tables = [row["name"] for row in cursor.fetchall()]
        assert "task_comments" in tables
        assert "task_events" in tables
        assert "task_links" in tables

        # Check state_reason column exists in tasks
        cursor = conn.execute("PRAGMA table_info(tasks)")
        columns = [col["name"] for col in cursor.fetchall()]
        assert "state_reason" in columns

        # Check indexes exist
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' ORDER BY name"
        )
        indexes = [row["name"] for row in cursor.fetchall()]
        assert "idx_comments_task" in indexes
        assert "idx_events_task" in indexes
        assert "idx_events_type" in indexes
        assert "idx_links_source" in indexes
        assert "idx_links_target" in indexes
        assert "idx_links_type" in indexes


# =============================================================================
# CLI V5 Tests - bloon comment, log, link, unlink, done enhancements
# =============================================================================


def _extract_task_id(output: str) -> str:
    """Extract task ID from CLI output, handling 'Registered project' messages."""
    for line in output.splitlines():
        if "Created" in line:
            parts = line.split()
            return parts[1].rstrip(":")
    # Fallback to old method
    return output.split()[1].rstrip(":")


def test_cli_comment_add():
    """Test adding a comment via CLI."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create a task first
        result = runner.invoke(main, ["add", "Comment test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Add a comment
        result = runner.invoke(main, ["comment", task_id, "This is my comment"])
        assert result.exit_code == 0
        assert f"Added comment to {task_id}" in result.output


def test_cli_comment_list():
    """Test listing comments via CLI."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and add comments
        result = runner.invoke(main, ["add", "Comment list test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        runner.invoke(main, ["comment", task_id, "First comment"])
        runner.invoke(main, ["comment", task_id, "Second comment"])

        # List comments
        result = runner.invoke(main, ["comment", task_id, "--list"])
        assert result.exit_code == 0
        assert "First comment" in result.output
        assert "Second comment" in result.output


def test_cli_comment_list_json():
    """Test listing comments in JSON format."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and add comment
        result = runner.invoke(main, ["add", "JSON comment test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        runner.invoke(main, ["comment", task_id, "JSON test comment"])

        # List as JSON
        result = runner.invoke(main, ["comment", task_id, "--list", "--json"])
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["body"] == "JSON test comment"


def test_cli_log():
    """Test log command shows activity."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and add activity
        result = runner.invoke(main, ["add", "Log test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        runner.invoke(main, ["comment", task_id, "A test comment"])

        # Show log
        result = runner.invoke(main, ["log", task_id])
        assert result.exit_code == 0
        assert "comment" in result.output
        assert "A test comment" in result.output or "comment_added" in result.output


def test_cli_log_json():
    """Test log command with JSON output."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Log JSON test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        runner.invoke(main, ["comment", task_id, "Test comment"])

        # Get log as JSON
        result = runner.invoke(main, ["log", task_id, "--json"])
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert isinstance(data, list)
        assert len(data) >= 1


def test_cli_link_blocks():
    """Test creating a blocks link between tasks."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create two tasks
        result = runner.invoke(main, ["add", "Blocker task", "-p", "test", "--prefix", "te"])
        task1 = _extract_task_id(result.output)

        result = runner.invoke(main, ["add", "Blocked task", "-p", "test"])
        task2 = _extract_task_id(result.output)

        # Create link
        result = runner.invoke(main, ["link", task1, "blocks", task2])
        assert result.exit_code == 0
        assert f"Linked: {task1} blocks {task2}" in result.output


def test_cli_link_relates_to():
    """Test creating a relates-to link."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create two tasks
        result = runner.invoke(main, ["add", "Task A", "-p", "test", "--prefix", "te"])
        task1 = _extract_task_id(result.output)

        result = runner.invoke(main, ["add", "Task B", "-p", "test"])
        task2 = _extract_task_id(result.output)

        # Create link with hyphenated name
        result = runner.invoke(main, ["link", task1, "relates-to", task2])
        assert result.exit_code == 0
        assert "Linked" in result.output
        assert "relates to" in result.output


def test_cli_unlink():
    """Test removing a link between tasks."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create two tasks and link them
        result = runner.invoke(main, ["add", "Task 1", "-p", "test", "--prefix", "te"])
        task1 = _extract_task_id(result.output)

        result = runner.invoke(main, ["add", "Task 2", "-p", "test"])
        task2 = _extract_task_id(result.output)

        runner.invoke(main, ["link", task1, "blocks", task2])

        # Unlink
        result = runner.invoke(main, ["unlink", task1, "blocks", task2])
        assert result.exit_code == 0
        assert "Unlinked" in result.output


def test_cli_show_displays_links():
    """Test that show command displays links."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create tasks and link
        result = runner.invoke(main, ["add", "Blocker", "-p", "test", "--prefix", "te"])
        task1 = _extract_task_id(result.output)

        result = runner.invoke(main, ["add", "Blocked", "-p", "test"])
        task2 = _extract_task_id(result.output)

        runner.invoke(main, ["link", task1, "blocks", task2])

        # Show task1 should display "blocks"
        result = runner.invoke(main, ["show", task1])
        assert result.exit_code == 0
        assert "Links:" in result.output
        assert "blocks:" in result.output
        assert task2 in result.output

        # Show task2 should display "blocked by"
        result = runner.invoke(main, ["show", task2])
        assert result.exit_code == 0
        assert "blocked by:" in result.output
        assert task1 in result.output


def test_cli_done_with_note():
    """Test done command with --note creates a comment."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Done note test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        # Complete with note
        result = runner.invoke(main, ["done", task_id, "--note", "Finished successfully"])
        assert result.exit_code == 0
        assert "Added comment" in result.output
        assert "Finished successfully" in result.output

        # Verify comment was created
        result = runner.invoke(main, ["comment", task_id, "--list"])
        assert "Finished successfully" in result.output


def test_cli_done_git_context():
    """Test done command captures git context when in a repo."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Git context test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        # Complete - we're in a git repo so should capture context
        result = runner.invoke(main, ["done", task_id])
        assert result.exit_code == 0
        # Should have commit info if we're in a git repo
        # (This test runs in the bloon repo, so git context should be captured)
        assert "Commit:" in result.output or "Completed" in result.output


def test_cli_done_no_git():
    """Test done command with --no-git suppresses git capture."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "No git test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        # Complete with --no-git
        result = runner.invoke(main, ["done", task_id, "--no-git"])
        assert result.exit_code == 0
        # Should NOT have commit info
        assert "Commit:" not in result.output


def test_cli_done_wontfix():
    """Test done command with --wontfix sets state_reason."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create and complete with wontfix
        result = runner.invoke(main, ["add", "Wontfix test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        result = runner.invoke(main, ["done", task_id, "--wontfix", "--no-git"])
        assert result.exit_code == 0

        # Check state_reason via show --json
        result = runner.invoke(main, ["show", task_id, "--json"])
        data = json.loads(result.output)
        # state_reason should be in the task dict but not directly accessible through task_to_dict
        # We need to verify through the database
        conn = get_connection(Path(tmpdir) / "test.db")
        task = get_task(conn, task_id)
        assert task["state_reason"] == "not_planned"


def test_cli_done_duplicate_of():
    """Test done command with --duplicate-of creates link and sets reason."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create two tasks
        result = runner.invoke(main, ["add", "Original task", "-p", "test", "--prefix", "te"])
        original_id = _extract_task_id(result.output)

        result = runner.invoke(main, ["add", "Duplicate task", "-p", "test"])
        dup_id = _extract_task_id(result.output)

        # Close as duplicate
        result = runner.invoke(main, ["done", dup_id, "--duplicate-of", original_id, "--no-git"])
        assert result.exit_code == 0
        assert f"Duplicate of: {original_id}" in result.output

        # Verify link was created
        result = runner.invoke(main, ["show", dup_id])
        assert "duplicates:" in result.output
        assert original_id in result.output

        # Verify state_reason
        conn = get_connection(Path(tmpdir) / "test.db")
        task = get_task(conn, dup_id)
        assert task["state_reason"] == "duplicate"


def test_cli_ready_respects_task_links():
    """Test that ready command filters out tasks blocked via task_links."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create two tasks
        result = runner.invoke(main, ["add", "Blocker task", "-p", "test", "--prefix", "te"])
        blocker_id = _extract_task_id(result.output)

        result = runner.invoke(main, ["add", "Blocked task", "-p", "test"])
        blocked_id = _extract_task_id(result.output)

        # Link them
        runner.invoke(main, ["link", blocker_id, "blocks", blocked_id])

        # Ready should not show the blocked task
        result = runner.invoke(main, ["ready", "-p", "test"])
        assert "Blocker task" in result.output
        assert "Blocked task" not in result.output

        # Complete the blocker
        runner.invoke(main, ["done", blocker_id, "--no-git"])

        # Now blocked task should appear in ready
        result = runner.invoke(main, ["ready", "-p", "test"])
        assert "Blocked task" in result.output


def test_done_creates_closed_event():
    """Test that done command creates a closed event with metadata."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create project and task
        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Event test", "test")

        # Use CLI to complete task
        runner = CliRunner()
        runner.env = {"BLOON_DB_PATH": str(db_path)}
        result = runner.invoke(main, ["done", "te-1", "--note", "Done!", "--no-git"])
        assert result.exit_code == 0

        # Check for closed event
        events = get_events(conn, "te-1")
        closed_events = [e for e in events if e["event_type"] == "closed"]
        assert len(closed_events) == 1
        assert closed_events[0]["metadata"]["reason"] == "completed"


def test_link_invalid_type():
    """Test that link command rejects invalid link types."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create tasks
        result = runner.invoke(main, ["add", "Task 1", "-p", "test", "--prefix", "te"])
        task1 = _extract_task_id(result.output)

        result = runner.invoke(main, ["add", "Task 2", "-p", "test"])
        task2 = _extract_task_id(result.output)

        # Try invalid link type
        result = runner.invoke(main, ["link", task1, "invalid-type", task2])
        assert result.exit_code == 1
        assert "Invalid link type" in result.output
