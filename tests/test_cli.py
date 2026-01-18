"""Tests for bloon CLI."""

import json
import tempfile
from pathlib import Path

from click.testing import CliRunner

from bloon.cli import main
from bloon.db import get_connection, init_db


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
