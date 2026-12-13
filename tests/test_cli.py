"""Tests for bloon CLI."""

import json
import os
import tempfile
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.cli.hooks import generate_settings_for_source_hooks, get_hooks_source_dir
from bloon.cli.projects import check_hooks_installed
from bloon.config import get_project_for_linear_team
from bloon.db import (
    SCHEMA_VERSION,
    add_activity,
    add_attachment_from_bytes,
    add_comment,
    add_link,
    add_ref,
    create_project,
    create_task,
    get_activity,
    get_comments,
    get_connection,
    get_files_dir,
    get_links,
    get_task,
    get_task_aliases,
    get_task_attachments,
    init_db,
    is_blocked_by_task,
    link_attachment,
    move_task,
    remove_link,
    resolve_task_alias,
    search_by_ref,
    set_focus,
    update_task,
    update_task_id,
)


def _extract_task_id(output: str) -> str:
    """Extract task ID from CLI output, handling 'Registered project' messages."""
    for line in output.splitlines():
        if "Created" in line:
            parts = line.split()
            return parts[1].rstrip(":")
    # Fallback to old method
    return output.split()[1].rstrip(":")


def test_version():
    """Test --version flag."""
    runner = CliRunner()
    result = runner.invoke(main, ["--version"])
    assert result.exit_code == 0
    from bloon import __version__

    assert __version__ in result.output


@pytest.mark.parametrize("command_path", [("init",), ("hooks", "check")])
def test_duplicate_command_registration_fails(command_path):
    group = main
    for name in command_path[:-1]:
        group = group.commands[name]
    name = command_path[-1]
    original = group.commands[name]

    with pytest.raises(ValueError, match=f"Duplicate command '{name}'"):
        group.add_command(click.Command(name))

    assert group.commands[name] is original


def test_help():
    """Test --help flag."""
    runner = CliRunner()
    result = runner.invoke(main, ["--help"])
    assert result.exit_code == 0
    assert "Cross-project task management" in result.output


def test_did_you_mean_suggestion():
    """Test fuzzy 'did you mean' suggestions for unknown commands."""
    runner = CliRunner()
    result = runner.invoke(main, ["commet"])
    assert result.exit_code != 0
    assert "No such command 'commet'" in result.output
    assert "Did you mean:" in result.output
    assert "'comment'" in result.output


def test_did_you_mean_no_match():
    """Test that totally wrong commands don't show suggestions."""
    runner = CliRunner()
    result = runner.invoke(main, ["xyzzzfoo"])
    assert result.exit_code != 0
    assert "No such command 'xyzzzfoo'" in result.output
    assert "Did you mean:" not in result.output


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


def test_add_with_note():
    """Test adding a task with --note creates a comment."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(
            main,
            [
                "add",
                "Task with note",
                "-p",
                "test",
                "--prefix",
                "te",
                "--note",
                "Some important context",
            ],
        )
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)
        assert task_id == "te-1"

        # Verify the comment was created
        conn = get_connection(db_path)
        comments = get_comments(conn, task_id)
        assert len(comments) == 1
        assert comments[0]["body"] == "Some important context"
        conn.close()


def test_add_with_note_json():
    """Test --note is included in JSON output."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Register project first so "Registered project" message doesn't mix with JSON
        runner.invoke(main, ["project", "add", "test", "--prefix", "te"])

        result = runner.invoke(
            main,
            ["add", "Task with note", "-p", "test", "--note", "Context for AI", "--json"],
        )
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["note"] == "Context for AI"
        assert data["id"] == "te-1"

        # Verify the comment was also persisted in the database
        conn = get_connection(db_path)
        comments = get_comments(conn, data["id"])
        assert len(comments) == 1
        assert comments[0]["body"] == "Context for AI"
        conn.close()


def test_add_without_note_no_comment():
    """Test that adding a task without --note creates no comments."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(
            main,
            ["add", "Task without note", "-p", "test", "--prefix", "te"],
        )
        assert result.exit_code == 0

        conn = get_connection(db_path)
        comments = get_comments(conn, "te-1")
        assert len(comments) == 0
        conn.close()


def test_add_cwd_auto_detect():
    """Test that add auto-detects project from cwd via project-config.yaml."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create project-config.yaml in tmpdir
        config_path = Path(tmpdir) / "project-config.yaml"
        config_path.write_text("schema_version: 1\nrepo: myproject\n")

        # Register project first
        runner.invoke(main, ["project", "add", "myproject", "--prefix", "my"])

        # Add task from within the project dir (no -p needed)
        prev_cwd = os.getcwd()
        try:
            os.chdir(tmpdir)
            result = runner.invoke(main, ["add", "Auto-detected task"])
            assert result.exit_code == 0
            assert "my-1" in result.output
            assert "Auto-detected task" in result.output
        finally:
            os.chdir(prev_cwd)


def test_add_no_project_errors():
    """Test that add errors when no project specified and none detected."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Run from tmpdir with no project-config.yaml
        prev_cwd = os.getcwd()
        try:
            os.chdir(tmpdir)
            result = runner.invoke(main, ["add", "Orphan task"])
            assert result.exit_code != 0
            assert "No project specified" in result.output
        finally:
            os.chdir(prev_cwd)


def test_add_with_options():
    """Test adding a task with all options."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(
            main,
            [
                "add",
                "Complex task",
                "-p",
                "admin",
                "--prefix",
                "ad",  # Matches default: first 2 chars
                "--due",
                "2026-01-15",
                "--priority",
                "0",
                "--tags",
                "deadline,finance",
                "--owner",
                "alex",
                "--description",
                "Important task",
            ],
        )
        assert result.exit_code == 0
        # Prefix should be "ad" as specified (matches default generation)
        assert "Created ad-1:" in result.output


def test_list_empty():
    """Test listing with no tasks."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(main, ["list", "--global"])
        # Should not error even if empty
        assert result.exit_code == 0


def test_ready_runs():
    """Test ready command runs without error."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(main, ["ready"])
        assert result.exit_code == 0


def test_add_and_list():
    """Test adding and listing tasks."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Add task
        result = runner.invoke(main, ["add", "My task", "-p", "myproject", "--prefix", "my"])
        assert result.exit_code == 0

        # List with --global should show it (no cwd project match)
        result = runner.invoke(main, ["list", "--global"])
        assert result.exit_code == 0
        assert "My task" in result.output


def test_list_cwd_auto_detect():
    """Test that list auto-detects project from cwd via project-config.yaml."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create project-config.yaml in tmpdir
        config_path = Path(tmpdir) / "project-config.yaml"
        config_path.write_text("schema_version: 1\nrepo: myproject\n")

        # Add tasks in two projects
        runner.invoke(main, ["add", "My task", "-p", "myproject", "--prefix", "my"])
        runner.invoke(main, ["add", "Other task", "-p", "other", "--prefix", "ot"])

        # List from within the project dir should only show myproject tasks
        prev_cwd = os.getcwd()
        try:
            os.chdir(tmpdir)
            result = runner.invoke(main, ["list"])
            assert result.exit_code == 0
            assert "My task" in result.output
            assert "Other task" not in result.output
        finally:
            os.chdir(prev_cwd)

        # List with --global should show both
        result = runner.invoke(main, ["list", "--global"])
        assert result.exit_code == 0
        assert "My task" in result.output
        assert "Other task" in result.output


def test_add_and_show():
    """Test adding and showing a task."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Add task
        result = runner.invoke(main, ["add", "Show test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0

        # Extract ID from output
        task_id = _extract_task_id(result.output)

        # Show should work
        result = runner.invoke(main, ["show", task_id])
        assert result.exit_code == 0
        assert "Show test" in result.output
        assert "test" in result.output


def test_add_and_done():
    """Test completing a task."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Add task
        result = runner.invoke(main, ["add", "Complete me", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Complete it
        result = runner.invoke(main, ["done", task_id])
        assert result.exit_code == 0
        assert "Completed" in result.output

        # Should not show in ready
        result = runner.invoke(main, ["ready", "--global"])
        assert "Complete me" not in result.output


def test_add_json_output():
    """Test JSON output for add."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(main, ["add", "JSON test", "-p", "test", "--prefix", "te", "--json"])
        assert result.exit_code == 0

        # Find the JSON part (skip "Registered project..." line if present)
        output = result.output
        json_start = output.find("{")
        if json_start != -1:
            output = output[json_start:]

        data = json.loads(output)
        assert data["title"] == "JSON test"
        assert data["project"] == "test"
        assert data["status"] == "open"


def test_ready_json_output():
    """Test JSON output for ready."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Add a task first
        runner.invoke(main, ["add", "Ready JSON", "-p", "test", "--prefix", "te"])

        result = runner.invoke(main, ["ready", "--global", "--json"])
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert isinstance(data, list)
        assert any(t["title"] == "Ready JSON" for t in data)


def test_subtasks():
    """Test parent/subtask relationship."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create parent
        result = runner.invoke(
            main, ["add", "Parent task", "-p", "test", "--prefix", "te", "--tags", "epic"]
        )
        assert result.exit_code == 0
        parent_id = _extract_task_id(result.output)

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
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Blockable task", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        # Block it
        result = runner.invoke(main, ["block", task_id, "--by", "external-dep"])
        assert result.exit_code == 0
        assert "blocked by" in result.output

        # Should show in blocked
        result = runner.invoke(main, ["blocked", "--global"])
        assert "Blockable task" in result.output

        # Unblock it
        result = runner.invoke(main, ["unblock", task_id, "--from", "external-dep"])
        assert result.exit_code == 0

        # Verify it's unblocked
        result = runner.invoke(main, ["show", task_id])
        assert "Blocked" not in result.output or "external-dep" not in result.output


def test_search():
    """Test search functionality."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Add tasks
        runner.invoke(main, ["add", "Find me please", "-p", "test", "--prefix", "te"])
        runner.invoke(main, ["add", "Something else", "-p", "test"])

        # Search should find the right one
        result = runner.invoke(main, ["search", "Find", "--global"])
        assert result.exit_code == 0
        assert "Find me please" in result.output
        assert "Something else" not in result.output


def test_search_by_ref():
    """Test search by ref functionality."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task with a ref
        result = runner.invoke(
            main,
            [
                "add",
                "Linear Issue Task",
                "-p",
                "test",
                "--prefix",
                "te",
                "--ref",
                "linear:PROJ-9008",
            ],
        )
        assert result.exit_code == 0
        _extract_task_id(result.output)

        # Create another task without ref
        result = runner.invoke(main, ["add", "Other task", "-p", "test"])
        assert result.exit_code == 0

        # Search by exact ref
        result = runner.invoke(main, ["search", "--ref", "linear:PROJ-9008", "--global"])
        assert result.exit_code == 0
        assert "Linear Issue Task" in result.output
        assert "Other task" not in result.output

        # Search by partial ref (just prefix and partial value)
        result = runner.invoke(main, ["search", "--ref", "linear:PROJ", "--global"])
        assert result.exit_code == 0
        assert "Linear Issue Task" in result.output

        # Search by ref type only
        result = runner.invoke(main, ["search", "--ref", "linear:", "--global"])
        assert result.exit_code == 0
        assert "Linear Issue Task" in result.output


def test_search_by_ref_json():
    """Test search by ref with JSON output."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task with ref
        result = runner.invoke(
            main,
            [
                "add",
                "JSON Ref Task",
                "-p",
                "test",
                "--prefix",
                "te",
                "--ref",
                "github:example/bloon#42",
            ],
        )
        assert result.exit_code == 0

        # Search by ref with JSON output
        result = runner.invoke(main, ["search", "--ref", "github:", "--global", "--json"])
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["title"] == "JSON Ref Task"


def test_search_by_ref_quiet():
    """Test search by ref with quiet output (IDs only)."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task with ref
        result = runner.invoke(
            main,
            [
                "add",
                "Quiet Ref Task",
                "-p",
                "test",
                "--prefix",
                "te",
                "--ref",
                "url:https://docs.example.com",
            ],
        )
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Search by ref with quiet output
        result = runner.invoke(main, ["search", "--ref", "url:", "--global", "-q"])
        assert result.exit_code == 0
        assert task_id in result.output
        # Quiet mode should not show title
        assert "Quiet Ref Task" not in result.output


def test_search_by_ref_with_project_filter():
    """Test search by ref with project filter."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create tasks in different projects with same ref type
        result = runner.invoke(
            main,
            [
                "add",
                "Project A Task",
                "-p",
                "projecta",
                "--prefix",
                "pa",
                "--ref",
                "linear:PROJ-100",
            ],
        )
        assert result.exit_code == 0

        result = runner.invoke(
            main,
            [
                "add",
                "Project B Task",
                "-p",
                "projectb",
                "--prefix",
                "pb",
                "--ref",
                "linear:PROJ-200",
            ],
        )
        assert result.exit_code == 0

        # Search with project filter
        result = runner.invoke(main, ["search", "--ref", "linear:", "-p", "projecta"])
        assert result.exit_code == 0
        assert "Project A Task" in result.output
        assert "Project B Task" not in result.output


def test_search_by_ref_no_match():
    """Test search by ref with no matches."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create a task without the ref we'll search for
        result = runner.invoke(main, ["add", "Some Task", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0

        # Search for non-existent ref
        result = runner.invoke(main, ["search", "--ref", "jira:TICKET-999", "--global"])
        assert result.exit_code == 0
        assert "No tasks matching" in result.output


def test_search_error_both_query_and_ref():
    """Test search errors when both QUERY and --ref are provided."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(main, ["search", "query", "--ref", "linear:PROJ"])
        assert result.exit_code == 1
        assert "Cannot use both" in result.output


def test_search_error_no_query_or_ref():
    """Test search errors when neither QUERY nor --ref nor --has-attachments is provided."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(main, ["search"])
        assert result.exit_code == 1
        assert "Must provide QUERY, --ref, or --has-attachments" in result.output


def test_refs():
    """Test reference management."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Ref test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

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
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(
            main, ["add", "Edit me", "-p", "test", "--prefix", "te", "--priority", "2"]
        )
        task_id = _extract_task_id(result.output)

        # Edit priority
        result = runner.invoke(main, ["edit", task_id, "--priority", "0"])
        assert result.exit_code == 0

        # Verify change
        result = runner.invoke(main, ["show", task_id])
        assert "P0" in result.output


def test_filter_by_project():
    """Test filtering by project."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Add tasks to different projects
        runner.invoke(main, ["add", "Admin task", "-p", "admin", "--prefix", "ad"])
        runner.invoke(main, ["add", "Code task", "-p", "code", "--prefix", "co"])

        # Filter by project
        result = runner.invoke(main, ["list", "-p", "admin"])
        assert "Admin task" in result.output
        assert "Code task" not in result.output


def test_filter_by_tags():
    """Test filtering by tags."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Add tasks with different tags
        runner.invoke(
            main, ["add", "Quick task", "-p", "test", "--prefix", "te", "--tags", "quick-win"]
        )
        runner.invoke(main, ["add", "Slow task", "-p", "test", "--tags", "research"])

        # Filter by tag
        result = runner.invoke(main, ["ready", "--global", "--tags", "quick-win"])
        assert "Quick task" in result.output
        assert "Slow task" not in result.output


def test_filter_by_ref_type():
    """Test filtering by ref type."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Add tasks
        result = runner.invoke(main, ["add", "Task with PR", "-p", "test", "--prefix", "te"])
        task_with_pr = _extract_task_id(result.output)

        result = runner.invoke(main, ["add", "Task with branch", "-p", "test"])
        task_with_branch = _extract_task_id(result.output)

        result = runner.invoke(main, ["add", "Task no ref", "-p", "test"])
        _extract_task_id(result.output)

        # Add refs
        runner.invoke(main, ["ref", task_with_pr, "--add", "pr:https://github.com/org/repo/pull/1"])
        runner.invoke(main, ["ref", task_with_branch, "--add", "branch:feature/test"])

        # Filter by ref type: pr
        result = runner.invoke(main, ["list", "-p", "test", "--ref-type", "pr"])
        assert "Task with PR" in result.output
        assert "Task with branch" not in result.output
        assert "Task no ref" not in result.output

        # Filter by ref type: branch
        result = runner.invoke(main, ["list", "-p", "test", "--ref-type", "branch"])
        assert "Task with PR" not in result.output
        assert "Task with branch" in result.output
        assert "Task no ref" not in result.output

        # Filter by NO ref type: pr (tasks without PR refs)
        result = runner.invoke(main, ["list", "-p", "test", "--no-ref-type", "pr"])
        assert "Task with PR" not in result.output
        assert "Task with branch" in result.output
        assert "Task no ref" in result.output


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
        create_task(conn, "te-1", "Test task", "test")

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


def test_search_by_ref_db():
    """Test search_by_ref function directly."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create project and tasks
        create_project(conn, "test", "te")
        create_project(conn, "other", "ot")

        create_task(conn, "te-1", "Task with Linear ref", "test")
        add_ref(conn, "te-1", "linear", "PROJ-9008")

        create_task(conn, "te-2", "Task with GitHub ref", "test")
        add_ref(conn, "te-2", "github", "example/bloon#42")

        create_task(conn, "ot-1", "Other project task", "other")
        add_ref(conn, "ot-1", "linear", "PROJ-3000")

        # Search by exact match
        results = search_by_ref(conn, "linear:PROJ-9008")
        assert len(results) == 1
        assert results[0]["title"] == "Task with Linear ref"

        # Search by partial match
        results = search_by_ref(conn, "linear:PROJ")
        assert len(results) == 2
        titles = {r["title"] for r in results}
        assert "Task with Linear ref" in titles
        assert "Other project task" in titles

        # Search by ref type only
        results = search_by_ref(conn, "linear:")
        assert len(results) == 2

        # Search with project filter
        results = search_by_ref(conn, "linear:", project="test")
        assert len(results) == 1
        assert results[0]["title"] == "Task with Linear ref"

        # Search for non-existent ref
        results = search_by_ref(conn, "jira:")
        assert len(results) == 0


def test_search_ref_cli_is_global_by_default():
    """Ref search should not be constrained by cwd project auto-detection."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        project_dir = Path(tmpdir) / "orchestrator"
        project_dir.mkdir()
        (project_dir / "project-config.yaml").write_text("repo: orchestrator\n")
        env = {"BLOON_DB_PATH": str(db_path)}

        runner.invoke(main, ["project", "add", "orchestrator", "--prefix", "or"], env=env)
        runner.invoke(main, ["project", "add", "product", "--prefix", "pd"], env=env)
        result = runner.invoke(
            main,
            [
                "add",
                "-p",
                "product",
                "Shadow: PROJ-624 Split large page tests",
                "--ref",
                "linear:PROJ-624",
            ],
            env=env,
        )
        assert result.exit_code == 0

        old_cwd = os.getcwd()
        os.chdir(project_dir)
        try:
            result = runner.invoke(
                main,
                ["search", "--ref", "linear:PROJ-624", "--json"],
                env=env,
            )
        finally:
            os.chdir(old_cwd)
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert [task["id"] for task in data] == ["pd-1"]


def test_add_and_get_activity():
    """Test adding and retrieving activity events."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create a project and task
        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Test task", "test")

        # Add events
        add_activity(conn, "te-1", "status_changed", metadata={"from": "open", "to": "done"})
        add_activity(conn, "te-1", "priority_changed", metadata={"from": 2, "to": 0})
        conn.commit()

        # Get events (most recent first by ID since timestamps may be same)
        events = get_activity(conn, "te-1")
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


def test_completed_blocker_converts_outgoing_blocks_to_related_once():
    """Resolved completion preserves outgoing dependencies as related links."""
    with tempfile.TemporaryDirectory() as tmpdir:
        conn = get_connection(Path(tmpdir) / "test.db")
        init_db(conn)
        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Blocker", "test")
        create_task(conn, "te-2", "Dependent", "test")
        create_task(conn, "te-3", "Other dependent", "test")
        add_link(conn, "te-1", "blocks", "te-2")
        add_link(conn, "te-1", "blocks", "te-3")

        update_task(conn, "te-1", status="done", state_reason="completed")

        links = conn.execute(
            "SELECT source_task_id, target_task_id, link_type "
            "FROM task_links ORDER BY target_task_id"
        ).fetchall()
        assert [(r["source_task_id"], r["target_task_id"], r["link_type"]) for r in links] == [
            ("te-1", "te-2", "relates_to"),
            ("te-1", "te-3", "relates_to"),
        ]
        update_task(conn, "te-1", status="done", state_reason="completed")
        assert conn.execute("SELECT COUNT(*) FROM task_links").fetchone()[0] == 2


def test_non_resolved_completion_does_not_convert_blockers():
    """Canceled, duplicate, and status-only closures retain blocks links."""
    with tempfile.TemporaryDirectory() as tmpdir:
        conn = get_connection(Path(tmpdir) / "test.db")
        init_db(conn)
        create_project(conn, "test", "te")
        for task_id in ("te-1", "te-2", "te-3", "te-4"):
            create_task(conn, task_id, task_id, "test")
        add_link(conn, "te-1", "blocks", "te-2")
        add_link(conn, "te-3", "blocks", "te-4")

        update_task(conn, "te-1", status="done", state_reason="not_planned")
        update_task(conn, "te-3", status="done")

        assert (
            conn.execute("SELECT COUNT(*) FROM task_links WHERE link_type = 'blocks'").fetchone()[0]
            == 2
        )


def test_completed_blocker_keeps_existing_related_collision():
    """An existing related edge wins while the blocks edge is removed."""
    with tempfile.TemporaryDirectory() as tmpdir:
        conn = get_connection(Path(tmpdir) / "test.db")
        init_db(conn)
        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Blocker", "test")
        create_task(conn, "te-2", "Dependent", "test")
        add_link(conn, "te-1", "relates_to", "te-2")
        add_link(conn, "te-1", "blocks", "te-2")

        update_task(conn, "te-1", status="done", state_reason="completed")

        links = conn.execute(
            "SELECT link_type, COUNT(*) AS count FROM task_links GROUP BY link_type"
        ).fetchall()
        assert [(row["link_type"], row["count"]) for row in links] == [("relates_to", 1)]


def test_completed_blocker_audit_uses_canonical_related_endpoints():
    """Related-link audit activity follows canonical endpoint ordering."""
    with tempfile.TemporaryDirectory() as tmpdir:
        conn = get_connection(Path(tmpdir) / "test.db")
        init_db(conn)
        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Dependent", "test")
        create_task(conn, "te-2", "Blocker", "test")
        add_link(conn, "te-2", "blocks", "te-1")

        update_task(conn, "te-2", status="done", state_reason="completed")

        removed = [
            event
            for event in get_activity(conn, "te-2")
            if event["event_type"] == "link_removed"
            and event["metadata"]["conversion"] == "completed_to_related"
        ]
        added = [
            event
            for event in get_activity(conn, "te-1")
            if event["event_type"] == "link_added"
            and event["metadata"]["conversion"] == "completed_to_related"
        ]

        assert removed[0]["metadata"]["target_id"] == "te-1"
        assert added[0]["metadata"]["target_id"] == "te-2"


def test_completed_blocker_rolls_back_when_conversion_activity_fails(monkeypatch):
    """A conversion failure rolls back status, links, and activity together."""
    import bloon.db as db

    with tempfile.TemporaryDirectory() as tmpdir:
        conn = get_connection(Path(tmpdir) / "test.db")
        init_db(conn)
        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Blocker", "test")
        create_task(conn, "te-2", "Dependent", "test")
        add_link(conn, "te-1", "blocks", "te-2")

        original_add_activity = db.add_activity

        def fail_on_conversion_activity(conn_arg, task_id, event_type, **kwargs):
            metadata = kwargs.get("metadata") or {}
            if event_type == "link_added" and metadata.get("conversion") == "completed_to_related":
                raise RuntimeError("injected conversion failure")
            return original_add_activity(conn_arg, task_id, event_type, **kwargs)

        monkeypatch.setattr(db, "add_activity", fail_on_conversion_activity)

        try:
            update_task(conn, "te-1", status="done", state_reason="completed")
        except RuntimeError as exc:
            assert str(exc) == "injected conversion failure"
        else:
            raise AssertionError("conversion failure should be raised")

        assert conn.in_transaction is False
        assert get_task(conn, "te-1")["status"] == "open"
        assert (
            conn.execute(
                "SELECT link_type FROM task_links WHERE source_task_id = 'te-1'"
            ).fetchone()[0]
            == "blocks"
        )
        assert not [
            event
            for event in get_activity(conn, "te-1")
            if event["metadata"] and event["metadata"].get("conversion")
        ]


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
        events = get_activity(conn, "te-1")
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
        add_activity(conn, "te-1", "field_changed", metadata={"field": "title"})
        conn.commit()
        add_link(conn, "te-1", "blocks", "te-2")

        # Update task ID
        update_task_id(conn, "te-1", "te-100")

        # Verify comment was updated
        comments = get_comments(conn, "te-100")
        assert len(comments) == 1
        assert comments[0]["body"] == "A comment"

        # Verify events were updated
        events = get_activity(conn, "te-100")
        assert len(events) >= 1  # At least the field_changed event

        # Verify links were updated
        links = get_links(conn, "te-100")
        assert len(links) == 1
        assert links[0]["source_task_id"] == "te-100"


def test_fresh_install_schema_current():
    """Test that fresh install creates all current schema tables correctly."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Check schema version
        cursor = conn.execute("SELECT version FROM schema_version")
        version = cursor.fetchone()["version"]
        assert version == SCHEMA_VERSION

        # Check all tables exist
        cursor = conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
        tables = [row["name"] for row in cursor.fetchall()]
        assert "task_comments" in tables
        assert "task_events" in tables
        assert "task_links" in tables
        assert "attachments" in tables
        assert "task_attachments" in tables
        assert "sessions" in tables
        assert "task_work_log" in tables
        assert "task_activity" in tables  # New in v11
        assert "work_queue" in tables  # New in v12
        assert "task_aliases" in tables  # New in v15

        # Check state_reason and expectations columns exist in tasks
        cursor = conn.execute("PRAGMA table_info(tasks)")
        columns = [col["name"] for col in cursor.fetchall()]
        assert "state_reason" in columns
        assert "expectations" in columns  # New in v14
        assert "description" in columns  # Renamed from notes in v16
        assert "notes" not in columns

        # Check path and has_project_config columns exist in projects
        cursor = conn.execute("PRAGMA table_info(projects)")
        columns = [col["name"] for col in cursor.fetchall()]
        assert "path" in columns
        assert "has_project_config" in columns

        # Check indexes exist
        cursor = conn.execute("SELECT name FROM sqlite_master WHERE type='index' ORDER BY name")
        indexes = [row["name"] for row in cursor.fetchall()]
        assert "idx_comments_task" in indexes
        assert "idx_events_task" in indexes
        assert "idx_events_type" in indexes
        assert "idx_links_source" in indexes
        assert "idx_links_target" in indexes
        assert "idx_links_type" in indexes
        assert "idx_task_attachments_task" in indexes
        assert "idx_task_attachments_hash" in indexes
        # New v11 indexes
        assert "idx_activity_task_time" in indexes
        assert "idx_activity_session_time" in indexes
        assert "idx_activity_type" in indexes


# =============================================================================
# CLI V5 Tests - bloon comment, log, link, unlink, done enhancements
# =============================================================================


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
        assert "Added comment" in result.output
        assert task_id in result.output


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


def test_cli_comments_alias():
    """Test 'comments' plural alias resolves to 'comment' command."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and add a comment
        result = runner.invoke(main, ["add", "Alias test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)
        runner.invoke(main, ["comment", task_id, "Test comment"])

        # 'comments' (plural) should work and list comments (no message = list mode)
        result = runner.invoke(main, ["comments", task_id])
        assert result.exit_code == 0
        assert "Test comment" in result.output


def test_cli_note_alias():
    """Test 'note' alias resolves to 'comment' command."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Note alias test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        # 'note' should work as alias for 'comment' (add mode)
        result = runner.invoke(main, ["note", task_id, "Test note"])
        assert result.exit_code == 0

        # Verify the comment was added
        result = runner.invoke(main, ["comment", task_id, "--list"])
        assert result.exit_code == 0
        assert "Test note" in result.output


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


def test_cli_comment_edit():
    """Test editing a comment via CLI using per-task number."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and add a comment
        result = runner.invoke(main, ["add", "Edit comment test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        result = runner.invoke(main, ["comment", task_id, "Original text"])
        assert result.exit_code == 0

        # Edit comment #1 (per-task number, not global ID)
        result = runner.invoke(main, ["comment", task_id, "--edit", "1", "Updated text"])
        assert result.exit_code == 0
        assert "Updated comment #1" in result.output

        # Verify the edit took effect
        result = runner.invoke(main, ["comment", task_id, "--list", "--json"])
        data = json.loads(result.output)
        assert data[0]["body"] == "Updated text"


def test_cli_comment_edit_missing_text():
    """Test that editing a comment without new text fails."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(main, ["add", "Edit no text test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        # Try to edit without providing new text
        result = runner.invoke(main, ["comment", task_id, "--edit", "1"])
        assert result.exit_code == 1
        assert "New text required" in result.output


def test_cli_comment_edit_not_found():
    """Test editing a nonexistent comment number."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(main, ["add", "Edit not found test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        result = runner.invoke(main, ["comment", task_id, "--edit", "999", "New text"])
        assert result.exit_code == 1
        assert "Comment #999 not found" in result.output


def test_cli_comment_delete():
    """Test deleting a comment via CLI using per-task number."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and add a comment
        result = runner.invoke(main, ["add", "Delete comment test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        runner.invoke(main, ["comment", task_id, "To be deleted"])

        # Delete comment #1 (per-task number)
        result = runner.invoke(main, ["comment", task_id, "--delete", "1"])
        assert result.exit_code == 0
        assert "Deleted comment #1" in result.output

        # Verify it's gone
        result = runner.invoke(main, ["comment", task_id, "--list", "--json"])
        data = json.loads(result.output)
        assert len(data) == 0


def test_cli_comment_delete_not_found():
    """Test deleting a nonexistent comment number."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(
            main, ["add", "Delete not found test", "-p", "test", "--prefix", "te"]
        )
        task_id = _extract_task_id(result.output)

        result = runner.invoke(main, ["comment", task_id, "--delete", "999"])
        assert result.exit_code == 1
        assert "Comment #999 not found" in result.output


def test_cli_comment_list_shows_numbers():
    """Test that comment list output shows per-task sequential numbers."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(main, ["add", "Number display test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        runner.invoke(main, ["comment", task_id, "First comment"])
        runner.invoke(main, ["comment", task_id, "Second comment"])

        # Check that the default list shows per-task numbers #1, #2
        result = runner.invoke(main, ["comment", task_id, "--list"])
        assert result.exit_code == 0
        assert "#1" in result.output
        assert "#2" in result.output
        assert "First comment" in result.output
        assert "Second comment" in result.output

        # JSON should include both number and global id
        result = runner.invoke(main, ["comment", task_id, "--list", "--json"])
        data = json.loads(result.output)
        assert data[0]["number"] == 1
        assert data[1]["number"] == 2
        assert "id" in data[0]  # global ID still present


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
        json.loads(result.output)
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
        events = get_activity(conn, "te-1")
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


# =============================================================================
# Shadow Command Tests
# =============================================================================


def test_cli_shadow_with_title():
    """Test shadow command with explicit title (no linearis lookup)."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create shadow task with explicit title (need --create flag)
        result = runner.invoke(
            main,
            [
                "shadow",
                "PROJ-9008",
                "--create",
                "-p",
                "product",
                "--prefix",
                "pd",
                "-t",
                "Shadow: Test Linear Issue",
            ],
        )
        assert result.exit_code == 0
        assert "Created pd-1:" in result.output
        assert "Shadow: Test Linear Issue" in result.output
        assert "linear:PROJ-9008" in result.output

        # Verify task was created with correct ref
        task_id = _extract_task_id(result.output)
        result = runner.invoke(main, ["show", task_id])
        assert "Shadow: Test Linear Issue" in result.output
        assert "PROJ-9008" in result.output


def test_cli_shadow_with_note():
    """Test shadow command with --description option."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(
            main,
            [
                "shadow",
                "PROJ-9999",
                "--create",
                "-p",
                "orchestrator",
                "--prefix",
                "or",
                "-t",
                "Shadow: Description Test",
                "--description",
                "This is my shadow description",
            ],
        )
        assert result.exit_code == 0

        # Verify description was saved
        task_id = _extract_task_id(result.output)
        result = runner.invoke(main, ["show", task_id])
        assert "This is my shadow description" in result.output


def test_cli_shadow_json_output():
    """Test shadow command with --json output."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(
            main,
            [
                "shadow",
                "PROJ-1234",
                "--create",
                "-p",
                "test",
                "--prefix",
                "te",
                "-t",
                "Shadow: JSON Test",
                "--json",
            ],
        )
        assert result.exit_code == 0

        # Output may contain project registration message before JSON
        # Find the JSON block starting with "{"
        json_start = result.output.find("{")
        assert json_start >= 0, "No JSON object found in output"
        data = json.loads(result.output[json_start:])
        assert data["title"] == "Shadow: JSON Test"
        assert data["project"] == "test"
        assert len(data["refs"]) == 1
        assert data["refs"][0]["type"] == "linear"
        assert data["refs"][0]["value"] == "PROJ-1234"


def test_cli_shadow_no_project_no_mapping():
    """shadow without -p fails with a helpful message when no team mapping exists."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        # Isolate both DB and config to avoid picking up real project mappings
        config_path = Path(tmpdir) / "config.yaml"
        runner.env = {
            "BLOON_DB_PATH": str(db_path),
            "BLOON_CONFIG_PATH": str(config_path),
        }

        result = runner.invoke(main, ["shadow", "PROJ-123", "--create", "-t", "Test"])
        assert result.exit_code != 0
        # Should suggest how to configure the mapping
        assert "No project found with Linear team 'PROJ'" in result.output
        assert "task:" in result.output
        assert "external:" in result.output
        assert "linear:" in result.output


def test_cli_shadow_no_title_no_linearis():
    """Test shadow command fails gracefully when linearis not available."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        # Create an environment where linearis doesn't exist
        runner.env = {"BLOON_DB_PATH": str(db_path), "PATH": ""}

        result = runner.invoke(
            main, ["shadow", "PROJ-9999", "--create", "-p", "test", "--prefix", "te"]
        )
        # Should fail because linearis is not found
        assert result.exit_code == 1
        assert "linearis" in result.output.lower() or "not found" in result.output.lower()


def test_cli_shadow_auto_detect_project():
    """Test shadow command auto-detects project from Linear team mapping."""
    import yaml

    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"

        # Create a project directory with project-config.yaml
        project_dir = Path(tmpdir) / "myproject"
        project_dir.mkdir()
        config_file = project_dir / "project-config.yaml"
        config_file.write_text(
            yaml.dump(
                {
                    "repo": "myproject",
                    "task": {"type": "bloon", "external": {"linear": {"team": "PROJ"}}},
                }
            )
        )

        # Create bloon config pointing to the project
        config_dir = Path(tmpdir) / ".config" / "bloon"
        config_dir.mkdir(parents=True)
        bloon_config = config_dir / "config.yaml"
        bloon_config.write_text(
            yaml.dump(
                {
                    "projects": {"myproject": {"path": str(project_dir)}},
                    "database": {"path": str(db_path)},
                }
            )
        )

        # Select the temporary config explicitly.
        runner.env = {
            "BLOON_DB_PATH": str(db_path),
            "BLOON_CONFIG_PATH": str(bloon_config),
        }

        # First, register the project with a prefix
        result = runner.invoke(main, ["project", "add", "myproject", "--prefix", "mp"])
        assert result.exit_code == 0

        # Create shadow task without -p flag - should auto-detect
        result = runner.invoke(
            main, ["shadow", "PROJ-9008", "--create", "-t", "Auto-detected project test"]
        )
        assert result.exit_code == 0
        assert "Created mp-1:" in result.output
        assert "Auto-detected project test" in result.output
        assert "linear:PROJ-9008" in result.output


def test_cli_shadow_invalid_linear_id_format():
    """Test shadow command rejects invalid Linear ID format during creation."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # No dash in ID (with --create to trigger validation)
        result = runner.invoke(main, ["shadow", "PROJ2082", "--create", "-t", "Test"])
        assert result.exit_code != 0
        assert "Invalid Linear ID format" in result.output


def test_cli_shadow_lookup():
    """Test shadow command lookup functionality (default behavior)."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # First create a shadow
        result = runner.invoke(
            main,
            [
                "shadow",
                "PROJ-1234",
                "--create",
                "-p",
                "test",
                "--prefix",
                "te",
                "-t",
                "Shadow: Test Issue",
            ],
        )
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Now lookup by external ID
        result = runner.invoke(main, ["shadow", "PROJ-1234"])
        assert result.exit_code == 0
        assert task_id in result.output
        assert "Shadow: Test Issue" in result.output


def test_cli_shadow_lookup_quiet():
    """Test shadow command lookup with --quiet flag."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create a shadow
        result = runner.invoke(
            main,
            [
                "shadow",
                "PROJ-5555",
                "--create",
                "-p",
                "test",
                "--prefix",
                "te",
                "-t",
                "Shadow: Quiet Test",
            ],
        )
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Lookup with --quiet
        result = runner.invoke(main, ["shadow", "PROJ-5555", "--quiet"])
        assert result.exit_code == 0
        assert result.output.strip() == task_id


def test_cli_shadow_lookup_partial_match():
    """Test shadow command partial matching."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create a shadow
        result = runner.invoke(
            main,
            [
                "shadow",
                "PROJ-7777",
                "--create",
                "-p",
                "test",
                "--prefix",
                "te",
                "-t",
                "Shadow: Partial Match Test",
            ],
        )
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Lookup with partial match (just the number)
        result = runner.invoke(main, ["shadow", "7777"])
        assert result.exit_code == 0
        assert task_id in result.output


def test_cli_shadow_lookup_not_found():
    """Test shadow command when no shadow exists."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Lookup non-existent shadow
        result = runner.invoke(main, ["shadow", "PROJ-9999"])
        assert result.exit_code == 1
        assert "No shadow found" in result.output
        assert "--create" in result.output


def test_cli_shadow_lookup_json():
    """Test shadow command lookup with --json output."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create a shadow
        result = runner.invoke(
            main,
            [
                "shadow",
                "PROJ-8888",
                "--create",
                "-p",
                "test",
                "--prefix",
                "te",
                "-t",
                "Shadow: JSON Lookup Test",
            ],
        )
        assert result.exit_code == 0

        # Lookup with --json
        result = runner.invoke(main, ["shadow", "PROJ-8888", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["found"] is True
        assert data["title"] == "Shadow: JSON Lookup Test"
        assert data["refs"][0]["value"] == "PROJ-8888"


def test_cli_shadow_lookup_focus():
    """Test shadow command lookup with --focus flag."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        claude_dir = Path(tmpdir) / ".claude"
        claude_dir.mkdir()
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create a shadow
        result = runner.invoke(
            main,
            [
                "shadow",
                "PROJ-6666",
                "--create",
                "-p",
                "test",
                "--prefix",
                "te",
                "-t",
                "Shadow: Focus Test",
            ],
        )
        assert result.exit_code == 0
        _extract_task_id(result.output)

        # Lookup with --focus (in the tmpdir where .claude exists)
        import os

        old_cwd = os.getcwd()
        try:
            os.chdir(tmpdir)
            result = runner.invoke(main, ["shadow", "PROJ-6666", "--focus"])
            assert result.exit_code == 0
            assert "Focus set to" in result.output
        finally:
            os.chdir(old_cwd)


# =============================================================================
# Context Command Tests
# =============================================================================


def test_cli_context_json():
    """Test context command with JSON output (default)."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task with some context
        result = runner.invoke(
            main,
            [
                "add",
                "Context test task",
                "-p",
                "test",
                "--prefix",
                "te",
                "--description",
                "This is a task description",
                "--done-when",
                "Tests pass",
            ],
        )
        task_id = _extract_task_id(result.output)

        # Add a comment
        runner.invoke(main, ["comment", task_id, "A helpful comment"])

        # Get context
        result = runner.invoke(main, ["context", task_id])
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert "task" in data
        assert "comments" in data
        assert "refs" in data["task"]
        assert "external" in data
        assert data["attachments"] == []
        assert data["primary_attachment"] is None
        assert data["omissions"] == []

        assert data["task"]["id"] == task_id
        assert data["task"]["title"] == "Context test task"
        assert data["task"]["description"] == "This is a task description"
        assert data["task"]["done_when"] == "Tests pass"

        assert len(data["comments"]) == 1
        assert data["comments"][0]["body"] == "A helpful comment"


def test_cli_context_markdown():
    """Test context command with markdown output."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(
            main,
            [
                "add",
                "Markdown context test",
                "-p",
                "test",
                "--prefix",
                "te",
                "--description",
                "Task description here",
                "--done-when",
                "Feature complete",
            ],
        )
        task_id = _extract_task_id(result.output)

        # Add comment
        runner.invoke(main, ["comment", task_id, "Comment for markdown"])

        # Get context as markdown
        result = runner.invoke(main, ["context", task_id, "--markdown"])
        assert result.exit_code == 0

        # Verify markdown structure
        assert f"# Task: {task_id}" in result.output
        assert "**Title:** Markdown context test" in result.output
        assert "**Status:** open" in result.output
        assert "## Description" in result.output
        assert "Task description here" in result.output
        assert "**Done when:** Feature complete" in result.output
        assert "## Comments" in result.output
        assert "Comment for markdown" in result.output


def test_cli_context_with_refs():
    """Test context command includes refs."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task with ref
        result = runner.invoke(
            main,
            [
                "add",
                "Ref context test",
                "-p",
                "test",
                "--prefix",
                "te",
                "--ref",
                "doc:/path/to/spec.md",
            ],
        )
        task_id = _extract_task_id(result.output)

        # Get context
        result = runner.invoke(main, ["context", task_id])
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert len(data["task"]["refs"]) == 1
        assert data["task"]["refs"][0]["type"] == "doc"
        assert data["task"]["refs"][0]["value"] == "/path/to/spec.md"


def test_cli_context_not_found():
    """Test context command with non-existent task."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(main, ["context", "nonexistent-123"])
        assert result.exit_code == 1
        assert "not found" in result.output


def test_cli_context_with_linear_ref_no_linearis():
    """Test context command handles missing linearis gracefully."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        # Create environment without linearis
        runner.env = {"BLOON_DB_PATH": str(db_path), "PATH": ""}

        # Create task with linear ref
        result = runner.invoke(
            main,
            ["add", "Linear ref test", "-p", "test", "--prefix", "te", "--ref", "linear:PROJ-999"],
        )
        task_id = _extract_task_id(result.output)

        # Get context - should not fail, but should include error
        result = runner.invoke(main, ["context", task_id])
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert "linear:PROJ-999" in data["external"]
        assert "error" in data["external"]["linear:PROJ-999"]
        assert data["omissions"][0]["command"] == f"bloon context {task_id} --json"


@pytest.fixture
def context_workspace():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        def run(*args: str) -> str:
            result = runner.invoke(main, list(args))
            assert result.exit_code == 0, (result.output, result.exception)
            return result.stdout

        task_id = _extract_task_id(run("add", "Example task", "-p", "example", "--prefix", "ex"))
        yield run, task_id, db_path


def test_cli_context_primary_matches_reader_and_tracks_selection(context_workspace):
    run, task_id, db_path = context_workspace
    brief_text = "---\nkey: value\n---\n\n# Example\n\n\x1b[31mBrief text\x1b[0m\n"
    brief = db_path.with_name("brief.md")
    brief.write_text(brief_text)
    other = db_path.with_name("other.txt")
    other.write_text("Secondary attachment body")
    run("comment", task_id, "Example comment")
    first = json.loads(run("attachment", "add", task_id, str(brief), "--primary", "--json"))
    second = json.loads(run("attachment", "add", task_id, str(other), "--json"))

    def context_json():
        return json.loads(run("context", task_id))

    output = run("context", task_id, "--markdown")
    read = run("read", task_id, "--markdown")
    primary_section = read[read.index("## Primary attachment:") :].split("\n## ", 1)[0].strip()
    assert primary_section in output
    assert output.index(primary_section) < output.index("## Comments")
    assert "\x1b" not in output
    assert "Secondary attachment body" not in output
    assert second["hash"] in output
    data = context_json()
    assert data["primary_attachment"] == {
        "hash": first["hash"],
        "text": brief_text.replace("\x1b", ""),
        "available": True,
    }
    assert [a["hash"] for a in data["attachments"]] == [first["hash"], second["hash"]]
    assert data["comments"][0]["body"] == "Example comment"
    assert data["omissions"][0]["command"] == f"bloon attachment show {second['hash']}"
    assert run("attachment", "show", second["hash"]) == "Secondary attachment body"

    conn = get_connection(db_path)
    with conn:
        conn.execute(
            "UPDATE task_attachments SET label = 'primary', added_at = ? WHERE hash = ?",
            ("2099-01-01 00:00:00", second["hash"]),
        )
    conn.close()
    data = context_json()
    assert data["primary_attachment"]["hash"] == first["hash"]
    assert [a["is_primary"] for a in data["attachments"]] == [True, False]
    assert data["attachments"][1]["label"] == "primary"

    run("attachment", "add", task_id, str(other), "--primary")
    assert context_json()["primary_attachment"]["hash"] == second["hash"]
    run("attachment", "remove", task_id, second["hash"])
    data = context_json()
    assert data["primary_attachment"] is None
    assert data["attachments"][0]["hash"] == first["hash"]
    output = run("context", task_id, "--markdown")
    assert "No brief is marked primary." in output
    assert f"bloon attachment add {task_id} FILE --primary" in output


@pytest.mark.parametrize(
    ("filename", "body", "reason"),
    [
        ("example.html", b"<html>Example</html>", "active content type"),
        ("example.svg", b"<svg>Example</svg>", "active content type"),
        ("example.png", b"\x89PNG\r\n\x1a\n" + bytes(32), "Not renderable as text"),
        ("example.bin", b"\x00\x01", "not on inline allowlist"),
        ("example.txt", b"a" * (5 * 1024 * 1024 + 1), "exceeds inline limit"),
    ],
)
def test_cli_context_excluded_primary(context_workspace, filename, body, reason):
    run, task_id, db_path = context_workspace
    path = db_path.with_name(filename)
    path.write_bytes(body)
    added = json.loads(run("attachment", "add", task_id, str(path), "--primary", "--json"))
    data = json.loads(run("context", task_id))
    assert data["primary_attachment"] == {"hash": added["hash"], "text": None, "available": True}
    notice = data["omissions"][0]
    assert reason in notice["reason"]
    dest = db_path.with_name("exported")
    run(*notice["command"].split()[1:-1], str(dest))
    assert dest.read_bytes() == body
    markdown = run("context", task_id, "--markdown")
    assert reason in markdown
    assert notice["command"] in markdown


def test_cli_context_missing_primary_does_not_create_store(context_workspace):
    run, task_id, db_path = context_workspace
    path = db_path.with_name("large.txt")
    path.write_bytes(b"a" * (600 * 1024))
    added = json.loads(run("attachment", "add", task_id, str(path), "--primary", "--json"))
    store = get_files_dir(db_path, create=False)
    saved = store.rename(db_path.with_name("saved"))

    data = json.loads(run("context", task_id))
    assert data["attachments"][0]["status"] == "missing"
    assert data["primary_attachment"] == {"hash": added["hash"], "text": None, "available": False}
    notice = data["omissions"][0]
    assert notice["diagnostic"] == "bloon verify --attachments"
    output = run("context", task_id, "--markdown")
    assert "Unavailable locally" in output
    assert "After recovery" in output
    assert notice["command"] in output
    run("read", task_id, "--markdown")
    assert not store.exists()
    saved.rename(store)


def test_cli_context_omissions_match_available_task_data(context_workspace, monkeypatch):
    run, task_id, db_path = context_workspace
    parent = _extract_task_id(run("add", "Parent task", "-p", "example"))
    child = _extract_task_id(run("add", "Child task", "-p", "example", "--parent", task_id))
    issue = {"identifier": "TEAM-123", "priority": 0, "title": "Example issue"}

    def fetch(identifier):
        assert identifier == issue["identifier"]
        return issue

    monkeypatch.setattr("bloon.cli.tasks.fetch_linear_issue", fetch)
    conn = get_connection(db_path)
    update_task(conn, task_id, parent_id=parent)
    add_link(conn, task_id, "relates_to", child)
    add_ref(conn, task_id, "doc", "/tmp/example.md", description="Reference details")
    add_ref(conn, task_id, "linear", issue["identifier"])
    add_ref(conn, task_id, "github", "example/repo#42")
    conn.close()
    data = json.loads(run("context", task_id))
    assert data["external"] == {"linear:TEAM-123": issue}
    assert data["task"]["parent_id"] == parent
    assert data["task"]["refs"][0]["description"] == "Reference details"
    assert {entry["material"]: entry["command"] for entry in data["omissions"]} == {
        "Parent task details": f"bloon read {parent} --markdown",
        "Subtasks and progress": f"bloon show {task_id} --json",
        "Task links": f"bloon show {task_id} --json",
        "GitHub issue example/repo#42": "gh issue view 42 --repo=example/repo",
    }
    output = run("context", task_id, "--markdown")
    assert f"**Parent:** {parent} (Parent task)" in output
    assert "reference descriptions" in output
    assert "other Linear fields" in output
    assert f"bloon context {task_id} --json" in output


def test_cli_project_list_json_includes_linear_config():
    """Test project list --json includes linear configuration from project-config.yaml."""
    import yaml

    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"

        # Create a project directory with project-config.yaml
        project_dir = Path(tmpdir) / "testproj"
        project_dir.mkdir()
        config_file = project_dir / "project-config.yaml"
        config_file.write_text(
            yaml.dump(
                {
                    "repo": "testproj",
                    "task": {"type": "bloon", "external": {"linear": {"team": "GAMMA"}}},
                }
            )
        )

        # Create bloon config pointing to the project
        config_dir = Path(tmpdir) / ".config" / "bloon"
        config_dir.mkdir(parents=True)
        bloon_config = config_dir / "config.yaml"
        bloon_config.write_text(
            yaml.dump(
                {
                    "projects": {"testproj": {"path": str(project_dir)}},
                    "database": {"path": str(db_path)},
                }
            )
        )

        runner.env = {
            "BLOON_DB_PATH": str(db_path),
            "BLOON_CONFIG_PATH": str(bloon_config),
        }

        # Register the project
        result = runner.invoke(main, ["project", "add", "testproj", "--prefix", "tp"])
        assert result.exit_code == 0

        # List projects as JSON
        result = runner.invoke(main, ["project", "list", "--json"])
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert len(data) == 1
        assert data[0]["name"] == "testproj"
        assert "external" in data[0]
        assert data[0]["external"]["linear"]["team"] == "GAMMA"


def test_cli_project_list_shows_hooks_status():
    """Test project list shows hooks installation status for each project."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"

        # Create a project directory with hooks installed
        project_with_hooks = Path(tmpdir) / "with-hooks"
        project_with_hooks.mkdir()
        claude_dir = project_with_hooks / ".claude"
        claude_dir.mkdir()
        settings = generate_settings_for_source_hooks(get_hooks_source_dir())
        (claude_dir / "settings.json").write_text(json.dumps(settings))

        # Create a project directory without hooks
        project_without_hooks = Path(tmpdir) / "without-hooks"
        project_without_hooks.mkdir()

        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Register projects
        result = runner.invoke(main, ["project", "add", "with-hooks", "--prefix", "wh"])
        assert result.exit_code == 0

        result = runner.invoke(main, ["project", "add", "without-hooks", "--prefix", "wo"])
        assert result.exit_code == 0

        result = runner.invoke(main, ["project", "add", "no-path", "--prefix", "np"])
        assert result.exit_code == 0

        # Set paths for two projects
        result = runner.invoke(main, ["project", "set-path", "with-hooks", str(project_with_hooks)])
        assert result.exit_code == 0

        result = runner.invoke(
            main, ["project", "set-path", "without-hooks", str(project_without_hooks)]
        )
        assert result.exit_code == 0

        # Test JSON output
        result = runner.invoke(main, ["project", "list", "--json"])
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert len(data) == 3

        # Build a dict by project name for easier assertions
        projects_by_name = {p["name"]: p for p in data}

        assert projects_by_name["with-hooks"]["hooks_installed"] == "installed"
        assert projects_by_name["without-hooks"]["hooks_installed"] == "not_installed"
        assert projects_by_name["no-path"]["hooks_installed"] == "no_path"

        # Test table output shows hooks column
        result = runner.invoke(main, ["project", "list"])
        assert result.exit_code == 0
        assert "Hooks" in result.output


def test_check_hooks_installed_function():
    """Test check_hooks_installed helper function directly."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Test no_path case
        assert check_hooks_installed(None) == "no_path"
        assert check_hooks_installed("") == "no_path"

        # Test not_installed case - directory doesn't exist
        nonexistent = Path(tmpdir) / "nonexistent"
        assert check_hooks_installed(str(nonexistent)) == "not_installed"

        # Test not_installed case - .claude/hooks exists but empty
        project_empty = Path(tmpdir) / "empty-hooks"
        project_empty.mkdir()
        empty_hooks_dir = project_empty / ".claude" / "hooks"
        empty_hooks_dir.mkdir(parents=True)
        assert check_hooks_installed(str(project_empty)) == "not_installed"

        # Test not_installed case - .claude exists but no hooks dir
        project_no_hooks = Path(tmpdir) / "no-hooks-dir"
        project_no_hooks.mkdir()
        (project_no_hooks / ".claude").mkdir()
        assert check_hooks_installed(str(project_no_hooks)) == "not_installed"

        # A copied script without a settings handler is inactive.
        project_with_hooks = Path(tmpdir) / "with-hooks"
        project_with_hooks.mkdir()
        hooks_dir = project_with_hooks / ".claude" / "hooks"
        hooks_dir.mkdir(parents=True)
        (hooks_dir / "bloon-session-start.sh").write_text("#!/bin/bash\n")
        assert check_hooks_installed(str(project_with_hooks)) == "not_installed"

        settings = generate_settings_for_source_hooks(get_hooks_source_dir())
        settings_file = project_with_hooks / ".claude/settings.json"
        settings_file.write_text(json.dumps(settings))
        assert check_hooks_installed(str(project_with_hooks)) == "installed"

        settings = generate_settings_for_source_hooks(hooks_dir)
        settings_file.write_text(json.dumps(settings))
        assert check_hooks_installed(str(project_with_hooks)) == "not_installed"


def test_get_project_for_linear_team():
    """Test get_project_for_linear_team function directly."""
    import os

    import yaml

    with tempfile.TemporaryDirectory() as tmpdir:
        # Create project directories with project-config.yaml
        proj_a_dir = Path(tmpdir) / "project-a"
        proj_a_dir.mkdir()
        (proj_a_dir / "project-config.yaml").write_text(
            yaml.dump({"repo": "project-a", "task": {"external": {"linear": {"team": "ALPHA"}}}})
        )

        proj_b_dir = Path(tmpdir) / "project-b"
        proj_b_dir.mkdir()
        (proj_b_dir / "project-config.yaml").write_text(
            yaml.dump({"repo": "project-b", "task": {"external": {"linear": {"team": "BETA"}}}})
        )

        # Project without linear config
        proj_c_dir = Path(tmpdir) / "project-c"
        proj_c_dir.mkdir()
        (proj_c_dir / "project-config.yaml").write_text(
            yaml.dump({"repo": "project-c", "task": {"type": "bloon"}})
        )

        # Create bloon config
        config_dir = Path(tmpdir) / ".config" / "bloon"
        config_dir.mkdir(parents=True)
        (config_dir / "config.yaml").write_text(
            yaml.dump(
                {
                    "projects": {
                        "project-a": {"path": str(proj_a_dir)},
                        "project-b": {"path": str(proj_b_dir)},
                        "project-c": {"path": str(proj_c_dir)},
                    }
                }
            )
        )

        # Select the temporary config explicitly.
        old_config = os.environ.get("BLOON_CONFIG_PATH")
        os.environ["BLOON_CONFIG_PATH"] = str(config_dir / "config.yaml")

        try:
            # Test finding project by team
            result = get_project_for_linear_team("ALPHA")
            assert result == "project-a"

            result = get_project_for_linear_team("BETA")
            assert result == "project-b"

            # Test case-insensitive
            result = get_project_for_linear_team("alpha")
            assert result == "project-a"

            # Test non-existent team
            result = get_project_for_linear_team("GAMMA")
            assert result is None

            # Project without linear config shouldn't match
            result = get_project_for_linear_team("project-c")
            assert result is None
        finally:
            if old_config:
                os.environ["BLOON_CONFIG_PATH"] = old_config
            else:
                del os.environ["BLOON_CONFIG_PATH"]


# =============================================================================
# Reference Description Tests
# =============================================================================


def test_add_ref_with_description():
    """Can add ref with description using pipe separator."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Ref desc test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Add ref with description
        result = runner.invoke(
            main, ["ref", task_id, "--add", "url:https://docs.example.com|API design document"]
        )
        assert result.exit_code == 0
        assert "https://docs.example.com" in result.output
        assert "API design document" in result.output

        # Verify description is stored
        result = runner.invoke(main, ["ref", task_id])
        assert "API design document" in result.output


def test_add_ref_without_description():
    """Adding ref without description still works."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Ref no desc test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Add ref without description
        result = runner.invoke(main, ["ref", task_id, "--add", "linear:PROJ-123"])
        assert result.exit_code == 0
        assert "PROJ-123" in result.output
        assert task_id in result.output

        # Verify ref is stored
        result = runner.invoke(main, ["ref", task_id])
        assert "PROJ-123" in result.output


def test_update_ref_description():
    """Re-adding same ref updates description."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(
            main, ["add", "Update ref desc test", "-p", "test", "--prefix", "te"]
        )
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Add ref with initial description
        result = runner.invoke(
            main, ["ref", task_id, "--add", "url:https://example.com|Original description"]
        )
        assert result.exit_code == 0

        # Update with new description
        result = runner.invoke(
            main, ["ref", task_id, "--add", "url:https://example.com|Updated description"]
        )
        assert result.exit_code == 0
        assert "Updated description" in result.output

        # Verify new description is stored
        result = runner.invoke(main, ["ref", task_id])
        assert "Updated description" in result.output


def test_show_displays_description():
    """bloon show displays ref descriptions."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Show desc test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Add ref with description
        runner.invoke(
            main, ["ref", task_id, "--add", "markdown:docs/spec.md|Original specification"]
        )

        # Show should include description
        result = runner.invoke(main, ["show", task_id])
        assert result.exit_code == 0
        assert "Original specification" in result.output


def test_refs_json_includes_description():
    """JSON output includes description field."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task with ref
        result = runner.invoke(main, ["add", "JSON desc test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Add ref with description
        runner.invoke(
            main, ["ref", task_id, "--add", "url:https://docs.example.com|API design document"]
        )

        # Get JSON output
        result = runner.invoke(main, ["show", task_id, "--json"])
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert "refs" in data
        assert len(data["refs"]) == 1
        assert data["refs"][0]["type"] == "url"
        assert data["refs"][0]["value"] == "https://docs.example.com"
        assert data["refs"][0]["description"] == "API design document"


def test_description_with_special_chars():
    """Description can contain special characters."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Special chars test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Add ref with special characters in description
        desc = "Design doc with special chars: @#$%^&*()[]{}!?"
        result = runner.invoke(main, ["ref", task_id, "--add", f"url:https://example.com|{desc}"])
        assert result.exit_code == 0

        # Verify description is preserved
        result = runner.invoke(main, ["show", task_id, "--json"])
        data = json.loads(result.output)
        assert data["refs"][0]["description"] == desc


def test_description_with_pipe_character():
    """Description containing pipe character is preserved (split on first pipe only)."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Pipe char test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Add ref with pipe character in description
        result = runner.invoke(
            main,
            ["ref", task_id, "--add", "url:https://example.com|Description with | pipe | chars"],
        )
        assert result.exit_code == 0

        # Verify description with pipes is preserved
        result = runner.invoke(main, ["show", task_id, "--json"])
        data = json.loads(result.output)
        assert data["refs"][0]["description"] == "Description with | pipe | chars"


def test_empty_description_after_pipe():
    """Empty string after pipe results in empty description, not null."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Empty desc test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Add ref with empty description (pipe but nothing after)
        result = runner.invoke(main, ["ref", task_id, "--add", "url:https://example.com|"])
        assert result.exit_code == 0

        # Verify empty description is stored
        result = runner.invoke(main, ["show", task_id, "--json"])
        data = json.loads(result.output)
        assert data["refs"][0]["description"] == ""


# =============================================================================
# Ref auto-detection and --link alias tests
# =============================================================================


def test_parse_ref_auto_detect_linear():
    """PROJ-123 auto-detects as linear ref type."""
    from bloon.cli.common import parse_ref

    ref_type, ref_value = parse_ref("PROJ-123")
    assert ref_type == "linear"
    assert ref_value == "PROJ-123"


def test_parse_ref_auto_detect_linear_lowercase():
    """proj-456 auto-detects as linear ref type (preserves case)."""
    from bloon.cli.common import parse_ref

    ref_type, ref_value = parse_ref("proj-456")
    assert ref_type == "linear"
    assert ref_value == "proj-456"


def test_parse_ref_auto_detect_gh_hash():
    """#456 auto-detects as gh ref type, stripping the hash."""
    from bloon.cli.common import parse_ref

    ref_type, ref_value = parse_ref("#456")
    assert ref_type == "gh"
    assert ref_value == "456"


def test_parse_ref_auto_detect_gh_number():
    """Plain number 123 auto-detects as gh ref type."""
    from bloon.cli.common import parse_ref

    ref_type, ref_value = parse_ref("123")
    assert ref_type == "gh"
    assert ref_value == "123"


def test_parse_ref_auto_detect_url_https():
    """https://example.com auto-detects as url ref type."""
    from bloon.cli.common import parse_ref

    ref_type, ref_value = parse_ref("https://example.com/path?q=1")
    assert ref_type == "url"
    assert ref_value == "https://example.com/path?q=1"


def test_parse_ref_auto_detect_url_http():
    """http://example.com auto-detects as url ref type."""
    from bloon.cli.common import parse_ref

    ref_type, ref_value = parse_ref("http://example.com")
    assert ref_type == "url"
    assert ref_value == "http://example.com"


def test_parse_ref_explicit_prefix_still_works():
    """linear:PROJ-123 still works with explicit prefix."""
    from bloon.cli.common import parse_ref

    ref_type, ref_value = parse_ref("linear:PROJ-123")
    assert ref_type == "linear"
    assert ref_value == "PROJ-123"


def test_parse_ref_explicit_url_prefix():
    """url:https://example.com works with explicit prefix."""
    from bloon.cli.common import parse_ref

    ref_type, ref_value = parse_ref("url:https://example.com")
    assert ref_type == "url"
    assert ref_value == "https://example.com"


def test_parse_ref_unknown_format_raises():
    """Unknown format raises BadParameter with helpful message."""
    import click
    import pytest

    from bloon.cli.common import parse_ref

    with pytest.raises(click.BadParameter) as exc_info:
        parse_ref("some-random-string")
    assert "Cannot auto-detect ref type" in str(exc_info.value)
    assert "linear:PROJ-123" in str(exc_info.value)


def test_ref_positional_auto_detect():
    """bloon ref bl-1 PROJ-123 works with positional arg and auto-detection."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Positional ref test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Add ref via positional arg (auto-detect linear)
        result = runner.invoke(main, ["ref", task_id, "PROJ-123"])
        assert result.exit_code == 0
        assert "PROJ-123" in result.output

        # Verify it was stored with correct type
        result = runner.invoke(main, ["show", task_id, "--json"])
        data = json.loads(result.output)
        assert data["refs"][0]["type"] == "linear"
        assert data["refs"][0]["value"] == "PROJ-123"


def test_ref_positional_with_description():
    """bloon ref bl-1 PROJ-123 'Description' works with positional description."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(
            main, ["add", "Positional desc test", "-p", "test", "--prefix", "te"]
        )
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Add ref via positional args with description
        result = runner.invoke(main, ["ref", task_id, "PROJ-123", "Design document"])
        assert result.exit_code == 0
        assert "PROJ-123" in result.output
        assert "Design document" in result.output

        # Verify description is stored
        result = runner.invoke(main, ["show", task_id, "--json"])
        data = json.loads(result.output)
        assert data["refs"][0]["type"] == "linear"
        assert data["refs"][0]["value"] == "PROJ-123"
        assert data["refs"][0]["description"] == "Design document"


def test_ref_positional_url_auto_detect():
    """bloon ref bl-1 https://example.com works with URL auto-detection."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "URL ref test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Add ref via positional arg (auto-detect url)
        result = runner.invoke(main, ["ref", task_id, "https://example.com/doc"])
        assert result.exit_code == 0
        assert "https://example.com/doc" in result.output

        # Verify it was stored with correct type
        result = runner.invoke(main, ["show", task_id, "--json"])
        data = json.loads(result.output)
        assert data["refs"][0]["type"] == "url"
        assert data["refs"][0]["value"] == "https://example.com/doc"


def test_ref_positional_gh_number():
    """bloon ref bl-1 #456 works with GitHub issue auto-detection."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "GH ref test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Add ref via positional arg (auto-detect gh from #)
        result = runner.invoke(main, ["ref", task_id, "#456"])
        assert result.exit_code == 0
        assert "456" in result.output

        # Verify it was stored with correct type
        result = runner.invoke(main, ["show", task_id, "--json"])
        data = json.loads(result.output)
        assert data["refs"][0]["type"] == "gh"
        assert data["refs"][0]["value"] == "456"


def test_add_with_link_alias():
    """--link works as alias for --ref in add command."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task with --link
        result = runner.invoke(
            main,
            ["add", "Link alias test", "-p", "test", "--prefix", "te", "--link", "linear:PROJ-789"],
        )
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Verify ref was stored
        result = runner.invoke(main, ["ref", task_id])
        assert "PROJ-789" in result.output


def test_add_with_ref_auto_detect():
    """--ref with auto-detection works in add command."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task with auto-detected ref
        result = runner.invoke(
            main,
            ["add", "Auto-detect ref test", "-p", "test", "--prefix", "te", "--ref", "PROJ-456"],
        )
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Verify ref was stored with correct type
        result = runner.invoke(main, ["show", task_id, "--json"])
        data = json.loads(result.output)
        assert len(data["refs"]) == 1
        assert data["refs"][0]["type"] == "linear"
        assert data["refs"][0]["value"] == "PROJ-456"


def test_ref_option_add_still_works():
    """--add option on ref command still works as before."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Old style ref test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Add ref via --add (old style)
        result = runner.invoke(main, ["ref", task_id, "--add", "linear:PROJ-999"])
        assert result.exit_code == 0
        assert "PROJ-999" in result.output


def test_ref_add_flag_takes_precedence_over_positional():
    """When both positional reference and --add are provided, --add takes precedence."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create a task
        result = runner.invoke(main, ["add", "Test task", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Provide both positional and --add; --add should win
        result = runner.invoke(main, ["ref", task_id, "PROJ-999", "--add", "linear:PROJ-888"])
        assert result.exit_code == 0
        assert "PROJ-888" in result.output

        # Verify the --add ref was added, not the positional one
        result = runner.invoke(main, ["ref", task_id])
        assert "PROJ-888" in result.output


# =============================================================================
# Move Command Tests
# =============================================================================


def test_move_task_basic():
    """Moving a task changes its project and ID prefix."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create source task
        result = runner.invoke(main, ["add", "Moveable task", "-p", "source", "--prefix", "sr"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)
        assert task_id == "sr-1"

        # Create target project
        result = runner.invoke(main, ["project", "add", "target", "--prefix", "tg"])
        assert result.exit_code == 0

        # Move the task
        result = runner.invoke(main, ["move", "sr-1", "target"])
        assert result.exit_code == 0
        assert "Moved sr-1 to tg-1" in result.output

        # Verify old ID now redirects to new ID
        result = runner.invoke(main, ["show", "sr-1"])
        assert result.exit_code == 0
        assert "redirected to tg-1" in result.output

        # Verify new task exists with correct project
        result = runner.invoke(main, ["show", "tg-1", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["project"] == "target"
        assert data["title"] == "Moveable task"


def test_move_task_with_subtasks():
    """Moving a parent task moves all subtasks."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create parent and subtasks
        result = runner.invoke(main, ["add", "Parent task", "-p", "source", "--prefix", "sr"])
        parent_id = _extract_task_id(result.output)

        result = runner.invoke(main, ["add", "Subtask 1", "-p", "source", "--parent", parent_id])
        subtask1_id = _extract_task_id(result.output)

        result = runner.invoke(main, ["add", "Subtask 2", "-p", "source", "--parent", parent_id])
        subtask2_id = _extract_task_id(result.output)

        # Create target project
        runner.invoke(main, ["project", "add", "target", "--prefix", "tg"])

        # Move parent (should move subtasks too)
        result = runner.invoke(main, ["move", parent_id, "target", "--yes"])
        assert result.exit_code == 0
        assert "Moved subtasks:" in result.output

        # Verify all old IDs now redirect
        for old_id in [parent_id, subtask1_id, subtask2_id]:
            result = runner.invoke(main, ["show", old_id])
            assert result.exit_code == 0
            assert "redirected to" in result.output

        # Verify new parent has subtasks
        result = runner.invoke(main, ["show", "tg-1", "--json"])
        data = json.loads(result.output)
        assert len(data["subtasks"]) == 2


def test_move_task_preserves_refs():
    """References are preserved after move."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task with ref
        result = runner.invoke(
            main,
            ["add", "Task with ref", "-p", "source", "--prefix", "sr", "--ref", "linear:PROJ-123"],
        )
        task_id = _extract_task_id(result.output)

        # Create target and move
        runner.invoke(main, ["project", "add", "target", "--prefix", "tg"])
        result = runner.invoke(main, ["move", task_id, "target"])
        assert result.exit_code == 0

        # Verify ref is preserved
        result = runner.invoke(main, ["show", "tg-1", "--json"])
        data = json.loads(result.output)
        assert len(data["refs"]) == 1
        assert data["refs"][0]["type"] == "linear"
        assert data["refs"][0]["value"] == "PROJ-123"


def test_move_task_preserves_comments():
    """Comments are preserved after move."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Task with comment", "-p", "source", "--prefix", "sr"])
        task_id = _extract_task_id(result.output)

        # Add comment
        runner.invoke(main, ["comment", task_id, "Important note"])

        # Create target and move
        runner.invoke(main, ["project", "add", "target", "--prefix", "tg"])
        result = runner.invoke(main, ["move", task_id, "target"])
        assert result.exit_code == 0

        # Verify comment is preserved
        result = runner.invoke(main, ["show", "tg-1", "--json"])
        data = json.loads(result.output)
        assert len(data["comments"]) == 1
        assert data["comments"][0]["body"] == "Important note"


def test_move_task_preserves_attachments():
    """Attachments are preserved after move."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create projects
        create_project(conn, "source", "sr")
        create_project(conn, "target", "tg")

        # Create task with attachment
        create_task(conn, "sr-1", "Task with attachment", "source")

        # Add attachment
        file_hash, _, _ = add_attachment_from_bytes(conn, b"test content", db_path)
        link_attachment(conn, "sr-1", file_hash, label="test file", filename="test.txt")

        # Verify attachment before move
        attachments_before = get_task_attachments(conn, "sr-1", db_path)
        assert len(attachments_before) == 1

        # Move task
        moved = move_task(conn, "sr-1", "target", "tg")
        assert moved == [("sr-1", "tg-1")]

        # Verify attachment is preserved on new task
        attachments_after = get_task_attachments(conn, "tg-1", db_path)
        assert len(attachments_after) == 1
        assert attachments_after[0]["label"] == "test file"


def test_move_task_preserves_links():
    """Task links (blocks, relates-to) are preserved after move."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create projects
        create_project(conn, "source", "sr")
        create_project(conn, "target", "tg")
        create_project(conn, "other", "ot")

        # Create tasks
        create_task(conn, "sr-1", "Blocker task", "source")
        create_task(conn, "ot-1", "Other project task", "other")

        # Create link: sr-1 blocks ot-1
        add_link(conn, "sr-1", "blocks", "ot-1")

        # Move sr-1 to target
        moved = move_task(conn, "sr-1", "target", "tg")
        assert moved == [("sr-1", "tg-1")]

        # Verify link is preserved (now tg-1 blocks ot-1)
        links = get_links(conn, "tg-1")
        assert len(links) == 1
        assert links[0]["source_task_id"] == "tg-1"
        assert links[0]["target_task_id"] == "ot-1"
        assert links[0]["link_type"] == "blocks"


def test_move_task_updates_blocked_by():
    """blocked_by references are updated when moving."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create projects
        create_project(conn, "source", "sr")
        create_project(conn, "target", "tg")

        # Create tasks with blocked_by relationship
        create_task(conn, "sr-1", "Blocker", "source")
        create_task(conn, "sr-2", "Blocked task", "source", blocked_by="sr-1")

        # Move the blocker task
        moved = move_task(conn, "sr-1", "target", "tg")
        assert moved == [("sr-1", "tg-1")]

        # Verify blocked_by is updated
        blocked_task = get_task(conn, "sr-2")
        assert blocked_task["blocked_by"] == "tg-1"


def test_move_to_nonexistent_project():
    """Moving to unknown project fails clearly."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Test task", "-p", "source", "--prefix", "sr"])
        task_id = _extract_task_id(result.output)

        # Try to move to non-existent project
        result = runner.invoke(main, ["move", task_id, "nonexistent"])
        assert result.exit_code == 1
        assert "not found" in result.output


def test_move_deeply_nested_subtasks():
    """Moving task with 5+ levels of subtasks works (iterative, not recursive)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create projects
        create_project(conn, "source", "sr")
        create_project(conn, "target", "tg")

        # Create deeply nested task hierarchy: sr-1 -> sr-2 -> sr-3 -> sr-4 -> sr-5 -> sr-6
        create_task(conn, "sr-1", "Level 0", "source")
        create_task(conn, "sr-2", "Level 1", "source", parent_id="sr-1")
        create_task(conn, "sr-3", "Level 2", "source", parent_id="sr-2")
        create_task(conn, "sr-4", "Level 3", "source", parent_id="sr-3")
        create_task(conn, "sr-5", "Level 4", "source", parent_id="sr-4")
        create_task(conn, "sr-6", "Level 5", "source", parent_id="sr-5")

        # Move the root task
        moved = move_task(conn, "sr-1", "target", "tg")

        # All 6 tasks should be moved
        assert len(moved) == 6

        # Verify hierarchy is preserved
        tg1 = get_task(conn, "tg-1")
        assert tg1["parent_id"] is None

        tg2 = get_task(conn, "tg-2")
        assert tg2["parent_id"] == "tg-1"

        tg6 = get_task(conn, "tg-6")
        assert tg6["parent_id"] == "tg-5"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_move_json_output():
    """Move command with --json outputs correct format."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task with subtask
        result = runner.invoke(main, ["add", "Parent", "-p", "source", "--prefix", "sr"])
        parent_id = _extract_task_id(result.output)
        result = runner.invoke(main, ["add", "Child", "-p", "source", "--parent", parent_id])

        # Create target and move with JSON output
        runner.invoke(main, ["project", "add", "target", "--prefix", "tg"])
        result = runner.invoke(main, ["move", parent_id, "target", "--json"])
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert data["project"] == "target"
        assert len(data["moved"]) == 2
        assert data["moved"][0]["old_id"] == "sr-1"
        assert data["moved"][0]["new_id"] == "tg-1"


def test_move_child_warns_about_parent():
    """Moving a child task without --force warns and suggests moving parent."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create parent and child
        result = runner.invoke(main, ["add", "Parent task", "-p", "source", "--prefix", "sr"])
        parent_id = _extract_task_id(result.output)

        result = runner.invoke(main, ["add", "Child task", "-p", "source", "--parent", parent_id])
        child_id = _extract_task_id(result.output)

        # Create target project
        runner.invoke(main, ["project", "add", "target", "--prefix", "tg"])

        # Try to move child without --force
        result = runner.invoke(main, ["move", child_id, "target"])
        assert result.exit_code == 1
        assert "is a child of" in result.output
        assert "Move the parent tree instead" in result.output
        assert "--force" in result.output

        # Verify child was NOT moved
        result = runner.invoke(main, ["show", child_id, "--json"])
        data = json.loads(result.output)
        assert data["project"] == "source"


def test_move_child_force_proceeds():
    """Moving a child task with --force skips the parent warning."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create parent and child
        result = runner.invoke(main, ["add", "Parent task", "-p", "source", "--prefix", "sr"])
        parent_id = _extract_task_id(result.output)

        result = runner.invoke(main, ["add", "Child task", "-p", "source", "--parent", parent_id])
        child_id = _extract_task_id(result.output)

        # Create target project
        runner.invoke(main, ["project", "add", "target", "--prefix", "tg"])

        # Move child with --force
        result = runner.invoke(main, ["move", child_id, "target", "--force"])
        assert result.exit_code == 0
        assert "Moved" in result.output


def test_move_parent_confirms_cascade(monkeypatch):
    """Moving a parent with subtasks requires confirmation."""
    monkeypatch.setattr("bloon.cli.common.stdin_is_interactive", lambda: True)
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create parent and subtasks
        result = runner.invoke(main, ["add", "Parent task", "-p", "source", "--prefix", "sr"])
        parent_id = _extract_task_id(result.output)
        runner.invoke(main, ["add", "Subtask 1", "-p", "source", "--parent", parent_id])
        runner.invoke(main, ["add", "Subtask 2", "-p", "source", "--parent", parent_id])

        # Create target project
        runner.invoke(main, ["project", "add", "target", "--prefix", "tg"])

        # Move parent - confirm with 'y'
        result = runner.invoke(main, ["move", parent_id, "target"], input="y\n")
        assert result.exit_code == 0
        assert "subtask(s) that will also move" in result.output
        assert "Moved" in result.output

        # Move parent - decline with 'n'
        # (need new tasks since previous ones moved)
        result = runner.invoke(main, ["add", "Parent 2", "-p", "source"])
        parent2_id = _extract_task_id(result.output)
        runner.invoke(main, ["add", "Sub A", "-p", "source", "--parent", parent2_id])

        result = runner.invoke(main, ["move", parent2_id, "target"], input="n\n")
        assert result.exit_code == 0
        # Should not have moved
        result = runner.invoke(main, ["show", parent2_id, "--json"])
        data = json.loads(result.output)
        assert data["project"] == "source"


def test_move_parent_yes_skips_confirm():
    """--yes flag skips cascade confirmation."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create parent and subtask
        result = runner.invoke(main, ["add", "Parent task", "-p", "source", "--prefix", "sr"])
        parent_id = _extract_task_id(result.output)
        runner.invoke(main, ["add", "Subtask 1", "-p", "source", "--parent", parent_id])

        # Create target project
        runner.invoke(main, ["project", "add", "target", "--prefix", "tg"])

        # Move with --yes (no prompt)
        result = runner.invoke(main, ["move", parent_id, "target", "--yes"])
        assert result.exit_code == 0
        assert "Moved" in result.output
        # Should NOT contain confirmation prompt text
        assert "Move all" not in result.output


def test_move_parent_json_skips_confirm():
    """--json flag implies --yes (no interactive prompts)."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create parent and subtask
        result = runner.invoke(main, ["add", "Parent task", "-p", "source", "--prefix", "sr"])
        parent_id = _extract_task_id(result.output)
        runner.invoke(main, ["add", "Subtask 1", "-p", "source", "--parent", parent_id])

        # Create target project
        runner.invoke(main, ["project", "add", "target", "--prefix", "tg"])

        # Move with --json (should not prompt)
        result = runner.invoke(main, ["move", parent_id, "target", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert len(data["moved"]) == 2


def test_move_leaf_no_prompt():
    """Moving a leaf task (no parent, no children) requires no prompts."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create a standalone task
        result = runner.invoke(main, ["add", "Leaf task", "-p", "source", "--prefix", "sr"])
        task_id = _extract_task_id(result.output)

        # Create target project
        runner.invoke(main, ["project", "add", "target", "--prefix", "tg"])

        # Move without any flags - should just work
        result = runner.invoke(main, ["move", task_id, "target"])
        assert result.exit_code == 0
        assert "Moved" in result.output


def test_add_with_moved_parent_alias():
    """Adding a task with --parent pointing to a moved (aliased) task ID resolves correctly."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create source and target projects
        runner.invoke(main, ["add", "Parent task", "-p", "source", "--prefix", "sr"])
        result = runner.invoke(main, ["add", "Parent task", "-p", "source", "--prefix", "sr"])
        parent_id = _extract_task_id(result.output)
        runner.invoke(main, ["project", "add", "target", "--prefix", "tg"])

        # Move the parent to target project (it gets a new ID)
        result = runner.invoke(main, ["move", parent_id, "target", "--yes"])
        assert result.exit_code == 0
        # Parse new ID from move output ("Moved sr-2 to tg-1")
        import re

        match = re.search(r"Moved \S+ to (\S+)", result.output)
        new_parent_id = match.group(1) if match else None
        assert new_parent_id is not None
        assert new_parent_id != parent_id

        # Now add a child using the OLD (aliased) parent ID
        result = runner.invoke(main, ["add", "Child task", "-p", "target", "--parent", parent_id])
        assert result.exit_code == 0
        child_id = _extract_task_id(result.output)

        # Verify the child's parent_id is the NEW ID, not the alias
        result = runner.invoke(main, ["show", child_id, "--json"])
        assert result.exit_code == 0
        import json

        task = json.loads(result.output)
        assert task["parent_id"] == new_parent_id


def test_add_inherits_project_from_parent():
    """Adding a task with --parent in a different project auto-corrects to parent's project."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create two projects
        runner.invoke(main, ["add", "Parent task", "-p", "alpha", "--prefix", "al"])
        result = runner.invoke(main, ["add", "Parent task", "-p", "alpha", "--prefix", "al"])
        parent_id = _extract_task_id(result.output)
        runner.invoke(main, ["project", "add", "beta", "--prefix", "bt"])

        # Add child specifying wrong project - should auto-correct to alpha
        result = runner.invoke(main, ["add", "Child task", "-p", "beta", "--parent", parent_id])
        assert result.exit_code == 0
        assert "creating task there instead of beta" in result.output
        child_id = _extract_task_id(result.output)

        # Verify child is in parent's project, not the one specified
        result = runner.invoke(main, ["show", child_id, "--json"])
        assert result.exit_code == 0
        import json

        task = json.loads(result.output)
        assert task["project"] == "alpha"
        assert task["parent_id"] == parent_id


# =============================================================================
# Export Formats Tests
# =============================================================================


def test_list_format_markdown():
    """--format markdown produces valid markdown with checkboxes."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create tasks
        result = runner.invoke(
            main, ["add", "Task one", "-p", "test", "--prefix", "te", "--priority", "1"]
        )
        assert result.exit_code == 0

        result = runner.invoke(
            main, ["add", "Task two", "-p", "test", "--priority", "2", "--tags", "feature,urgent"]
        )
        assert result.exit_code == 0

        # Export as markdown
        result = runner.invoke(main, ["list", "-p", "test", "--format", "markdown"])
        assert result.exit_code == 0

        # Verify markdown structure
        assert "# Tasks: test" in result.output
        assert "## Open" in result.output
        assert "- [ ] **te-1**" in result.output
        assert "- [ ] **te-2**" in result.output
        assert "P1" in result.output
        assert "P2" in result.output
        assert "Tags: feature, urgent" in result.output


def test_list_format_csv():
    """--format csv produces valid CSV with headers."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(
            main, ["add", "CSV task", "-p", "test", "--prefix", "te", "--priority", "1"]
        )
        assert result.exit_code == 0

        # Export as CSV
        result = runner.invoke(main, ["list", "-p", "test", "--format", "csv"])
        assert result.exit_code == 0

        # Verify CSV structure
        lines = result.output.strip().split("\n")
        assert len(lines) >= 2  # Header + at least 1 data row
        header = lines[0]
        assert "id" in header
        assert "title" in header
        assert "project" in header
        assert "status" in header
        assert "priority" in header

        # Check data row
        assert "te-1" in lines[1]
        assert "CSV task" in lines[1]
        assert "test" in lines[1]


def test_list_format_csv_escapes_commas():
    """CSV properly escapes fields containing commas."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task with comma in title
        result = runner.invoke(
            main, ["add", "Task with, comma, in title", "-p", "test", "--prefix", "te"]
        )
        assert result.exit_code == 0

        # Export as CSV
        result = runner.invoke(main, ["list", "-p", "test", "--format", "csv"])
        assert result.exit_code == 0

        # The title should be quoted due to commas
        assert '"Task with, comma, in title"' in result.output


def test_list_format_csv_multiline_description():
    """CSV handles multi-line description correctly."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task with multi-line description
        result = runner.invoke(
            main,
            [
                "add",
                "Multi-line desc task",
                "-p",
                "test",
                "--prefix",
                "te",
                "--description",
                "Line one\nLine two\nLine three",
            ],
        )
        assert result.exit_code == 0

        # Export as CSV
        result = runner.invoke(main, ["list", "-p", "test", "--format", "csv"])
        assert result.exit_code == 0

        # Multi-line content should be properly quoted
        # CSV module handles this by quoting fields with newlines
        assert "Line one" in result.output


def test_list_format_json_alias():
    """--format json works same as --json."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "JSON test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0

        # Export with --format json
        result1 = runner.invoke(main, ["list", "-p", "test", "--format", "json"])
        assert result1.exit_code == 0

        # Export with --json
        result2 = runner.invoke(main, ["list", "-p", "test", "--json"])
        assert result2.exit_code == 0

        # Both should produce valid JSON with same structure
        data1 = json.loads(result1.output)
        data2 = json.loads(result2.output)
        assert len(data1) == len(data2)
        assert data1[0]["id"] == data2[0]["id"]


def test_list_format_md_alias():
    """--format md is alias for markdown."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Markdown test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0

        # Export with --format md
        result = runner.invoke(main, ["list", "-p", "test", "--format", "md"])
        assert result.exit_code == 0

        # Should produce markdown output
        assert "# Tasks: test" in result.output
        assert "- [ ]" in result.output


def test_format_and_json_mutex():
    """--format and --json are mutually exclusive."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Try to use both flags
        result = runner.invoke(main, ["list", "--format", "csv", "--json"])
        assert result.exit_code == 1
        assert "mutually exclusive" in result.output


def test_markdown_groups_by_status():
    """Markdown output groups tasks by status."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create tasks with different statuses
        result = runner.invoke(main, ["add", "Open task", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0

        result = runner.invoke(main, ["add", "Done task", "-p", "test"])
        assert result.exit_code == 0
        done_task_id = _extract_task_id(result.output)

        # Mark one as done
        result = runner.invoke(main, ["done", done_task_id, "--no-git"])
        assert result.exit_code == 0

        # Export with --all to include done tasks
        result = runner.invoke(main, ["list", "-p", "test", "--all", "--format", "markdown"])
        assert result.exit_code == 0

        # Verify status sections
        assert "## Open" in result.output
        assert "## Done" in result.output
        # Checkboxes should differ by status
        assert "- [ ]" in result.output  # Open
        assert "- [x]" in result.output  # Done


def test_markdown_special_chars_in_title():
    """Markdown handles special characters in title."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task with special characters
        result = runner.invoke(
            main,
            [
                "add",
                "Task with #hashtag and *asterisks* and [brackets]",
                "-p",
                "test",
                "--prefix",
                "te",
            ],
        )
        assert result.exit_code == 0

        # Export as markdown
        result = runner.invoke(main, ["list", "-p", "test", "--format", "markdown"])
        assert result.exit_code == 0

        # Title should be present (we don't escape, just include as-is)
        assert "#hashtag" in result.output
        assert "*asterisks*" in result.output
        assert "[brackets]" in result.output


def test_export_empty_result():
    """Export with no matching tasks produces valid empty output."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Export empty project as markdown
        result = runner.invoke(main, ["list", "-p", "nonexistent", "--format", "markdown"])
        assert result.exit_code == 0
        assert "No tasks found" in result.output

        # Export empty project as CSV (should have header only)
        result = runner.invoke(main, ["list", "-p", "nonexistent", "--format", "csv"])
        assert result.exit_code == 0
        lines = result.output.strip().split("\n")
        assert len(lines) == 1  # Header only
        assert "id" in lines[0]

        # Export empty project as JSON
        result = runner.invoke(main, ["list", "-p", "nonexistent", "--format", "json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data == []


def test_markdown_special_chars_in_title_with_ampersand():
    """Markdown handles # and & and other special chars in title."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task with special markdown characters in title
        result = runner.invoke(
            main, ["add", "Fix #123 bug & update *README*", "-p", "test", "--prefix", "te"]
        )
        assert result.exit_code == 0

        # Export as markdown
        result = runner.invoke(main, ["list", "-p", "test", "--format", "markdown"])
        assert result.exit_code == 0
        # Title should be preserved (bold formatting wraps it)
        assert "#123" in result.output
        assert "*README*" in result.output


def test_list_sort_newest():
    """--sort newest returns tasks in created desc order."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create tasks in order
        runner.invoke(main, ["add", "First task", "-p", "test", "--prefix", "te"])
        runner.invoke(main, ["add", "Second task", "-p", "test"])
        runner.invoke(main, ["add", "Third task", "-p", "test"])

        # Get with --sort newest
        result = runner.invoke(main, ["list", "-p", "test", "--sort", "newest", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)

        # Third should be first (newest)
        assert data[0]["title"] == "Third task"
        assert data[2]["title"] == "First task"


def test_list_sort_priority_desc():
    """--sort priority:desc returns low priority first."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create tasks with different priorities
        runner.invoke(main, ["add", "P0 task", "-p", "test", "--prefix", "te", "--priority", "0"])
        runner.invoke(main, ["add", "P2 task", "-p", "test", "--priority", "2"])
        runner.invoke(main, ["add", "P3 task", "-p", "test", "--priority", "3"])

        # Get with --sort priority:desc
        result = runner.invoke(main, ["list", "-p", "test", "--sort", "priority:desc", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)

        # P3 should be first
        assert data[0]["priority"] == 3
        assert data[2]["priority"] == 0


def test_list_sort_status():
    """--sort status groups by workflow state."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create tasks with different statuses
        runner.invoke(main, ["add", "Done task", "-p", "test", "--prefix", "te"])
        runner.invoke(main, ["done", "te-1"])
        runner.invoke(main, ["add", "Open task", "-p", "test"])
        runner.invoke(main, ["add", "In progress task", "-p", "test"])
        runner.invoke(main, ["edit", "te-3", "--status", "in_progress"])

        # Get with --sort status (include done tasks)
        result = runner.invoke(main, ["list", "-p", "test", "--sort", "status", "--all", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)

        # Order should be: open, in_progress, done
        assert data[0]["status"] == "open"
        assert data[1]["status"] == "in_progress"
        assert data[2]["status"] == "done"


def test_list_sort_invalid_field():
    """Invalid sort field shows error."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(main, ["list", "--sort", "invalid"])
        assert result.exit_code == 1
        assert "Invalid sort field" in result.output


def test_list_sort_invalid_direction():
    """Invalid sort direction shows error."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(main, ["list", "--sort", "created:backwards"])
        assert result.exit_code == 1
        assert "Invalid sort direction" in result.output


def test_list_sort_due():
    """--sort due puts tasks with due dates first, soonest first."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create tasks with and without due dates
        runner.invoke(main, ["add", "No due date", "-p", "test", "--prefix", "te"])
        runner.invoke(main, ["add", "Due later", "-p", "test", "--due", "2026-12-31"])
        runner.invoke(main, ["add", "Due soon", "-p", "test", "--due", "2026-01-15"])

        result = runner.invoke(main, ["list", "-p", "test", "--sort", "due", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)

        # Due soon should be first, no due date last
        assert data[0]["title"] == "Due soon"
        assert data[1]["title"] == "Due later"
        assert data[2]["title"] == "No due date"


# =============================================================================
# Attachment Command Group Tests
# =============================================================================


def test_attachment_add_basic():
    """Test adding an attachment via new command."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create a task first
        result = runner.invoke(main, ["add", "Test task", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Create a test file
        test_file = Path(tmpdir) / "test.txt"
        test_file.write_text("test content")

        # Attach using new command
        result = runner.invoke(main, ["attachment", "add", task_id, str(test_file)])
        assert result.exit_code == 0
        assert "Attached" in result.output
        assert task_id in result.output


def test_attachment_list_task():
    """Test listing attachments for a specific task."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and attach file
        result = runner.invoke(main, ["add", "Test task", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        test_file = Path(tmpdir) / "test.txt"
        test_file.write_text("test content")

        runner.invoke(main, ["attachment", "add", task_id, str(test_file)])

        # List attachments
        result = runner.invoke(main, ["attachment", "list", task_id])
        assert result.exit_code == 0
        assert "test.txt" in result.output


def test_attachment_list_all():
    """Test listing all attachments with --all flag."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and attach file
        result = runner.invoke(main, ["add", "Test task", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        test_file = Path(tmpdir) / "test.txt"
        test_file.write_text("test content")

        runner.invoke(main, ["attachment", "add", task_id, str(test_file)])

        # List all attachments
        result = runner.invoke(main, ["attachment", "list", "--all"])
        assert result.exit_code == 0
        assert "test.txt" in result.output


def test_attachment_remove():
    """Test removing an attachment."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and attach file
        result = runner.invoke(main, ["add", "Test task", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        test_file = Path(tmpdir) / "test.txt"
        test_file.write_text("test content")

        runner.invoke(main, ["attachment", "add", task_id, str(test_file)])

        # Get hash from list output (short format for easier parsing)
        result = runner.invoke(main, ["attachment", "list", task_id, "--short"])
        # Output format: "ab12cdef test.txt 12B"
        hash_prefix = result.output.split()[0][:4]

        # Remove attachment
        result = runner.invoke(main, ["attachment", "remove", task_id, hash_prefix])
        assert result.exit_code == 0
        assert "Detached" in result.output


def test_attachment_export():
    """Test exporting an attachment."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and attach file
        result = runner.invoke(main, ["add", "Test task", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        test_file = Path(tmpdir) / "test.txt"
        test_content = "test content for export"
        test_file.write_text(test_content)

        runner.invoke(main, ["attachment", "add", task_id, str(test_file)])

        # Get hash from list output
        result = runner.invoke(main, ["attachment", "list", task_id, "--short"])
        hash_prefix = result.output.split()[0][:4]

        # Export attachment
        export_path = Path(tmpdir) / "exported.txt"
        result = runner.invoke(main, ["attachment", "export", hash_prefix, str(export_path)])
        assert result.exit_code == 0
        assert "Exported" in result.output
        assert export_path.read_text() == test_content


def test_attachment_show():
    """Test showing attachment content to stdout."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and attach file
        result = runner.invoke(main, ["add", "Test task", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        test_file = Path(tmpdir) / "test.txt"
        test_content = "test content for show"
        test_file.write_text(test_content)

        runner.invoke(main, ["attachment", "add", task_id, str(test_file)])

        # Get hash from list output
        result = runner.invoke(main, ["attachment", "list", task_id, "--short"])
        hash_prefix = result.output.split()[0][:4]

        # Show attachment content
        result = runner.invoke(main, ["attachment", "show", hash_prefix])
        assert result.exit_code == 0
        assert test_content in result.output


def test_attachment_group_help():
    """Test that attachment group shows proper help with all subcommands."""
    runner = CliRunner()
    result = runner.invoke(main, ["attachment", "--help"])
    assert result.exit_code == 0
    assert "Manage task attachments" in result.output
    assert "add" in result.output
    assert "list" in result.output
    assert "remove" in result.output
    assert "export" in result.output
    assert "show" in result.output


# =============================================================================
# Status Command Tests
# =============================================================================


def test_status_basic():
    """Test status command shows dashboard."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create a task
        result = runner.invoke(main, ["add", "Test task", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0

        # Run status
        result = runner.invoke(main, ["status"])
        assert result.exit_code == 0
        # Should show no focus message since we haven't focused
        assert "No current focus" in result.output or "queue" in result.output.lower()


def test_status_json():
    """Test status command JSON output."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create a P0 task
        result = runner.invoke(
            main, ["add", "Critical task", "-p", "test", "--prefix", "te", "--priority", "0"]
        )
        assert result.exit_code == 0

        # Run status with JSON output (use --global since test runs in bloon dir,
        # and status now auto-detects project from cwd)
        result = runner.invoke(main, ["status", "--json", "--global"])
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert "current_focus" in data
        assert "priority_tasks" in data
        assert "queue" in data
        assert "recent_activity" in data
        assert "filtered_project" in data
        assert data["filtered_project"] is None  # --global means no filter

        # Should have P0 task
        assert len(data["priority_tasks"]["p0"]) == 1
        assert data["priority_tasks"]["p0"][0]["title"] == "Critical task"


def test_status_with_umbrella_task():
    """Test status command shows progress for umbrella tasks."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create parent task with subtasks
        result = runner.invoke(main, ["add", "Parent task", "-p", "test", "--prefix", "te"])
        parent_id = _extract_task_id(result.output)

        result = runner.invoke(main, ["add", "Subtask 1", "-p", "test", "--parent", parent_id])
        sub1_id = _extract_task_id(result.output)

        result = runner.invoke(main, ["add", "Subtask 2", "-p", "test", "--parent", parent_id])
        _extract_task_id(result.output)

        # Complete one subtask
        runner.invoke(main, ["done", sub1_id])

        # Run status with JSON - tests structure, not focus
        result = runner.invoke(main, ["status", "--json"])
        assert result.exit_code == 0

        data = json.loads(result.output)
        # Check structure is correct
        assert "current_focus" in data
        assert "priority_tasks" in data
        assert "queue" in data


def test_status_help():
    """Test status command help."""
    runner = CliRunner()
    result = runner.invoke(main, ["status", "--help"])
    assert result.exit_code == 0
    assert "bird's-eye view" in result.output
    assert "--json" in result.output
    assert "--hours" in result.output


# =============================================================================
# Project Delete Tests
# =============================================================================


def test_project_delete_empty():
    """Test deleting a project with no tasks."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create a project
        result = runner.invoke(main, ["project", "add", "testproj", "--prefix", "tp"])
        assert result.exit_code == 0
        assert "Created project" in result.output

        # Verify it exists
        result = runner.invoke(main, ["project", "list"])
        assert "testproj" in result.output

        # Delete with --yes to skip prompt
        result = runner.invoke(main, ["project", "delete", "testproj", "--yes"])
        assert result.exit_code == 0
        assert "Deleted project" in result.output

        # Verify it's gone
        result = runner.invoke(main, ["project", "list"])
        assert "testproj" not in result.output


def test_project_delete_not_found():
    """Test deleting a non-existent project."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(main, ["project", "delete", "nonexistent", "--yes"])
        assert result.exit_code == 1
        assert "not found" in result.output


def test_project_delete_with_tasks_blocked():
    """Test that deleting a project with tasks is blocked without --force."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create a project and add a task
        result = runner.invoke(main, ["add", "Test task", "-p", "testproj", "--prefix", "tp"])
        assert result.exit_code == 0

        # Try to delete without --force
        result = runner.invoke(main, ["project", "delete", "testproj", "--yes"])
        assert result.exit_code == 1
        assert "has 1 task(s)" in result.output
        assert "--force" in result.output

        # Verify project still exists
        result = runner.invoke(main, ["project", "list"])
        assert "testproj" in result.output


def test_project_delete_with_tasks_force():
    """Test that deleting a project with tasks works with --force."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create a project and add tasks
        result = runner.invoke(main, ["add", "Task 1", "-p", "testproj", "--prefix", "tp"])
        assert result.exit_code == 0
        result = runner.invoke(main, ["add", "Task 2", "-p", "testproj"])
        assert result.exit_code == 0

        # Delete with --force and --yes
        result = runner.invoke(main, ["project", "delete", "testproj", "--force", "--yes"])
        assert result.exit_code == 0
        assert "Deleted project" in result.output
        assert "2 task(s) are now orphaned" in result.output

        # Verify project is gone
        result = runner.invoke(main, ["project", "list"])
        assert "testproj" not in result.output

        # But tasks still exist (orphaned)
        result = runner.invoke(main, ["list", "-p", "testproj"])
        assert "Task 1" in result.output
        assert "Task 2" in result.output


def test_project_delete_interactive_confirm(monkeypatch):
    """Test interactive confirmation for project delete."""
    monkeypatch.setattr("bloon.cli.common.stdin_is_interactive", lambda: True)
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create a project
        result = runner.invoke(main, ["project", "add", "testproj", "--prefix", "tp"])
        assert result.exit_code == 0

        # Say no to confirmation
        result = runner.invoke(main, ["project", "delete", "testproj"], input="n\n")
        assert "Cancelled" in result.output

        # Project should still exist
        result = runner.invoke(main, ["project", "list"])
        assert "testproj" in result.output

        # Say yes to confirmation
        result = runner.invoke(main, ["project", "delete", "testproj"], input="y\n")
        assert result.exit_code == 0
        assert "Deleted project" in result.output


def test_project_rename_basic():
    """Test basic project rename."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create project and tasks
        result = runner.invoke(main, ["project", "add", "oldname", "--prefix", "ol"])
        assert result.exit_code == 0

        result = runner.invoke(main, ["add", "Task 1", "-p", "oldname"])
        assert result.exit_code == 0
        assert "ol-1" in result.output

        result = runner.invoke(main, ["add", "Task 2", "-p", "oldname"])
        assert result.exit_code == 0
        assert "ol-2" in result.output

        # Rename the project
        result = runner.invoke(
            main,
            [
                "project",
                "rename",
                "oldname",
                "newname",
                "--prefix",
                "pd",
                "--no-reserve-alias",
                "--force",
            ],
        )
        assert result.exit_code == 0
        assert "Renamed project" in result.output
        assert "oldname" in result.output
        assert "newname" in result.output
        assert "Migrated" in result.output

        # Verify tasks have new IDs
        result = runner.invoke(main, ["show", "pd-1", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["id"] == "pd-1"
        assert data["title"] == "Task 1"
        assert data["project"] == "newname"

        result = runner.invoke(main, ["show", "pd-2", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["id"] == "pd-2"
        assert data["title"] == "Task 2"

        # Old IDs should not exist
        result = runner.invoke(main, ["show", "ol-1"])
        assert result.exit_code != 0

        # Project list should show new name
        result = runner.invoke(main, ["project", "list", "--json"])
        assert result.exit_code == 0
        projects = json.loads(result.output)
        project_names = [p["name"] for p in projects]
        assert "newname" in project_names
        assert "oldname" not in project_names


def test_project_rename_with_subtasks():
    """Test that rename updates parent_id references."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create project with parent and child tasks
        result = runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"])
        assert result.exit_code == 0

        result = runner.invoke(main, ["add", "Parent task", "-p", "proj"])
        assert result.exit_code == 0
        assert "pr-1" in result.output

        result = runner.invoke(main, ["add", "Child task", "-p", "proj", "--parent", "pr-1"])
        assert result.exit_code == 0
        assert "pr-2" in result.output

        # Rename
        result = runner.invoke(
            main,
            [
                "project",
                "rename",
                "proj",
                "renamed",
                "--prefix",
                "rn",
                "--no-reserve-alias",
                "--force",
            ],
        )
        assert result.exit_code == 0

        # Verify parent_id was updated
        result = runner.invoke(main, ["show", "rn-2", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["parent_id"] == "rn-1"


def test_project_rename_with_links():
    """Test that rename updates task_links references."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create project and tasks
        create_project(conn, "proj", "pr")
        create_task(conn, "pr-1", "Task 1", "proj")
        create_task(conn, "pr-2", "Task 2", "proj")

        # Create link between tasks
        add_link(conn, "pr-1", "blocks", "pr-2")

        # Verify link exists
        links = get_links(conn, "pr-1")
        assert len(links) == 1
        assert links[0]["target_task_id"] == "pr-2"

        # Rename project
        from bloon.db import rename_project

        rename_project(conn, "proj", "newproj", "np")

        # Verify link was updated
        links = get_links(conn, "np-1")
        assert len(links) == 1
        assert links[0]["source_task_id"] == "np-1"
        assert links[0]["target_task_id"] == "np-2"


def test_project_rename_with_comments():
    """Test that rename updates task_comments references."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "proj", "pr")
        create_task(conn, "pr-1", "Task 1", "proj")
        add_comment(conn, "pr-1", "This is a comment")

        # Verify comment exists
        comments = get_comments(conn, "pr-1")
        assert len(comments) == 1
        assert comments[0]["body"] == "This is a comment"

        # Rename project
        from bloon.db import rename_project

        rename_project(conn, "proj", "newproj", "np")

        # Verify comment was updated
        comments = get_comments(conn, "np-1")
        assert len(comments) == 1
        assert comments[0]["body"] == "This is a comment"


def test_project_rename_conflict_name():
    """Test rename fails if new name already exists."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create two projects
        result = runner.invoke(main, ["project", "add", "proj1", "--prefix", "p1"])
        assert result.exit_code == 0
        result = runner.invoke(main, ["project", "add", "proj2", "--prefix", "p2"])
        assert result.exit_code == 0

        # Try to rename proj1 to proj2
        result = runner.invoke(
            main,
            ["project", "rename", "proj1", "proj2", "--prefix", "xx", "--force"],
        )
        assert result.exit_code != 0
        assert "already exists" in result.output


def test_project_rename_conflict_prefix():
    """Test rename fails if new prefix already exists."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create two projects
        result = runner.invoke(main, ["project", "add", "proj1", "--prefix", "p1"])
        assert result.exit_code == 0
        result = runner.invoke(main, ["project", "add", "proj2", "--prefix", "p2"])
        assert result.exit_code == 0

        # Try to rename proj1 with proj2's prefix
        result = runner.invoke(
            main,
            ["project", "rename", "proj1", "newname", "--prefix", "p2", "--force"],
        )
        assert result.exit_code != 0
        assert "already used" in result.output


def test_project_rename_not_found():
    """Test rename fails if project doesn't exist."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(
            main,
            ["project", "rename", "nonexistent", "newname", "--force"],
        )
        assert result.exit_code != 0
        assert "not found" in result.output


def test_project_rename_json_output():
    """Test rename with JSON output."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create project and task
        result = runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"])
        assert result.exit_code == 0
        result = runner.invoke(main, ["add", "Task", "-p", "proj"])
        assert result.exit_code == 0

        # Rename with JSON output
        result = runner.invoke(
            main,
            [
                "project",
                "rename",
                "proj",
                "newproj",
                "--prefix",
                "np",
                "--no-reserve-alias",
                "--force",
                "--json",
            ],
        )
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert data["old_name"] == "proj"
        assert data["new_name"] == "newproj"
        assert data["old_prefix"] == "pr"
        assert data["new_prefix"] == "np"
        assert data["tasks_migrated"] == 1
        assert len(data["id_mapping"]) == 1
        assert data["id_mapping"][0]["old"] == "pr-1"
        assert data["id_mapping"][0]["new"] == "np-1"


def test_project_rename_same_name_different_prefix():
    """Test renaming only the prefix, keeping the name."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create project and task
        result = runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"])
        assert result.exit_code == 0
        result = runner.invoke(main, ["add", "Task", "-p", "proj"])
        assert result.exit_code == 0

        # Rename with same name but different prefix
        result = runner.invoke(
            main,
            [
                "project",
                "rename",
                "proj",
                "proj",
                "--prefix",
                "xx",
                "--no-reserve-alias",
                "--force",
            ],
        )
        assert result.exit_code == 0

        # Verify task ID was updated
        result = runner.invoke(main, ["show", "xx-1", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["id"] == "xx-1"
        assert data["project"] == "proj"


def test_project_rename_empty_project():
    """Test renaming a project with no tasks."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create empty project
        result = runner.invoke(main, ["project", "add", "empty", "--prefix", "em"])
        assert result.exit_code == 0

        # Rename
        result = runner.invoke(
            main,
            ["project", "rename", "empty", "renamed", "--prefix", "rn", "--force"],
        )
        assert result.exit_code == 0
        assert "Migrated" not in result.output or "0" in result.output

        # Verify project was renamed
        result = runner.invoke(main, ["project", "list", "--json"])
        projects = json.loads(result.output)
        project_names = [p["name"] for p in projects]
        assert "renamed" in project_names
        assert "empty" not in project_names


# =============================================================================
# rename_project edge-case tests
# =============================================================================


def test_rename_updates_blocked_by():
    """Test that blocked_by comma-separated lists are correctly updated."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "proj", "pr")
        create_task(conn, "pr-1", "Task 1", "proj")
        create_task(conn, "pr-2", "Task 2", "proj")
        create_task(conn, "pr-3", "Task 3", "proj")

        # Set pr-3 blocked by pr-1 and pr-2
        conn.execute(
            "UPDATE tasks SET blocked_by = ? WHERE id = ?",
            ("pr-1,pr-2", "pr-3"),
        )
        conn.commit()

        from bloon.db import rename_project

        rename_project(conn, "proj", "newproj", "np")

        # Verify blocked_by was updated
        row = conn.execute("SELECT blocked_by FROM tasks WHERE id = 'np-3'").fetchone()
        blocked = row["blocked_by"].split(",")
        assert "np-1" in blocked
        assert "np-2" in blocked
        assert "pr-1" not in blocked
        assert "pr-2" not in blocked


def test_rename_updates_blocked_by_with_spacing():
    """Test that blocked_by with spacing variants is correctly updated."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "proj", "pr")
        create_task(conn, "pr-1", "Task 1", "proj")
        create_task(conn, "pr-2", "Task 2", "proj")

        # Set blocked_by with spaces around commas
        conn.execute(
            "UPDATE tasks SET blocked_by = ? WHERE id = ?",
            ("pr-1, pr-2", "pr-2"),
        )
        conn.commit()

        from bloon.db import rename_project

        # This should not leave any pr- IDs behind
        rename_project(conn, "proj", "newproj", "np")

        row = conn.execute("SELECT blocked_by FROM tasks WHERE id = 'np-2'").fetchone()
        # Verify no old-prefix IDs remain
        assert "pr-" not in row["blocked_by"]


def test_rename_updates_sessions():
    """Test that session task references are updated during rename."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "proj", "pr")
        create_task(conn, "pr-1", "Task 1", "proj")

        from bloon.db import create_session, rename_project

        create_session(conn, "sess-123", task_id="pr-1")

        rename_project(conn, "proj", "newproj", "np")

        row = conn.execute("SELECT task_id FROM sessions WHERE id = 'sess-123'").fetchone()
        assert row["task_id"] == "np-1"


def test_rename_updates_work_queue():
    """Test that work queue entries are updated during rename."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "proj", "pr")
        create_task(conn, "pr-1", "Task 1", "proj")
        create_task(conn, "pr-2", "Task 2", "proj")

        from bloon.db import queue_add, rename_project

        queue_add(conn, "pr-1")
        queue_add(conn, "pr-2")

        rename_project(conn, "proj", "newproj", "np")

        rows = conn.execute("SELECT task_id FROM work_queue ORDER BY position").fetchall()
        task_ids = [r["task_id"] for r in rows]
        assert "np-1" in task_ids
        assert "np-2" in task_ids
        assert "pr-1" not in task_ids
        assert "pr-2" not in task_ids


def test_rename_updates_task_attachments():
    """Test that task_attachments references are updated during rename."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "proj", "pr")
        create_task(conn, "pr-1", "Task 1", "proj")

        # Create a minimal attachment and link it
        from bloon.db import rename_project

        conn.execute(
            "INSERT INTO attachments (hash, content, size) VALUES ('abc123', X'48454C4C4F', 5)"
        )
        conn.execute("INSERT INTO task_attachments (task_id, hash) VALUES ('pr-1', 'abc123')")
        conn.commit()

        rename_project(conn, "proj", "newproj", "np")

        row = conn.execute("SELECT task_id FROM task_attachments WHERE hash = 'abc123'").fetchone()
        assert row["task_id"] == "np-1"


def test_rename_updates_task_work_log():
    """Test that task_work_log entries are updated during rename."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "proj", "pr")
        create_task(conn, "pr-1", "Task 1", "proj")

        from bloon.db import rename_project

        # Insert directly to avoid deprecated API issues
        conn.execute("INSERT INTO task_work_log (task_id, event_type) VALUES ('pr-1', 'started')")
        conn.commit()

        rename_project(conn, "proj", "newproj", "np")

        row = conn.execute("SELECT task_id FROM task_work_log WHERE task_id = 'np-1'").fetchone()
        assert row is not None
        assert row["task_id"] == "np-1"

        # Verify no old refs remain
        old = conn.execute("SELECT COUNT(*) FROM task_work_log WHERE task_id = 'pr-1'").fetchone()[
            0
        ]
        assert old == 0


def test_rename_updates_task_aliases():
    """Test that task_aliases are updated during rename."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "proj", "pr")
        create_task(conn, "pr-1", "Task 1", "proj")
        create_task(conn, "pr-2", "Task 2", "proj")

        # Simulate a prior move: old-1 -> pr-1
        conn.execute(
            "INSERT INTO task_aliases (old_id, new_id, moved_at) "
            "VALUES ('old-1', 'pr-1', datetime('now'))"
        )
        # Simulate: pr-2 used to be pr-99
        conn.execute(
            "INSERT INTO task_aliases (old_id, new_id, moved_at) "
            "VALUES ('pr-99', 'pr-2', datetime('now'))"
        )
        conn.commit()

        from bloon.db import rename_project

        rename_project(conn, "proj", "newproj", "np")

        # old-1 -> np-1 (new_id updated, old_id preserved as lookup key)
        row = conn.execute("SELECT new_id FROM task_aliases WHERE old_id = 'old-1'").fetchone()
        assert row["new_id"] == "np-1"

        # pr-99 -> np-2 (new_id updated, old_id preserved for backward compat)
        row = conn.execute(
            "SELECT old_id, new_id FROM task_aliases WHERE old_id = 'pr-99'"
        ).fetchone()
        assert row is not None
        assert row["old_id"] == "pr-99"  # historical lookup key preserved
        assert row["new_id"] == "np-2"


def test_rename_audit_catches_missed_refs():
    """Test the post-rename audit catches leftover old-prefix IDs."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "proj", "pr")
        create_task(conn, "pr-1", "Task 1", "proj")

        # Manually insert a rogue reference that _update_task_id_refs won't find
        # (simulates a new table/column added without updating the rename logic)
        conn.execute("CREATE TABLE IF NOT EXISTS test_extra (id INTEGER PRIMARY KEY, task_id TEXT)")
        conn.execute("INSERT INTO test_extra (task_id) VALUES ('pr-1')")
        conn.commit()

        from bloon.db import _TASK_ID_COLUMNS, rename_project

        # Temporarily register the extra table so the audit checks it
        _TASK_ID_COLUMNS["test_extra"] = ["task_id"]
        try:
            # This should raise because the audit finds pr-1 in test_extra
            import pytest

            with pytest.raises(ValueError, match="Rename incomplete"):
                rename_project(conn, "proj", "newproj", "np")
        finally:
            del _TASK_ID_COLUMNS["test_extra"]
            conn.execute("DROP TABLE IF EXISTS test_extra")


def test_rename_no_leftover_ids_in_any_table():
    """Comprehensive check: after rename, no old-prefix IDs in any tracked table."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "proj", "pr")
        create_task(conn, "pr-1", "Parent", "proj")
        create_task(conn, "pr-2", "Child", "proj")
        create_task(conn, "pr-3", "Blocked", "proj")

        # Set up parent-child
        conn.execute("UPDATE tasks SET parent_id = 'pr-1' WHERE id = 'pr-2'")
        # Set up blocked_by
        conn.execute("UPDATE tasks SET blocked_by = 'pr-1,pr-2' WHERE id = 'pr-3'")
        # Add ref, comment, link, session, work_log, queue, attachment, alias
        add_ref(conn, "pr-1", "linear", "PROJ-1")
        add_comment(conn, "pr-1", "A comment")
        add_link(conn, "pr-1", "blocks", "pr-2")

        from bloon.db import (
            create_session,
            queue_add,
            rename_project,
        )

        create_session(conn, "sess-1", task_id="pr-1")
        conn.execute("INSERT INTO task_work_log (task_id, event_type) VALUES ('pr-2', 'started')")
        queue_add(conn, "pr-1")
        queue_add(conn, "pr-2")

        # Attachment
        conn.execute(
            "INSERT INTO attachments (hash, content, size) VALUES ('hash1', X'48454C4C4F', 5)"
        )
        conn.execute("INSERT INTO task_attachments (task_id, hash) VALUES ('pr-1', 'hash1')")

        # Alias
        conn.execute(
            "INSERT INTO task_aliases (old_id, new_id, moved_at) "
            "VALUES ('pr-99', 'pr-1', datetime('now'))"
        )
        conn.commit()

        rename_project(conn, "proj", "newproj", "np")

        # Sweep all tracked columns for old prefix
        from bloon.db import _audit_old_prefix_refs

        leftovers = _audit_old_prefix_refs(conn, "pr")
        assert leftovers == [], f"Leftover old-prefix refs found: {leftovers}"


# =============================================================================
# --tag filter tests
# =============================================================================


def test_list_tag_single():
    """Test that --tag filters tasks by a single tag."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"]).exit_code == 0
        assert (
            runner.invoke(main, ["add", "Tagged task", "-p", "proj", "--tag", "feature"]).exit_code
            == 0
        )
        assert (
            runner.invoke(main, ["add", "Another tagged", "-p", "proj", "--tag", "bug"]).exit_code
            == 0
        )
        assert (
            runner.invoke(
                main, ["add", "Multi tag", "-p", "proj", "--tag", "feature,bug"]
            ).exit_code
            == 0
        )
        assert runner.invoke(main, ["add", "No tags", "-p", "proj"]).exit_code == 0

        result = runner.invoke(main, ["list", "-p", "proj", "--tag", "feature", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert len(data) == 2
        titles = {t["title"] for t in data}
        assert "Tagged task" in titles
        assert "Multi tag" in titles


def test_list_tag_multiple_and():
    """Test that multiple --tag options use AND semantics."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"]).exit_code == 0
        assert (
            runner.invoke(
                main, ["add", "Both tags", "-p", "proj", "--tag", "feature,bug"]
            ).exit_code
            == 0
        )
        assert (
            runner.invoke(main, ["add", "Only feature", "-p", "proj", "--tag", "feature"]).exit_code
            == 0
        )
        assert runner.invoke(main, ["add", "Only bug", "-p", "proj", "--tag", "bug"]).exit_code == 0

        result = runner.invoke(
            main, ["list", "-p", "proj", "--tag", "feature", "--tag", "bug", "--json"]
        )
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert len(data) == 1
        assert data[0]["title"] == "Both tags"


def test_list_tag_no_matches():
    """Test --tag with no matching tasks returns empty list."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"]).exit_code == 0
        assert (
            runner.invoke(main, ["add", "A task", "-p", "proj", "--tag", "feature"]).exit_code == 0
        )

        result = runner.invoke(main, ["list", "-p", "proj", "--tag", "nonexistent", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert len(data) == 0


# =============================================================================
# Worktrees command tests
# =============================================================================


def test_worktrees_happy_path_json():
    """Happy path: worktrees with valid paths and focus show correct JSON."""
    import yaml

    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create two worktree directories
        wt1_dir = Path(tmpdir) / "wt1"
        wt1_dir.mkdir()
        wt2_dir = Path(tmpdir) / "wt2"
        wt2_dir.mkdir()

        # Each worktree's own config anchors its focus independently.
        (wt1_dir / "project-config.yaml").write_text("project: testproject\n")
        (wt2_dir / "project-config.yaml").write_text("project: testproject\n")
        conn = get_connection(db_path)
        init_db(conn)
        create_project(conn, "testproject", "bl")
        create_task(conn, "bl-42", "Focused task", "testproject")
        set_focus(conn, wt1_dir.resolve(), "bl-42")
        conn.commit()
        conn.close()

        # Write project-config.yaml
        config_path = Path(tmpdir) / "project-config.yaml"
        config_path.write_text(
            yaml.dump(
                {
                    "repo": "testproject",
                    "worktrees": [
                        {"name": "wb1", "path": str(wt1_dir)},
                        {"name": "wb2", "path": str(wt2_dir)},
                    ],
                }
            )
        )

        old_cwd = os.getcwd()
        try:
            os.chdir(tmpdir)
            result = runner.invoke(main, ["worktrees", "--json"])
        finally:
            os.chdir(old_cwd)

        assert result.exit_code == 0, f"Exit code {result.exit_code}: {result.output}"
        data = json.loads(result.output)
        assert "worktrees" in data
        assert len(data["worktrees"]) == 2

        wt1 = data["worktrees"][0]
        assert wt1["name"] == "wb1"
        assert wt1["path_exists"] is True
        assert wt1["focus"] == "bl-42"

        wt2 = data["worktrees"][1]
        assert wt2["name"] == "wb2"
        assert wt2["path_exists"] is True
        assert wt2["focus"] is None


def test_worktrees_missing_path():
    """Missing path shows path_exists: false, not 'no focus'."""
    import yaml

    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Reference a path that does not exist
        config_path = Path(tmpdir) / "project-config.yaml"
        config_path.write_text(
            yaml.dump(
                {
                    "repo": "testproject",
                    "worktrees": [
                        {"name": "ghost", "path": str(Path(tmpdir) / "nonexistent")},
                    ],
                }
            )
        )

        old_cwd = os.getcwd()
        try:
            os.chdir(tmpdir)
            result = runner.invoke(main, ["worktrees", "--json"])
        finally:
            os.chdir(old_cwd)

        assert result.exit_code == 0, f"Exit code {result.exit_code}: {result.output}"
        data = json.loads(result.output)
        wt = data["worktrees"][0]
        assert wt["path_exists"] is False
        assert wt["focus"] is None


def test_worktrees_empty_path():
    """Empty path string is treated as missing, not as cwd."""
    import yaml

    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        config_path = Path(tmpdir) / "project-config.yaml"
        config_path.write_text(
            yaml.dump(
                {
                    "repo": "testproject",
                    "worktrees": [
                        {"name": "empty", "path": ""},
                    ],
                }
            )
        )

        old_cwd = os.getcwd()
        try:
            os.chdir(tmpdir)
            result = runner.invoke(main, ["worktrees", "--json"])
        finally:
            os.chdir(old_cwd)

        assert result.exit_code == 0, f"Exit code {result.exit_code}: {result.output}"
        data = json.loads(result.output)
        wt = data["worktrees"][0]
        assert wt["path_exists"] is False
        assert wt["focus"] is None


def test_worktrees_yaml_parse_error():
    """Invalid YAML in project-config.yaml shows parse error."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        config_path = Path(tmpdir) / "project-config.yaml"
        config_path.write_text(":\n  - :\n    bad: [unclosed")

        old_cwd = os.getcwd()
        try:
            os.chdir(tmpdir)
            result = runner.invoke(main, ["worktrees", "--json"])
        finally:
            os.chdir(old_cwd)

        assert result.exit_code == 0
        data = json.loads(result.output)
        assert "error" in data
        assert "Invalid YAML" in data["error"] or "parse_error" in data.get("error_type", "")


def test_worktrees_schema_error_not_dict():
    """YAML root that is a list (not dict) shows schema error."""
    import yaml

    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        config_path = Path(tmpdir) / "project-config.yaml"
        config_path.write_text(yaml.dump(["item1", "item2"]))

        old_cwd = os.getcwd()
        try:
            os.chdir(tmpdir)
            result = runner.invoke(main, ["worktrees", "--json"])
        finally:
            os.chdir(old_cwd)

        assert result.exit_code == 0
        data = json.loads(result.output)
        assert "error" in data
        assert "schema_error" in data.get("error_type", "")


def test_worktrees_json_output_format():
    """Validate complete JSON structure has all expected fields."""
    import yaml

    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        wt_dir = Path(tmpdir) / "wt1"
        wt_dir.mkdir()

        # Set up focus
        claude_dir = wt_dir / ".claude"
        claude_dir.mkdir()
        (claude_dir / "current-task").write_text("bl-10")

        config_path = Path(tmpdir) / "project-config.yaml"
        config_path.write_text(
            yaml.dump(
                {
                    "repo": "testproject",
                    "worktrees": [
                        {"name": "wb1", "path": str(wt_dir)},
                    ],
                }
            )
        )

        old_cwd = os.getcwd()
        try:
            os.chdir(tmpdir)
            result = runner.invoke(main, ["worktrees", "--json"])
        finally:
            os.chdir(old_cwd)

        assert result.exit_code == 0, f"Exit code {result.exit_code}: {result.output}"
        data = json.loads(result.output)
        assert "worktrees" in data

        wt = data["worktrees"][0]
        expected_fields = {
            "name",
            "path",
            "path_exists",
            "focus",
            "last_activity",
            "time_ago",
            "stale",
        }
        assert set(wt.keys()) == expected_fields, f"Fields mismatch: got {set(wt.keys())}"

        # Type checks
        assert isinstance(wt["name"], str)
        assert isinstance(wt["path"], str)
        assert isinstance(wt["path_exists"], bool)
        assert isinstance(wt["stale"], bool)
        # focus can be str or None
        assert wt["focus"] is None or isinstance(wt["focus"], str)
        # last_activity can be str or None
        assert wt["last_activity"] is None or isinstance(wt["last_activity"], str)
        # time_ago can be str or None
        assert wt["time_ago"] is None or isinstance(wt["time_ago"], str)


def test_worktrees_no_config():
    """No project-config.yaml at all shows missing config error."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # No project-config.yaml created

        old_cwd = os.getcwd()
        try:
            os.chdir(tmpdir)
            result = runner.invoke(main, ["worktrees", "--json"])
        finally:
            os.chdir(old_cwd)

        assert result.exit_code == 0
        data = json.loads(result.output)
        assert "error" in data
        assert "No project-config.yaml" in data["error"]
        assert data.get("error_type") == "missing"


# =============================================================================
# Decompose command tests
# =============================================================================


def test_decompose_preview():
    """Test decompose shows preview of parsed done_when items."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"]).exit_code == 0
        assert (
            runner.invoke(
                main,
                [
                    "add",
                    "Parent task",
                    "-p",
                    "proj",
                    "--done-when",
                    "- Tests pass\n- Docs updated\n- Code reviewed",
                ],
            ).exit_code
            == 0
        )

        result = runner.invoke(main, ["decompose", "pr-1", "--per-item", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["mode"] == "preview"
        assert data["item_count"] == 3
        assert data["items"][0]["title"] == "Tests pass"
        assert data["items"][1]["title"] == "Docs updated"
        assert data["items"][2]["title"] == "Code reviewed"


def test_decompose_execute():
    """Test decompose --execute creates subtasks."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"]).exit_code == 0
        assert (
            runner.invoke(
                main,
                [
                    "add",
                    "Parent task",
                    "-p",
                    "proj",
                    "--done-when",
                    "- Tests pass\n- Docs updated",
                ],
            ).exit_code
            == 0
        )

        result = runner.invoke(main, ["decompose", "pr-1", "--per-item", "--execute", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["mode"] == "execute"
        # 2 done_when items + 2 auto-created closing subtasks (Review + Documentation)
        assert len(data["created"]) == 4
        assert data["created"][0] == "pr-2"
        assert data["created"][1] == "pr-3"

        # Verify subtasks exist under parent (2 from done_when + 2 closing)
        result2 = runner.invoke(main, ["list", "-p", "proj", "--parent", "pr-1", "--json"])
        assert result2.exit_code == 0
        children = json.loads(result2.output)
        assert len(children) == 4
        titles = [c["title"] for c in children]
        assert any("Review:" in t for t in titles)
        assert any("Documentation:" in t for t in titles)


def test_decompose_refresh():
    """Test --refresh reuses matching subtasks instead of duplicating them."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"]).exit_code == 0
        assert (
            runner.invoke(
                main,
                [
                    "add",
                    "Parent task",
                    "-p",
                    "proj",
                    "--done-when",
                    "- Step A\n- Step B",
                ],
            ).exit_code
            == 0
        )

        # Create initial subtasks
        assert runner.invoke(main, ["decompose", "pr-1", "--per-item", "--execute"]).exit_code == 0

        # Mark one as done
        assert runner.invoke(main, ["done", "pr-2"]).exit_code == 0

        # Refresh keeps existing children and adds missing items.
        result = runner.invoke(
            main, ["decompose", "pr-1", "--per-item", "--refresh", "--execute", "--json"]
        )
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["existing_completed"] == 1
        # Both items already have a subtask (one done, one pending) and the
        # closing subtasks survive, so nothing is recreated.
        assert data["created"] == []
        subs = json.loads(runner.invoke(main, ["subtasks", "pr-1", "--json"]).output)
        titles = [t["title"] for t in subs]
        assert len(titles) == len(set(titles)) == 4


def test_decompose_no_done_when_guidance():
    """Test decompose without done_when outputs guidance instead of hard error."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"]).exit_code == 0
        assert runner.invoke(main, ["add", "No criteria", "-p", "proj"]).exit_code == 0

        result = runner.invoke(main, ["decompose", "pr-1", "--per-item", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["status"] == "needs_definition"
        assert data["phase"] == "captured"
        assert data["task_id"] == "pr-1"
        assert "suggested_actions" in data
        assert any(a["action"] == "define" for a in data["suggested_actions"])


def test_decompose_no_done_when_research_phase():
    """Test guidance infers research phase when task has description or comments."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"]).exit_code == 0
        assert (
            runner.invoke(
                main,
                [
                    "add",
                    "Has context",
                    "-p",
                    "proj",
                    "--description",
                    "Some research findings",
                ],
            ).exit_code
            == 0
        )

        result = runner.invoke(main, ["decompose", "pr-1", "--per-item", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["status"] == "needs_definition"
        assert data["phase"] == "research"
        assert data["has_description"] is True
        assert data["context"] is not None


def test_decompose_no_done_when_with_comments():
    """Test guidance includes comment context and infers research phase."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"]).exit_code == 0
        assert runner.invoke(main, ["add", "Bare task", "-p", "proj"]).exit_code == 0
        assert runner.invoke(main, ["comment", "pr-1", "Research: found approach"]).exit_code == 0

        result = runner.invoke(main, ["decompose", "pr-1", "--per-item", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["phase"] == "research"
        assert data["has_comments"] is True
        assert data["comment_count"] == 1


def test_decompose_no_done_when_human_output():
    """Test guidance human-readable output includes key elements."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"]).exit_code == 0
        assert runner.invoke(main, ["add", "Undefined task", "-p", "proj"]).exit_code == 0

        result = runner.invoke(main, ["decompose", "pr-1", "--per-item"])
        assert result.exit_code == 0
        assert "NEEDS DEFINITION" in result.output
        assert "captured" in result.output
        assert "Next steps" in result.output


def test_decompose_define_flag():
    """Test --define sets done_when and proceeds with decompose."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"]).exit_code == 0
        assert runner.invoke(main, ["add", "Task to define", "-p", "proj"]).exit_code == 0

        result = runner.invoke(
            main,
            [
                "decompose",
                "pr-1",
                "--per-item",
                "--json",
                "--define",
                "- Step A\n- Step B\n- Step C",
            ],
        )
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["mode"] == "preview"
        assert data["item_count"] == 3
        assert data["items"][0]["title"] == "Step A"


def test_decompose_define_and_execute():
    """Test --define combined with --execute creates subtasks in one shot."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"]).exit_code == 0
        assert runner.invoke(main, ["add", "Task to define", "-p", "proj"]).exit_code == 0

        result = runner.invoke(
            main,
            [
                "decompose",
                "pr-1",
                "--per-item",
                "--execute",
                "--json",
                "--define",
                "- Alpha\n- Beta",
            ],
        )
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["mode"] == "execute"
        # 2 done_when items + 2 closing subtasks
        assert len(data["created"]) == 4


def test_decompose_single_line_format():
    """Test decompose handles single-line ' - ' separated format."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"]).exit_code == 0
        assert (
            runner.invoke(
                main,
                [
                    "add",
                    "Task",
                    "-p",
                    "proj",
                    "--done-when",
                    "- Item A - Item B - Item C",
                ],
            ).exit_code
            == 0
        )

        result = runner.invoke(main, ["decompose", "pr-1", "--per-item", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["item_count"] == 3
        titles = [i["title"] for i in data["items"]]
        assert "Item A" in titles
        assert "Item B" in titles
        assert "Item C" in titles


def test_decompose_clarity_assessment():
    """Test clarity assessment flags vague items."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"]).exit_code == 0
        assert (
            runner.invoke(
                main,
                [
                    "add",
                    "Task",
                    "-p",
                    "proj",
                    "--done-when",
                    "- Implement the feature\n- Tests pass for all edge cases\n- Fix bugs",
                ],
            ).exit_code
            == 0
        )

        result = runner.invoke(main, ["decompose", "pr-1", "--per-item", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        clarities = {i["title"]: i["clarity"] for i in data["items"]}
        assert clarities["Implement the feature"] == "vague"
        assert clarities["Tests pass for all edge cases"] == "clear"
        assert clarities["Fix bugs"] == "vague"


def test_decompose_json_output_format():
    """Test JSON output has all expected fields."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"]).exit_code == 0
        assert (
            runner.invoke(
                main,
                [
                    "add",
                    "Task",
                    "-p",
                    "proj",
                    "--done-when",
                    "- Step 1\n  - Sub detail\n- Step 2",
                ],
            ).exit_code
            == 0
        )

        result = runner.invoke(main, ["decompose", "pr-1", "--per-item", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)

        # Top-level fields
        assert "task_id" in data
        assert "title" in data
        assert "item_count" in data
        assert "items" in data
        assert "mode" in data

        # Item fields
        item = data["items"][0]
        assert "index" in item
        assert "title" in item
        assert "description" in item
        assert "clarity" in item

        # Sub-detail should be in description (retains bullet prefix)
        assert "Sub detail" in data["items"][0]["description"]
        assert data["items"][0]["title"] == "Step 1"


def test_decompose_prose_sentence_splitting():
    """Test decompose splits period-separated prose into individual items."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"]).exit_code == 0
        done_when = (
            "All 69 tests classified (VALID/WORKAROUND/BUG-PROTECTOR/THIN). "
            "Adapter void serialization bug fixed. "
            "All BUG-PROTECTOR tests converted to proper xfail or fixed. "
            "All THIN tests strengthened with body/behavioral assertions. "
            "External review completed on fixes."
        )
        assert (
            runner.invoke(
                main,
                [
                    "add",
                    "Task",
                    "-p",
                    "proj",
                    "--done-when",
                    done_when,
                ],
            ).exit_code
            == 0
        )

        result = runner.invoke(main, ["decompose", "pr-1", "--per-item", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)

        assert data["item_count"] == 5
        titles = [item["title"] for item in data["items"]]
        assert "All 69 tests classified (VALID/WORKAROUND/BUG-PROTECTOR/THIN)" in titles
        assert "Adapter void serialization bug fixed" in titles
        assert "External review completed on fixes" in titles


def test_decompose_single_sentence_no_split():
    """Test that a single sentence stays as one item."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"]).exit_code == 0
        assert (
            runner.invoke(
                main,
                [
                    "add",
                    "Task",
                    "-p",
                    "proj",
                    "--done-when",
                    "Fix the authentication bug in the login flow",
                ],
            ).exit_code
            == 0
        )

        result = runner.invoke(main, ["decompose", "pr-1", "--per-item", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)

        assert data["item_count"] == 1
        assert data["items"][0]["title"] == "Fix the authentication bug in the login flow"


def test_decompose_prose_with_abbreviations():
    """Test that abbreviations like e.g. and i.e. don't cause false splits."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"]).exit_code == 0
        done_when = "Fix the bug e.g. the auth issue. Update the docs."
        assert (
            runner.invoke(
                main,
                [
                    "add",
                    "Task",
                    "-p",
                    "proj",
                    "--done-when",
                    done_when,
                ],
            ).exit_code
            == 0
        )

        result = runner.invoke(main, ["decompose", "pr-1", "--per-item", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)

        assert data["item_count"] == 2
        assert "e.g." in data["items"][0]["title"]
        assert "Update the docs" in data["items"][1]["title"]


def test_decompose_prose_execute_creates_subtasks():
    """Test that prose splitting works end-to-end with --execute."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert runner.invoke(main, ["project", "add", "proj", "--prefix", "pr"]).exit_code == 0
        done_when = "Auth module fixed. Tests pass. Docs updated."
        assert (
            runner.invoke(
                main,
                [
                    "add",
                    "Task",
                    "-p",
                    "proj",
                    "--done-when",
                    done_when,
                ],
            ).exit_code
            == 0
        )

        result = runner.invoke(main, ["decompose", "pr-1", "--per-item", "--execute", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)

        assert data["item_count"] == 3
        # 3 from prose + 2 auto-created closing subtasks (Review + Documentation)
        assert len(data["created"]) == 5
        assert data["mode"] == "execute"


# =============================================================================
# Task alias / redirect tests
# =============================================================================


def test_alias_db_get_task_with_old_id():
    """DB-level: get_task() with old ID returns the moved task."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "source", "sr")
        create_project(conn, "target", "tg")
        create_task(conn, "sr-1", "Moveable task", "source")

        # Move the task
        moved = move_task(conn, "sr-1", "target", "tg")
        assert moved == [("sr-1", "tg-1")]

        # get_task with old ID should return the moved task
        task = get_task(conn, "sr-1")
        assert task is not None
        assert task["id"] == "tg-1"
        assert task["project"] == "target"
        assert task["title"] == "Moveable task"


def test_alias_db_chain_resolution():
    """DB-level: Move twice (A->B, B->C), get_task(A) returns C."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "alpha", "al")
        create_project(conn, "beta", "be")
        create_project(conn, "gamma", "ga")
        create_task(conn, "al-1", "Chain task", "alpha")

        # Move A -> B
        moved1 = move_task(conn, "al-1", "beta", "be")
        assert moved1 == [("al-1", "be-1")]

        # Move B -> C
        moved2 = move_task(conn, "be-1", "gamma", "ga")
        assert moved2 == [("be-1", "ga-1")]

        # get_task with original A ID should return C
        task = get_task(conn, "al-1")
        assert task is not None
        assert task["id"] == "ga-1"
        assert task["project"] == "gamma"

        # get_task with B ID should also return C
        task_b = get_task(conn, "be-1")
        assert task_b is not None
        assert task_b["id"] == "ga-1"


def test_alias_db_get_task_aliases():
    """DB-level: get_task_aliases() returns former IDs."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "source", "sr")
        create_project(conn, "target", "tg")
        create_task(conn, "sr-1", "Alias task", "source")

        move_task(conn, "sr-1", "target", "tg")

        aliases = get_task_aliases(conn, "tg-1")
        assert len(aliases) == 1
        assert aliases[0]["old_id"] == "sr-1"
        assert "moved_at" in aliases[0]


def test_alias_db_chain_flattening():
    """DB-level: Chain flattening - aliases pointing to moved ID get updated."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "alpha", "al")
        create_project(conn, "beta", "be")
        create_project(conn, "gamma", "ga")
        create_task(conn, "al-1", "Flatten task", "alpha")

        # Move A -> B
        move_task(conn, "al-1", "beta", "be")

        # Move B -> C (should flatten al-1 alias to point to ga-1)
        move_task(conn, "be-1", "gamma", "ga")

        # All aliases should now point to ga-1
        aliases = get_task_aliases(conn, "ga-1")
        old_ids = [a["old_id"] for a in aliases]
        assert "al-1" in old_ids
        assert "be-1" in old_ids

        # resolve_task_alias should resolve in one hop (flattened)
        resolved = resolve_task_alias(conn, "al-1")
        assert resolved == "ga-1"


def test_alias_cli_show_redirect():
    """CLI: bloon show OLD_ID works and shows redirect info."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create and move task
        result = runner.invoke(main, ["add", "Redirect task", "-p", "source", "--prefix", "sr"])
        assert result.exit_code == 0

        runner.invoke(main, ["project", "add", "target", "--prefix", "tg"])
        result = runner.invoke(main, ["move", "sr-1", "target"])
        assert result.exit_code == 0

        # Show with old ID should redirect
        result = runner.invoke(main, ["show", "sr-1"])
        assert result.exit_code == 0
        assert "redirected to tg-1" in result.output
        assert "Redirect task" in result.output

        # Show with old ID in JSON should include redirect info
        result = runner.invoke(main, ["show", "sr-1", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["id"] == "tg-1"
        assert data["redirected_from"] == "sr-1"
        assert "sr-1" in data["formerly"]


def test_alias_cli_update_via_old_id():
    """CLI: bloon update OLD_ID --status done updates the moved task."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create and move task
        result = runner.invoke(main, ["add", "Update via alias", "-p", "source", "--prefix", "sr"])
        assert result.exit_code == 0

        runner.invoke(main, ["project", "add", "target", "--prefix", "tg"])
        runner.invoke(main, ["move", "sr-1", "target"])

        # Update using old ID (CLI command is 'edit')
        result = runner.invoke(main, ["edit", "sr-1", "--status", "done"])
        assert result.exit_code == 0

        # Verify the moved task was updated
        result = runner.invoke(main, ["show", "tg-1", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["status"] == "done"


def test_alias_cli_show_formerly():
    """CLI: bloon show NEW_ID shows 'Formerly' line with old IDs."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create and move task
        result = runner.invoke(main, ["add", "Formerly task", "-p", "source", "--prefix", "sr"])
        assert result.exit_code == 0

        runner.invoke(main, ["project", "add", "target", "--prefix", "tg"])
        runner.invoke(main, ["move", "sr-1", "target"])

        # Show the new ID - should show "Formerly" line
        result = runner.invoke(main, ["show", "tg-1"])
        assert result.exit_code == 0
        assert "Formerly" in result.output
        assert "sr-1" in result.output


def test_cli_shadow_failed_create_leaves_project_unregistered():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path), "PATH": ""}
        result = runner.invoke(
            main, ["shadow", "PROJ-9999", "--create", "-p", "example", "--prefix", "ex"]
        )
        assert result.exit_code == 1
        listing = runner.invoke(main, ["project", "list"])
        assert "example" not in listing.output


def test_cli_ref_output_shows_type_and_search_matches_refs():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}
        result = runner.invoke(main, ["add", "Task", "-p", "example", "--prefix", "ex"])
        task_id = _extract_task_id(result.output)
        added = runner.invoke(main, ["ref", task_id, "--add", "github:example/repo#42"])
        assert "[github] example/repo#42" in added.output
        runner.invoke(main, ["ref", task_id, "https://example.test/spec", "Design spec"])
        listed = runner.invoke(main, ["ref", task_id])
        assert "[github] example/repo#42" in listed.output
        assert "[url] https://example.test/spec (Design spec)" in listed.output
        for query in ("example/repo#42", "github:example/repo#42", "example.test/spec"):
            found = runner.invoke(main, ["search", "-p", "example", query, "--json"])
            assert task_id in found.output, query
        ctx = json.loads(runner.invoke(main, ["context", task_id, "--json"]).output)
        assert "refs" not in ctx
        top = {r["value"]: r["description"] for r in ctx["task"]["refs"]}
        assert top["https://example.test/spec"] == "Design spec"


def test_cli_sync_no_project_hints_at_p_flag(tmp_path, monkeypatch):
    runner = CliRunner()
    runner.env = {"BLOON_DB_PATH": str(tmp_path / "test.db")}
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(main, ["sync"])
    assert result.exit_code == 1
    assert "-p" in result.output


def test_cli_ref_list_keeps_insertion_order_and_comment_time_is_local():
    from datetime import datetime

    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}
        result = runner.invoke(main, ["add", "Task", "-p", "example", "--prefix", "ex"])
        task_id = _extract_task_id(result.output)
        for value in ("linear:ZZ-1", "github:example/repo#1", "https://example.test/x"):
            runner.invoke(main, ["ref", task_id, "--add", value])
        out = runner.invoke(main, ["ref", task_id]).output
        assert out.index("ZZ-1") < out.index("example/repo#1") < out.index("example.test/x")
        before = datetime.now().isoformat(timespec="seconds")
        runner.invoke(main, ["comment", task_id, "note"])
        data = json.loads(runner.invoke(main, ["comment", task_id, "--list", "--json"]).output)
        after = datetime.now().isoformat(timespec="seconds")
        assert before <= data[0]["created_at"] <= after


def test_comment_times_mixed_utc_and_local_rows(monkeypatch):
    import sqlite3
    import time

    monkeypatch.setenv("TZ", "America/Los_Angeles")
    time.tzset()
    try:
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}
            result = runner.invoke(main, ["add", "Task", "-p", "example", "--prefix", "ex"])
            task_id = _extract_task_id(result.output)
            raw = sqlite3.connect(db_path)
            rows = [
                ("legacy utc", "2026-11-14 08:08:45"),  # 00:08:45 local
                ("new local", "2026-11-14T00:09:33"),
                ("legacy utc late", "2026-11-14 08:30:00.500"),  # 00:30:00.5 local
                ("new local early", "2026-11-14T00:01:00"),
            ]
            for body, created in rows:
                raw.execute(
                    "INSERT INTO task_comments (task_id, body, created_at, sync_id) "
                    "VALUES (?, ?, ?, ?)",
                    (task_id, body, created, f"sync-{body}"),
                )
            raw.commit()
            before = raw.execute("SELECT created_at FROM task_comments ORDER BY id").fetchall()

            first = runner.invoke(main, ["comment", task_id, "--list", "--json"])
            data = json.loads(first.output)
            assert [c["body"] for c in data] == [
                "new local early",
                "legacy utc",
                "new local",
                "legacy utc late",
            ]
            assert data[1]["created_at"] == "2026-11-14T00:08:45"
            assert data[3]["created_at"] == "2026-11-14T00:30:00.500000"
            # Stable across runs, and the stored rows (and so sync content) are untouched.
            assert runner.invoke(main, ["comment", task_id, "--list", "--json"]).output == (
                first.output
            )
            ctx = json.loads(runner.invoke(main, ["context", task_id, "--json"]).output)
            assert [c["created_at"][:16] for c in ctx["comments"]] == [
                d["created_at"][:16] for d in data
            ]
            assert raw.execute("SELECT created_at FROM task_comments ORDER BY id").fetchall() == (
                before
            )
    finally:
        monkeypatch.undo()
        time.tzset()
