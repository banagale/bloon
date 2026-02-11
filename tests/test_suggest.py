"""Tests for bloon suggest command."""

import json
import tempfile
from pathlib import Path

from click.testing import CliRunner

from bloon.cli.main import main


def _extract_task_id(output):
    """Extract task ID from CLI output (handles 'Registered project' messages)."""
    for line in output.strip().splitlines():
        if line.startswith("Created "):
            # "Created te-1: Task title"
            return line.split(":")[0].replace("Created ", "").strip()
    return None


class TestSuggest:
    """Tests for the suggest command."""

    def test_suggest_empty(self):
        """Suggest with no tasks returns empty."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            result = runner.invoke(main, ["suggest", "-p", "test"])
            assert result.exit_code == 0
            assert "No task candidates" in result.output

    def test_suggest_returns_ready_tasks_by_priority(self):
        """Suggest returns ready tasks ordered by priority."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            runner.invoke(main, ["add", "Low priority", "-p", "test", "--priority", "3"])
            runner.invoke(main, ["add", "High priority", "-p", "test", "--priority", "1"])
            runner.invoke(main, ["add", "Critical", "-p", "test", "--priority", "0"])

            result = runner.invoke(main, ["suggest", "-p", "test", "--json"])
            assert result.exit_code == 0

            output = json.loads(result.output)
            assert len(output) == 3
            assert output[0]["priority"] == 0
            assert output[0]["reason"] == "critical priority (P0)"
            assert output[1]["priority"] == 1
            assert output[1]["reason"] == "high priority (P1)"

    def test_suggest_queue_items_first(self):
        """Queue items should appear before ready tasks regardless of priority."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            runner.invoke(main, ["add", "P0 task", "-p", "test", "--priority", "0"])
            runner.invoke(main, ["add", "Queued task", "-p", "test", "--priority", "2"])

            # Add te-2 to queue
            result = runner.invoke(main, ["queue", "add", "te-2"])
            assert result.exit_code == 0

            result = runner.invoke(main, ["suggest", "-p", "test", "--json"])
            assert result.exit_code == 0

            output = json.loads(result.output)
            # te-2 (queued) should be first despite lower priority
            assert output[0]["id"] == "te-2"
            assert "queue" in output[0]["reason"]
            # te-1 (P0) should be second
            assert output[1]["id"] == "te-1"

    def test_suggest_respects_limit(self):
        """Suggest should respect --limit."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            for i in range(10):
                runner.invoke(main, ["add", f"Task {i}", "-p", "test"])

            result = runner.invoke(main, ["suggest", "-p", "test", "--limit", "3", "--json"])
            assert result.exit_code == 0

            output = json.loads(result.output)
            assert len(output) == 3

    def test_suggest_json_includes_reason(self):
        """JSON output should include reason field for each candidate."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            runner.invoke(main, ["add", "A task", "-p", "test", "--priority", "1"])

            result = runner.invoke(main, ["suggest", "-p", "test", "--json"])
            assert result.exit_code == 0

            output = json.loads(result.output)
            assert len(output) >= 1
            assert "reason" in output[0]

    def test_suggest_project_scoping(self):
        """Suggest should scope to project when specified."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            runner.invoke(main, ["project", "add", "proj1", "--prefix", "p1"])
            runner.invoke(main, ["project", "add", "proj2", "--prefix", "p2"])
            runner.invoke(main, ["add", "Proj1 task", "-p", "proj1"])
            runner.invoke(main, ["add", "Proj2 task", "-p", "proj2"])

            result = runner.invoke(main, ["suggest", "-p", "proj1", "--json"])
            assert result.exit_code == 0

            output = json.loads(result.output)
            assert all(t["project"] == "proj1" for t in output)

    def test_suggest_alias_next(self):
        """'bloon next' should work as alias for 'bloon suggest'."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            runner.invoke(main, ["add", "A task", "-p", "test"])

            result = runner.invoke(main, ["next", "-p", "test", "--json"])
            assert result.exit_code == 0

            output = json.loads(result.output)
            assert len(output) >= 1

    def test_suggest_skips_closed_tasks(self):
        """Suggest should not include closed/done tasks."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            runner.invoke(main, ["add", "Done task", "-p", "test"])
            runner.invoke(main, ["add", "Open task", "-p", "test"])

            # Close first task
            runner.invoke(main, ["done", "te-1"])

            result = runner.invoke(main, ["suggest", "-p", "test", "--json"])
            assert result.exit_code == 0

            output = json.loads(result.output)
            assert len(output) == 1
            assert output[0]["id"] == "te-2"
