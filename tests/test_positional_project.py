"""Tests for positional project argument across CLI commands.

Verifies that `bloon <cmd> PROJECT ...` works as an alternative to
`bloon <cmd> -p PROJECT ...` for commands that accept a project filter.
"""

import json
import tempfile
from pathlib import Path

from click.testing import CliRunner

from bloon.cli.main import main


def _extract_task_id(output):
    """Extract task ID from 'Created XX-N: ...' output."""
    for line in output.splitlines():
        if line.startswith("Created "):
            return line.split(":")[0].replace("Created ", "").strip()
        if "Registered project" in line:
            continue
    return None


# =============================================================================
# bloon add
# =============================================================================


class TestAddPositionalProject:
    def test_add_with_positional_project(self):
        """bloon add PROJECT 'title' creates task in that project."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            # Register the project first
            runner.invoke(main, ["add", "-p", "myproject", "Setup task", "--prefix", "my"])

            result = runner.invoke(
                main, ["add", "myproject", "Test task"]
            )
            assert result.exit_code == 0
            task_id = _extract_task_id(result.output)
            assert task_id is not None
            assert task_id.startswith("my-")

    def test_add_with_p_flag_still_works(self):
        """bloon add -p PROJECT 'title' still works."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(
                main, ["add", "-p", "myproject", "Test task", "--prefix", "my"]
            )
            assert result.exit_code == 0
            task_id = _extract_task_id(result.output)
            assert task_id is not None
            assert task_id.startswith("my-")

    def test_add_with_title_flag(self):
        """bloon add --title 'title' -p PROJECT works."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(
                main, ["add", "--title", "Test task", "-p", "myproject", "--prefix", "my"]
            )
            assert result.exit_code == 0
            task_id = _extract_task_id(result.output)
            assert task_id is not None

    def test_add_unknown_project_two_args_errors(self):
        """bloon add UNKNOWN 'title' gives helpful error."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(
                main, ["add", "nonexistent", "Test task"]
            )
            assert result.exit_code == 1
            assert "not a known project" in result.output

    def test_add_single_arg_is_title(self):
        """bloon add 'title' (single arg) treats it as title, not project."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            # Create project first so cwd auto-detection isn't needed
            result = runner.invoke(
                main, ["add", "-p", "myproject", "First task", "--prefix", "my"]
            )
            assert result.exit_code == 0

            # Now single arg with -p
            result = runner.invoke(
                main, ["add", "Second task", "-p", "myproject"]
            )
            assert result.exit_code == 0
            assert "Second task" in result.output

    def test_add_no_args_errors(self):
        """bloon add with no arguments gives helpful error."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["add"])
            assert result.exit_code == 1
            assert "No title provided" in result.output

    def test_add_positional_project_with_options(self):
        """bloon add PROJECT 'title' --priority p1 works."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            # Register project first
            runner.invoke(main, ["add", "-p", "myproject", "Setup task", "--prefix", "my"])

            result = runner.invoke(
                main, ["add", "myproject", "Urgent task", "--priority", "p1"]
            )
            assert result.exit_code == 0
            task_id = _extract_task_id(result.output)

            # Verify priority
            result = runner.invoke(main, ["show", task_id, "--json"])
            data = json.loads(result.output)
            assert data["priority"] == 1


# =============================================================================
# bloon list
# =============================================================================


class TestListPositionalProject:
    def test_list_with_positional_project(self):
        """bloon list PROJECT filters to that project."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            runner.invoke(main, ["add", "-p", "alpha", "Alpha task", "--prefix", "al"])
            runner.invoke(main, ["add", "-p", "beta", "Beta task", "--prefix", "be"])

            result = runner.invoke(main, ["list", "alpha", "--json"])
            assert result.exit_code == 0
            tasks = json.loads(result.output)
            assert len(tasks) == 1
            assert tasks[0]["project"] == "alpha"

    def test_list_p_flag_still_works(self):
        """bloon list -p PROJECT still works."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            runner.invoke(main, ["add", "-p", "alpha", "Alpha task", "--prefix", "al"])
            runner.invoke(main, ["add", "-p", "beta", "Beta task", "--prefix", "be"])

            result = runner.invoke(main, ["list", "-p", "alpha", "--json"])
            assert result.exit_code == 0
            tasks = json.loads(result.output)
            assert len(tasks) == 1
            assert tasks[0]["project"] == "alpha"

    def test_list_unknown_positional_ignored(self):
        """bloon list UNKNOWN falls through to cwd detection."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            runner.invoke(main, ["add", "-p", "alpha", "Alpha task", "--prefix", "al"])

            # Unknown project name as positional is silently ignored
            # (falls through to cwd auto-detect)
            result = runner.invoke(main, ["list", "nonexistent", "--global", "--json"])
            assert result.exit_code == 0


# =============================================================================
# bloon ready
# =============================================================================


class TestReadyPositionalProject:
    def test_ready_with_positional_project(self):
        """bloon ready PROJECT filters to that project."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            runner.invoke(main, ["add", "-p", "alpha", "Alpha task", "--prefix", "al"])
            runner.invoke(main, ["add", "-p", "beta", "Beta task", "--prefix", "be"])

            result = runner.invoke(main, ["ready", "alpha", "--json"])
            assert result.exit_code == 0
            tasks = json.loads(result.output)
            assert all(t["project"] == "alpha" for t in tasks)


# =============================================================================
# bloon blocked
# =============================================================================


class TestBlockedPositionalProject:
    def test_blocked_with_positional_project(self):
        """bloon blocked PROJECT filters to that project."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            runner.invoke(main, ["add", "-p", "alpha", "Alpha task", "--prefix", "al"])
            runner.invoke(main, ["add", "-p", "alpha", "Alpha task 2"])
            runner.invoke(main, ["block", "al-2", "--by", "al-1"])

            result = runner.invoke(main, ["blocked", "alpha", "--json"])
            assert result.exit_code == 0
            tasks = json.loads(result.output)
            assert len(tasks) >= 1
            assert all(t["project"] == "alpha" for t in tasks)


# =============================================================================
# bloon suggest
# =============================================================================


class TestSuggestPositionalProject:
    def test_suggest_with_positional_project(self):
        """bloon suggest PROJECT filters to that project."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            runner.invoke(main, ["add", "-p", "alpha", "Alpha task", "--prefix", "al"])
            runner.invoke(main, ["add", "-p", "beta", "Beta task", "--prefix", "be"])

            result = runner.invoke(main, ["suggest", "alpha", "--json"])
            assert result.exit_code == 0
            candidates = json.loads(result.output)
            # All candidates should be from alpha
            for c in candidates:
                assert c["project"] == "alpha"


# =============================================================================
# bloon audit
# =============================================================================


class TestAuditPositionalProject:
    def test_audit_with_positional_project(self):
        """bloon audit PROJECT works."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            runner.invoke(main, ["add", "-p", "alpha", "Alpha task", "--prefix", "al"])

            result = runner.invoke(main, ["audit", "alpha", "--json"])
            assert result.exit_code == 0 or result.exit_code == 1  # 1 if issues found
            data = json.loads(result.output)
            assert "issues" in data or "total_issues" in data


# =============================================================================
# bloon status
# =============================================================================


class TestStatusPositionalProject:
    def test_status_with_positional_project(self):
        """bloon status PROJECT filters to that project."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            runner.invoke(main, ["add", "-p", "alpha", "Alpha task", "--prefix", "al"])

            result = runner.invoke(main, ["status", "alpha", "--json"])
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data["filtered_project"] == "alpha"
