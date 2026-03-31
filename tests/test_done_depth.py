"""Tests for hierarchy-aware focus transitions in bloon done command (bl-331)."""

import json
import tempfile
from pathlib import Path

from click.testing import CliRunner

from bloon.cli.main import main
from bloon.db import (
    create_project,
    create_task,
    get_connection,
    get_next_task_id,
    get_task_depth,
    init_db,
)


def _create_task(conn, title, project, **kwargs):
    """Helper to create a task with auto-generated ID."""
    task_id = get_next_task_id(conn, project)
    create_task(conn, task_id, title, project, **kwargs)
    return task_id


# =============================================================================
# Unit tests for get_task_depth()
# =============================================================================


class TestGetTaskDepth:
    """Unit tests for the get_task_depth() function."""

    def test_depth_0_no_parent(self):
        """Task with no parent returns depth 0."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            task_id = _create_task(conn, "Top-level task", "test")
            conn.commit()

            assert get_task_depth(conn, task_id) == 0

    def test_depth_1_one_parent(self):
        """Task with one parent returns depth 1."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            parent_id = _create_task(conn, "Parent", "test")
            child_id = _create_task(conn, "Child", "test", parent_id=parent_id)
            conn.commit()

            assert get_task_depth(conn, child_id) == 1

    def test_depth_2_grandparent(self):
        """Task with grandparent returns depth 2."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            grandparent = _create_task(conn, "Grandparent", "test")
            parent = _create_task(conn, "Parent", "test", parent_id=grandparent)
            child = _create_task(conn, "Child", "test", parent_id=parent)
            conn.commit()

            assert get_task_depth(conn, child) == 2

    def test_depth_3_great_grandparent(self):
        """Task with great-grandparent returns depth 3."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            ggp = _create_task(conn, "Great-grandparent", "test")
            gp = _create_task(conn, "Grandparent", "test", parent_id=ggp)
            parent = _create_task(conn, "Parent", "test", parent_id=gp)
            child = _create_task(conn, "Child", "test", parent_id=parent)
            conn.commit()

            assert get_task_depth(conn, child) == 3

    def test_handles_missing_task(self):
        """Missing task returns depth 0."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            assert get_task_depth(conn, "nonexistent-99") == 0

    def test_handles_circular_parent_chain(self):
        """Circular parent_id chain does not infinite loop."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            # Create two tasks
            task_a = _create_task(conn, "Task A", "test")
            task_b = _create_task(conn, "Task B", "test", parent_id=task_a)
            conn.commit()

            # Create circular reference (normally shouldn't happen, but protect)
            conn.execute(
                "UPDATE tasks SET parent_id = ? WHERE id = ?",
                (task_b, task_a),
            )
            conn.commit()

            # Should not infinite loop, returns some depth
            depth = get_task_depth(conn, task_a)
            assert isinstance(depth, int)
            assert depth >= 0


# =============================================================================
# Integration tests for depth-aware done command
# =============================================================================


class TestDoneDepthAware:
    """Integration tests for hierarchy-aware focus transitions in bloon done."""

    def _set_focus(self, runner, task_id):
        """Helper to set focus on a task."""
        result = runner.invoke(main, ["focus", task_id])
        assert result.exit_code == 0, f"Failed to set focus: {result.output}"

    def _get_focus(self, tmpdir):
        """Helper to read current focus from file."""
        focus_file = Path(tmpdir) / ".claude" / "current-task"
        if focus_file.exists():
            return focus_file.read_text().strip()
        return None

    def test_depth2_auto_advances_with_sibling(self):
        """Depth-2 task (leaf execution step) auto-advances to sibling."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(
                main, ["project", "add", "test", "--prefix", "te"]
            )
            assert result.exit_code == 0

            # Epic (te-1) -> Subissue (te-2) -> Step A (te-3), Step B (te-4)
            runner.invoke(main, ["add", "Epic", "-p", "test"])
            runner.invoke(
                main, ["add", "Subissue", "-p", "test", "--parent", "te-1"]
            )
            runner.invoke(
                main, ["add", "Step A", "-p", "test", "--parent", "te-2"]
            )
            runner.invoke(
                main, ["add", "Step B", "-p", "test", "--parent", "te-2"]
            )

            # Focus on Step A (depth 2)
            self._set_focus(runner, "te-3")
            assert self._get_focus(tmpdir) == "te-3"

            # Complete Step A - should auto-advance to Step B (same behavior as before)
            result = runner.invoke(main, ["done", "te-3"])
            assert result.exit_code == 0
            assert "Focus advanced to te-4" in result.output
            assert "(sibling)" in result.output
            assert self._get_focus(tmpdir) == "te-4"

    def test_depth2_auto_advances_with_queue(self):
        """Depth-2 task auto-advances to queue next item."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(
                main, ["project", "add", "test", "--prefix", "te"]
            )
            assert result.exit_code == 0

            # Epic (te-1) -> Subissue (te-2) -> Step A (te-3), Step B (te-4)
            runner.invoke(main, ["add", "Epic", "-p", "test"])
            runner.invoke(
                main, ["add", "Subissue", "-p", "test", "--parent", "te-1"]
            )
            runner.invoke(
                main, ["add", "Step A", "-p", "test", "--parent", "te-2"]
            )
            runner.invoke(
                main, ["add", "Step B", "-p", "test", "--parent", "te-2"]
            )
            # Unrelated task for queue
            runner.invoke(main, ["add", "Queue target", "-p", "test"])

            # Queue: te-3, then te-5
            runner.invoke(main, ["queue", "add", "te-3"])
            runner.invoke(main, ["queue", "add", "te-5"])

            self._set_focus(runner, "te-3")

            # Complete Step A (depth 2) - queue has te-5
            result = runner.invoke(main, ["done", "te-3"])
            assert result.exit_code == 0
            assert "Focus advanced to te-5" in result.output
            assert "(queue)" in result.output
            assert self._get_focus(tmpdir) == "te-5"

    def test_depth2_json_includes_depth_class(self):
        """Depth-2 task JSON output includes depth_class: leaf."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(
                main, ["project", "add", "test", "--prefix", "te"]
            )
            assert result.exit_code == 0

            # Epic (te-1) -> Subissue (te-2) -> Step A (te-3), Step B (te-4)
            runner.invoke(main, ["add", "Epic", "-p", "test"])
            runner.invoke(
                main, ["add", "Subissue", "-p", "test", "--parent", "te-1"]
            )
            runner.invoke(
                main, ["add", "Step A", "-p", "test", "--parent", "te-2"]
            )
            runner.invoke(
                main, ["add", "Step B", "-p", "test", "--parent", "te-2"]
            )

            self._set_focus(runner, "te-3")

            result = runner.invoke(main, ["done", "te-3", "--json"])
            assert result.exit_code == 0

            output = json.loads(result.output)
            assert output.get("focus_advanced_to") == "te-4"
            assert output.get("focus_source") == "sibling"
            assert output.get("depth_class") == "leaf"

    def test_depth1_presents_candidate_not_auto_advance(self):
        """Depth-1 task presents candidate but does NOT auto-advance."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(
                main, ["project", "add", "test", "--prefix", "te"]
            )
            assert result.exit_code == 0

            # Epic (te-1) -> Subissue A (te-2), Subissue B (te-3)
            runner.invoke(main, ["add", "Epic", "-p", "test"])
            runner.invoke(
                main, ["add", "Subissue A", "-p", "test", "--parent", "te-1"]
            )
            runner.invoke(
                main, ["add", "Subissue B", "-p", "test", "--parent", "te-1"]
            )

            self._set_focus(runner, "te-2")

            result = runner.invoke(main, ["done", "te-2"])
            assert result.exit_code == 0
            assert "Next candidate" in result.output
            assert "te-3" in result.output
            assert "Confirm with" in result.output
            assert "Focus advanced" not in result.output

            # Focus should NOT be set
            assert self._get_focus(tmpdir) is None

    def test_depth1_json_candidate(self):
        """Depth-1 JSON output includes candidate info."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(
                main, ["project", "add", "test", "--prefix", "te"]
            )
            assert result.exit_code == 0

            # Epic (te-1) -> Subissue A (te-2), Subissue B (te-3)
            runner.invoke(main, ["add", "Epic", "-p", "test"])
            runner.invoke(
                main, ["add", "Subissue A", "-p", "test", "--parent", "te-1"]
            )
            runner.invoke(
                main, ["add", "Subissue B", "-p", "test", "--parent", "te-1"]
            )

            self._set_focus(runner, "te-2")

            result = runner.invoke(main, ["done", "te-2", "--json"])
            assert result.exit_code == 0

            output = json.loads(result.output)
            assert output.get("focus_action") == "confirm_before_advance"
            assert output.get("depth_class") == "subissue"
            assert output.get("candidate") == {
                "id": "te-3",
                "title": "Subissue B",
                "source": "sibling",
            }
            # Should NOT have focus_advanced_to
            assert "focus_advanced_to" not in output

    def test_depth1_no_candidate_clears(self):
        """Depth-1 task with no candidate clears focus."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(
                main, ["project", "add", "test", "--prefix", "te"]
            )
            assert result.exit_code == 0

            # Epic (te-1) -> Only subissue (te-2)
            runner.invoke(main, ["add", "Epic", "-p", "test"])
            runner.invoke(
                main,
                ["add", "Only subissue", "-p", "test", "--parent", "te-1"],
            )

            self._set_focus(runner, "te-2")

            result = runner.invoke(main, ["done", "te-2"])
            assert result.exit_code == 0
            assert "Subissue completed" in result.output
            assert "suggest" in result.output
            assert self._get_focus(tmpdir) is None

    def test_depth0_always_clears(self):
        """Depth-0 (top-level) task always clears focus."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(
                main, ["project", "add", "test", "--prefix", "te"]
            )
            assert result.exit_code == 0

            runner.invoke(main, ["add", "Top-level task", "-p", "test"])

            self._set_focus(runner, "te-1")

            result = runner.invoke(main, ["done", "te-1"])
            assert result.exit_code == 0
            assert "Top-level task completed" in result.output
            assert "suggest" in result.output
            assert self._get_focus(tmpdir) is None

    def test_depth0_json_output(self):
        """Depth-0 JSON output includes depth_class: top_level."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(
                main, ["project", "add", "test", "--prefix", "te"]
            )
            assert result.exit_code == 0

            runner.invoke(main, ["add", "Top-level task", "-p", "test"])

            self._set_focus(runner, "te-1")

            result = runner.invoke(main, ["done", "te-1", "--json"])
            assert result.exit_code == 0

            output = json.loads(result.output)
            assert output.get("focus_cleared") is True
            assert output.get("suggest_next") is True
            assert output.get("depth_class") == "top_level"

    def test_depth0_with_queue_still_clears(self):
        """Depth-0 task clears focus even when queue has items."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(
                main, ["project", "add", "test", "--prefix", "te"]
            )
            assert result.exit_code == 0

            runner.invoke(main, ["add", "Task A", "-p", "test"])
            runner.invoke(main, ["add", "Task B", "-p", "test"])

            runner.invoke(main, ["queue", "add", "te-1"])
            runner.invoke(main, ["queue", "add", "te-2"])

            self._set_focus(runner, "te-1")

            result = runner.invoke(main, ["done", "te-1", "--json"])
            assert result.exit_code == 0

            output = json.loads(result.output)
            assert output.get("focus_cleared") is True
            assert output.get("depth_class") == "top_level"
            assert "focus_advanced_to" not in output

    def test_depth2_clears_when_no_candidate(self):
        """Depth-2 task with no sibling and no queue clears focus."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(
                main, ["project", "add", "test", "--prefix", "te"]
            )
            assert result.exit_code == 0

            # Epic (te-1) -> Subissue (te-2) -> Only step (te-3)
            runner.invoke(main, ["add", "Epic", "-p", "test"])
            runner.invoke(
                main, ["add", "Subissue", "-p", "test", "--parent", "te-1"]
            )
            runner.invoke(
                main, ["add", "Only step", "-p", "test", "--parent", "te-2"]
            )

            self._set_focus(runner, "te-3")

            result = runner.invoke(main, ["done", "te-3"])
            assert result.exit_code == 0
            # No sibling, no queue - clears focus
            assert "Focus cleared" in result.output
            assert self._get_focus(tmpdir) is None

    def test_not_focused_task_no_depth_logic(self):
        """Completing a non-focused task triggers no focus transition at all."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(
                main, ["project", "add", "test", "--prefix", "te"]
            )
            assert result.exit_code == 0

            runner.invoke(main, ["add", "Task A", "-p", "test"])
            runner.invoke(main, ["add", "Task B", "-p", "test"])

            # Focus on B, complete A (not focused)
            self._set_focus(runner, "te-2")

            result = runner.invoke(main, ["done", "te-1"])
            assert result.exit_code == 0
            assert "Focus advanced" not in result.output
            assert "Focus cleared" not in result.output
            assert "Top-level" not in result.output
            assert "candidate" not in result.output.lower()

            # Focus should still be on te-2
            assert self._get_focus(tmpdir) == "te-2"
