"""Tests for tree command enhancements (bl-180).

Tests the helper functions and tree display features added for the roadmap command.
"""

import tempfile
from pathlib import Path

from click.testing import CliRunner

from bloon.cli.main import main
from bloon.db import get_connection, init_db


def _extract_task_id(output: str) -> str:
    """Extract task ID from CLI output like 'Created te-1: Title'."""
    # Handle output that may include "Registered project" messages
    for line in output.strip().split("\n"):
        if line.startswith("Created "):
            # Format: "Created te-1: Title"
            parts = line.split(" ", 2)
            if len(parts) >= 2:
                task_id = parts[1].rstrip(":")
                return task_id
    raise ValueError(f"Could not extract task ID from output: {output}")


class TestFormatRefsCompact:
    """Test format_refs_compact helper function."""

    def test_format_refs_compact_linear_only(self):
        """Linear ref only displays as bare ID."""
        from bloon.cli.tasks import format_refs_compact

        refs = [{"ref_type": "linear", "ref_value": "PROJ-9011"}]
        result = format_refs_compact(refs, None)
        assert result == "(PROJ-9011)"

    def test_format_refs_compact_pr_only(self):
        """PR ref displays with # prefix."""
        from bloon.cli.tasks import format_refs_compact

        refs = [{"ref_type": "pr", "ref_value": "123"}]
        result = format_refs_compact(refs, None)
        assert result == "(#123)"

    def test_format_refs_compact_both(self):
        """Multiple refs are separated by /."""
        from bloon.cli.tasks import format_refs_compact

        refs = [
            {"ref_type": "linear", "ref_value": "PROJ-9011"},
            {"ref_type": "pr", "ref_value": "123"},
        ]
        result = format_refs_compact(refs, None)
        assert result == "(PROJ-9011/#123)"

    def test_format_refs_compact_empty(self):
        """No refs returns empty string."""
        from bloon.cli.tasks import format_refs_compact

        result = format_refs_compact([], None)
        assert result == ""

    def test_format_refs_with_needs_linear(self):
        """Shows NEEDED when needs_linear but no linear ref."""
        from bloon.cli.tasks import format_refs_compact

        refs = []
        expectations = {"needs_linear": True}
        result = format_refs_compact(refs, expectations)
        assert result == "(NEEDED)"

    def test_format_refs_with_needs_pr(self):
        """Shows NEEDED for PR only if linear ref exists."""
        from bloon.cli.tasks import format_refs_compact

        # Has linear but needs PR
        refs = [{"ref_type": "linear", "ref_value": "PROJ-9011"}]
        expectations = {"needs_pr": True}
        result = format_refs_compact(refs, expectations)
        assert result == "(PROJ-9011/NEEDED)"

        # No linear, needs PR - don't show NEEDED since PR expectation
        # only applies when there's an external tracker
        refs = []
        result = format_refs_compact(refs, expectations)
        assert result == ""

    def test_format_refs_github_counts_as_external(self):
        """GitHub refs count as external tracker."""
        from bloon.cli.tasks import format_refs_compact

        refs = [{"ref_type": "github", "ref_value": "38"}]
        result = format_refs_compact(refs, None)
        assert result == "(gh:38)"


class TestGetTaskStatusIcon:
    """Test get_task_status_icon helper function."""

    def test_get_task_status_icon_done(self):
        """Done tasks show green checkmark."""
        from bloon.cli.tasks import get_task_status_icon

        task = {"id": "te-1", "status": "done"}
        # We need a mock conn that won't be used (done status returns early)
        result = get_task_status_icon(task, None)
        assert result == "[green]V[/green]"

    def test_get_task_status_icon_closed(self):
        """Closed tasks show green checkmark."""
        from bloon.cli.tasks import get_task_status_icon

        task = {"id": "te-1", "status": "closed"}
        result = get_task_status_icon(task, None)
        assert result == "[green]V[/green]"

    def test_get_task_status_icon_archived(self):
        """Archived tasks show dim A."""
        from bloon.cli.tasks import get_task_status_icon

        task = {"id": "te-1", "status": "archived"}
        result = get_task_status_icon(task, None)
        assert result == "[dim]A[/dim]"

    def test_get_task_status_icon_blocked_by_field(self):
        """Tasks with blocked_by field show red x."""
        from bloon.cli.tasks import get_task_status_icon

        task = {"id": "te-1", "status": "open", "blocked_by": "te-2"}
        result = get_task_status_icon(task, None)
        assert result == "[red]x[/red]"

    def test_get_task_status_icon_in_progress(self):
        """In-progress tasks show cyan arrow."""
        from bloon.cli.tasks import get_task_status_icon

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            task = {"id": "te-1", "status": "in_progress"}
            result = get_task_status_icon(task, conn)
            assert result == "[cyan]>[/cyan]"

    def test_get_task_status_icon_open(self):
        """Open tasks show dim circle."""
        from bloon.cli.tasks import get_task_status_icon

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            task = {"id": "te-1", "status": "open"}
            result = get_task_status_icon(task, conn)
            assert result == "[dim]o[/dim]"


class TestExpectationsHelpers:
    """Test expectations helper functions in db.py."""

    def test_get_set_expectations(self):
        """Test getting and setting expectations."""
        from bloon.db import create_task, get_expectations, set_expectations, create_project

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            # Register project and create task
            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Test task", "test")

            # Initially no expectations
            assert get_expectations(conn, "te-1") is None

            # Set expectations
            set_expectations(conn, "te-1", {"needs_linear": True})
            expectations = get_expectations(conn, "te-1")
            assert expectations == {"needs_linear": True}

            # Update expectations
            set_expectations(conn, "te-1", {"needs_linear": True, "needs_pr": True})
            expectations = get_expectations(conn, "te-1")
            assert expectations == {"needs_linear": True, "needs_pr": True}

            # Clear expectations
            set_expectations(conn, "te-1", None)
            assert get_expectations(conn, "te-1") is None

    def test_create_task_with_expectations(self):
        """Test creating task with expectations parameter."""
        from bloon.db import create_task, get_expectations, create_project

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            create_task(
                conn,
                "te-1",
                "Test task",
                "test",
                expectations={"needs_linear": True, "needs_pr": True},
            )

            expectations = get_expectations(conn, "te-1")
            assert expectations == {"needs_linear": True, "needs_pr": True}


class TestTreeCommandOptions:
    """Integration tests for tree command options."""

    def test_tree_basic(self):
        """Basic tree functionality preserved."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            # Create project and task
            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            result = runner.invoke(main, ["add", "Test task", "-p", "test"])
            assert result.exit_code == 0

            # Run tree
            result = runner.invoke(main, ["tree", "-p", "test"])
            assert result.exit_code == 0
            assert "Test task" in result.output

    def test_tree_with_refs(self):
        """Refs displayed inline in tree."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            # Create task with ref
            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            result = runner.invoke(
                main, ["add", "Test task", "-p", "test", "--ref", "linear:PROJ-1234"]
            )
            assert result.exit_code == 0

            # Run tree - should show ref
            result = runner.invoke(main, ["tree", "-p", "test"])
            assert result.exit_code == 0
            assert "PROJ-1234" in result.output

    def test_tree_from_task(self):
        """--from option filters to subtree."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            # Create parent and child tasks
            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            result = runner.invoke(main, ["add", "Parent task", "-p", "test"])
            parent_id = _extract_task_id(result.output)

            result = runner.invoke(
                main, ["add", "Child task", "-p", "test", "--parent", parent_id]
            )
            child_id = _extract_task_id(result.output)

            # Run tree from parent
            result = runner.invoke(main, ["tree", "--from", parent_id])
            assert result.exit_code == 0
            assert "Parent task" in result.output
            assert "Child task" in result.output

    def test_tree_depth_limit(self):
        """--depth option limits tree depth."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            # Create 3-level hierarchy
            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            result = runner.invoke(main, ["add", "Level 0", "-p", "test"])
            l0_id = _extract_task_id(result.output)

            result = runner.invoke(
                main, ["add", "Level 1", "-p", "test", "--parent", l0_id]
            )
            l1_id = _extract_task_id(result.output)

            result = runner.invoke(
                main, ["add", "Level 2", "-p", "test", "--parent", l1_id]
            )

            # Run tree with depth 1 - should show Level 0 and Level 1, not Level 2
            result = runner.invoke(main, ["tree", "-p", "test", "--depth", "1"])
            assert result.exit_code == 0
            assert "Level 0" in result.output
            assert "Level 1" in result.output
            assert "Level 2" not in result.output

    def test_tree_no_refs(self):
        """--no-refs hides refs from display."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            # Create task with ref
            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            result = runner.invoke(
                main, ["add", "Test task", "-p", "test", "--ref", "linear:PROJ-1234"]
            )

            # Run tree with --no-refs
            result = runner.invoke(main, ["tree", "-p", "test", "--no-refs"])
            assert result.exit_code == 0
            assert "PROJ-1234" not in result.output

    def test_roadmap_alias(self):
        """roadmap is an alias for tree."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            result = runner.invoke(main, ["add", "Test task", "-p", "test"])

            # Run roadmap
            result = runner.invoke(main, ["roadmap", "-p", "test"])
            assert result.exit_code == 0
            assert "Test task" in result.output

    def test_tree_json_output(self):
        """--json outputs valid JSON structure."""
        import json

        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            result = runner.invoke(
                main,
                [
                    "add",
                    "Test task",
                    "-p",
                    "test",
                    "--needs-linear",
                    "--ref",
                    "linear:PROJ-1234",
                ],
            )

            # Run tree with --json
            result = runner.invoke(main, ["tree", "-p", "test", "--json"])
            assert result.exit_code == 0

            data = json.loads(result.output)
            assert "tasks" in data
            assert len(data["tasks"]) == 1
            assert data["tasks"][0]["title"] == "Test task"
            assert data["tasks"][0]["refs"][0]["type"] == "linear"
            assert data["tasks"][0]["expectations"]["needs_linear"] is True

    def test_add_with_expectations(self):
        """--needs-linear and --needs-pr flags on add command."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            result = runner.invoke(
                main,
                ["add", "Test task", "-p", "test", "--needs-linear", "--needs-pr"],
            )
            assert result.exit_code == 0
            task_id = _extract_task_id(result.output)

            # Verify in tree - should show NEEDED
            result = runner.invoke(main, ["tree", "-p", "test"])
            assert "NEEDED" in result.output

    def test_edit_with_expectations(self):
        """Expectations can be set via edit command."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            result = runner.invoke(main, ["add", "Test task", "-p", "test"])
            task_id = _extract_task_id(result.output)

            # Edit to add expectation
            result = runner.invoke(main, ["edit", task_id, "--needs-linear"])
            assert result.exit_code == 0

            # Verify in tree
            result = runner.invoke(main, ["tree", "-p", "test"])
            assert "NEEDED" in result.output

    def test_expectations_clear(self):
        """Expectations can be cleared via edit command."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            result = runner.invoke(
                main, ["add", "Test task", "-p", "test", "--needs-linear"]
            )
            task_id = _extract_task_id(result.output)

            # Initially shows NEEDED
            result = runner.invoke(main, ["tree", "-p", "test"])
            assert "NEEDED" in result.output

            # Clear expectation
            result = runner.invoke(main, ["edit", task_id, "--no-needs-linear"])
            assert result.exit_code == 0

            # No longer shows NEEDED
            result = runner.invoke(main, ["tree", "-p", "test"])
            assert "NEEDED" not in result.output
