"""Tests for auto-advance focus when task marked done (bl-178, bl-207)."""

import json as json_module
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from click.testing import CliRunner

from bloon.cli.main import main
from bloon.db import (
    add_link,
    create_project,
    create_task,
    find_next_focus_task,
    get_connection,
    get_next_task_id,
    init_db,
    update_task,
)


def _create_task(conn, title, project, **kwargs):
    """Helper to create a task with auto-generated ID."""
    task_id = get_next_task_id(conn, project)
    create_task(conn, task_id, title, project, **kwargs)
    return task_id


class TestFindNextFocusTask:
    """Unit tests for find_next_focus_task()."""

    def test_find_next_focus_task_with_siblings(self):
        """When completing a task with siblings, should return next sibling."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            # Create project
            create_project(conn, "test", "te")
            conn.commit()

            # Create parent and children
            parent_id = _create_task(conn, "Parent task", "test")
            child1_id = _create_task(conn, "Child 1", "test", parent_id=parent_id)
            child2_id = _create_task(conn, "Child 2", "test", parent_id=parent_id)
            _create_task(conn, "Child 3", "test", parent_id=parent_id)
            conn.commit()

            # Complete child1 and check next focus
            update_task(conn, child1_id, status="done")
            conn.commit()

            next_task = find_next_focus_task(conn, child1_id)
            assert next_task == child2_id

    def test_find_next_focus_task_priority_order(self):
        """Should return highest priority (lowest number) sibling first."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            conn.commit()

            parent_id = _create_task(conn, "Parent", "test")
            # Create children with different priorities (lower = higher priority)
            _create_task(conn, "Low priority", "test", parent_id=parent_id, priority=3)
            _create_task(conn, "High priority", "test", parent_id=parent_id, priority=1)
            child_urgent = _create_task(conn, "Urgent", "test", parent_id=parent_id, priority=0)
            completed = _create_task(conn, "Completed", "test", parent_id=parent_id, priority=2)
            conn.commit()

            update_task(conn, completed, status="done")
            conn.commit()

            next_task = find_next_focus_task(conn, completed)
            # Should return the urgent task (priority 0)
            assert next_task == child_urgent

    def test_find_next_focus_task_skips_blocked(self):
        """Should skip siblings that are blocked by open tasks."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            conn.commit()

            parent_id = _create_task(conn, "Parent", "test")
            completed = _create_task(conn, "Completed", "test", parent_id=parent_id, priority=0)
            blocked_child = _create_task(
                conn, "Blocked child", "test", parent_id=parent_id, priority=1
            )
            unblocked_child = _create_task(
                conn, "Unblocked child", "test", parent_id=parent_id, priority=2
            )
            blocker = _create_task(conn, "Blocker task", "test")  # Another task that blocks
            conn.commit()

            # Create blocking relationship
            add_link(conn, blocker, "blocks", blocked_child)
            conn.commit()

            update_task(conn, completed, status="done")
            conn.commit()

            next_task = find_next_focus_task(conn, completed)
            # Should skip blocked_child (priority 1) and return unblocked_child (priority 2)
            assert next_task == unblocked_child

    def test_find_next_focus_task_skips_deferred(self):
        """Should skip siblings that are deferred to the future."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            conn.commit()

            parent_id = _create_task(conn, "Parent", "test")
            completed = _create_task(conn, "Completed", "test", parent_id=parent_id, priority=0)
            deferred_child = _create_task(conn, "Deferred", "test", parent_id=parent_id, priority=1)
            available_child = _create_task(
                conn, "Available", "test", parent_id=parent_id, priority=2
            )
            conn.commit()

            # Defer one child to future
            future_date = (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d")
            update_task(conn, deferred_child, defer=future_date)
            conn.commit()

            update_task(conn, completed, status="done")
            conn.commit()

            next_task = find_next_focus_task(conn, completed)
            # Should skip deferred_child and return available_child
            assert next_task == available_child

    def test_find_next_focus_task_traverses_to_parent(self):
        """When no siblings, should traverse up to parent's siblings."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            conn.commit()

            # Create two root tasks (siblings at root level)
            parent1 = _create_task(conn, "Parent 1", "test")
            parent2 = _create_task(conn, "Parent 2", "test")

            # Parent1 has one child (no siblings for this child)
            only_child = _create_task(conn, "Only child", "test", parent_id=parent1)
            conn.commit()

            update_task(conn, only_child, status="done")
            conn.commit()

            next_task = find_next_focus_task(conn, only_child)
            # Should traverse up and return parent2 (sibling of parent1)
            assert next_task == parent2

    def test_find_next_focus_task_returns_none_at_root(self):
        """When no siblings at root level, should return None."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            conn.commit()

            # Create single root task (no siblings)
            only_task = _create_task(conn, "Only task", "test")
            conn.commit()

            update_task(conn, only_task, status="done")
            conn.commit()

            next_task = find_next_focus_task(conn, only_task)
            assert next_task is None

    def test_find_next_focus_task_all_siblings_blocked(self):
        """When all siblings are blocked, should traverse up to parent's siblings."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            conn.commit()

            parent = _create_task(conn, "Parent", "test")
            completed = _create_task(conn, "Completed", "test", parent_id=parent)
            sibling1 = _create_task(conn, "Sibling 1", "test", parent_id=parent)
            sibling2 = _create_task(conn, "Sibling 2", "test", parent_id=parent)
            blocker = _create_task(
                conn, "Blocker", "test"
            )  # This is a root-level sibling of parent
            conn.commit()

            # Block all siblings of the completed task
            add_link(conn, blocker, "blocks", sibling1)
            add_link(conn, blocker, "blocks", sibling2)
            conn.commit()

            update_task(conn, completed, status="done")
            conn.commit()

            next_task = find_next_focus_task(conn, completed)
            # No unblocked siblings at child level, so it traverses up.
            # At root level, parent has a sibling (blocker), which is unblocked.
            assert next_task == blocker

    def test_find_next_focus_task_no_available_tasks(self):
        """When no unblocked tasks exist anywhere, should return None."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            conn.commit()

            # Create a single parent with a single child - no siblings anywhere
            parent = _create_task(conn, "Parent", "test")
            only_child = _create_task(conn, "Only child", "test", parent_id=parent)
            conn.commit()

            update_task(conn, only_child, status="done")
            conn.commit()

            next_task = find_next_focus_task(conn, only_child)
            # Only sibling at root level is parent, but we exclude it
            # because we traversed through it
            assert next_task is None

    def test_find_next_focus_task_nonexistent_task(self):
        """Should return None for nonexistent task."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            next_task = find_next_focus_task(conn, "nonexistent-1")
            assert next_task is None

    def test_find_next_focus_task_respects_project_boundary(self):
        """Should only consider siblings in the same project."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "proj1", "p1")
            create_project(conn, "proj2", "p2")
            conn.commit()

            # Create task in proj1 (no siblings in same project)
            task_proj1 = _create_task(conn, "Task in proj1", "proj1")
            # Create task in proj2 (different project)
            _create_task(conn, "Task in proj2", "proj2")
            conn.commit()

            update_task(conn, task_proj1, status="done")
            conn.commit()

            next_task = find_next_focus_task(conn, task_proj1)
            # Should not return task from different project
            assert next_task is None


class TestDoneAutoAdvanceFocus:
    """Integration tests for bloon done auto-advance focus."""

    def _set_focus(self, runner, task_id):
        """Helper to set focus on a task."""
        result = runner.invoke(main, ["focus", task_id])
        assert result.exit_code == 0, f"Failed to set focus: {result.output}"

    def _get_focus(self, tmpdir):
        """Read this isolated worktree's database focus."""
        from bloon.cli.common import focus_root
        from bloon.db import get_focus

        conn = get_connection(Path(tmpdir) / "bloon.db")
        try:
            row = get_focus(conn, focus_root(Path(tmpdir)))
            return row["task_id"] if row else None
        finally:
            conn.close()

    def test_done_depth1_presents_candidate(self):
        """Completing a depth-1 task with siblings presents a candidate but leaves focus unset."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            # Create project and tasks via CLI
            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            # Create parent with children (children are depth 1)
            result = runner.invoke(main, ["add", "Parent task", "-p", "test"])
            assert result.exit_code == 0
            parent_id = "te-1"

            result = runner.invoke(main, ["add", "Child 1", "-p", "test", "--parent", parent_id])
            assert result.exit_code == 0
            child1_id = "te-2"

            result = runner.invoke(main, ["add", "Child 2", "-p", "test", "--parent", parent_id])
            assert result.exit_code == 0
            child2_id = "te-3"

            # Focus on child1
            self._set_focus(runner, child1_id)
            assert self._get_focus(tmpdir) == child1_id

            # Complete child1 - depth 1 should present candidate, NOT auto-advance
            result = runner.invoke(main, ["done", child1_id])
            assert result.exit_code == 0
            assert "Next candidate" in result.output
            assert child2_id in result.output
            assert "Confirm with" in result.output

            # Focus should NOT be set (candidate presented, not auto-advanced)
            assert self._get_focus(tmpdir) is None

    def test_done_clears_focus_when_no_next(self):
        """When completing a focused depth-0 task, focus should clear."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            # Create project and single task
            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            result = runner.invoke(main, ["add", "Only task", "-p", "test"])
            assert result.exit_code == 0
            task_id = "te-1"

            # Focus on task
            self._set_focus(runner, task_id)
            assert self._get_focus(tmpdir) == task_id

            # Complete task (depth 0)
            result = runner.invoke(main, ["done", task_id])
            assert result.exit_code == 0
            assert "Top-level task completed" in result.output
            assert "suggest" in result.output

            # Verify focus is cleared
            assert self._get_focus(tmpdir) is None

    def test_done_no_change_when_not_focused(self):
        """When completing an unfocused task, no focus messages should appear."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            # Create project and task
            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            result = runner.invoke(main, ["add", "Test task", "-p", "test"])
            assert result.exit_code == 0
            task_id = "te-1"

            # Complete task without focus
            result = runner.invoke(main, ["done", task_id])
            assert result.exit_code == 0
            assert "Focus advanced" not in result.output
            assert "Focus cleared" not in result.output

    def test_done_json_output_depth1_candidate(self):
        """JSON output should include candidate info for depth-1 tasks."""
        import json as json_module

        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            # Create project and tasks
            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            result = runner.invoke(main, ["add", "Parent", "-p", "test"])
            assert result.exit_code == 0
            parent_id = "te-1"

            result = runner.invoke(main, ["add", "Child 1", "-p", "test", "--parent", parent_id])
            assert result.exit_code == 0
            child1_id = "te-2"

            result = runner.invoke(main, ["add", "Child 2", "-p", "test", "--parent", parent_id])
            assert result.exit_code == 0
            child2_id = "te-3"

            # Focus and complete with JSON output
            self._set_focus(runner, child1_id)
            result = runner.invoke(main, ["done", child1_id, "--json"])
            assert result.exit_code == 0

            output = json_module.loads(result.output)
            assert output.get("focus_action") == "confirm_before_advance"
            assert output.get("depth_class") == "subissue"
            assert output.get("candidate") == {
                "id": child2_id,
                "title": "Child 2",
                "source": "sibling",
            }

    def test_done_json_output_includes_focus_cleared(self):
        """JSON output should include focus_cleared and depth_class when focus clears."""
        import json as json_module

        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            # Create project and single task (depth 0)
            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            result = runner.invoke(main, ["add", "Only task", "-p", "test"])
            assert result.exit_code == 0
            task_id = "te-1"

            # Focus and complete with JSON output
            self._set_focus(runner, task_id)
            result = runner.invoke(main, ["done", task_id, "--json"])
            assert result.exit_code == 0

            output = json_module.loads(result.output)
            assert output.get("focus_cleared") is True
            assert output.get("depth_class") == "top_level"

    def test_done_json_output_no_focus_change_when_not_focused(self):
        """JSON output should not include focus fields when task was not focused."""
        import json as json_module

        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            # Create project and task
            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            result = runner.invoke(main, ["add", "Test task", "-p", "test"])
            assert result.exit_code == 0
            task_id = "te-1"

            # Complete without focus
            result = runner.invoke(main, ["done", task_id, "--json"])
            assert result.exit_code == 0

            output = json_module.loads(result.output)
            assert "focus_advanced_to" not in output
            assert "focus_cleared" not in output

    def test_done_top_level_clears_focus_no_advance(self):
        """Completing a top-level task (no parent) should clear focus, not advance."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            # Two top-level sibling tasks
            result = runner.invoke(main, ["add", "Task A", "-p", "test"])
            assert result.exit_code == 0

            result = runner.invoke(main, ["add", "Task B", "-p", "test"])
            assert result.exit_code == 0

            # Focus on task A
            self._set_focus(runner, "te-1")
            assert self._get_focus(tmpdir) == "te-1"

            # Complete task A - should NOT advance to task B (depth 0 always clears)
            result = runner.invoke(main, ["done", "te-1"])
            assert result.exit_code == 0
            assert "Top-level task completed" in result.output
            assert "Focus advanced" not in result.output
            assert self._get_focus(tmpdir) is None

    def test_done_non_leaf_depth1_clears_focus(self):
        """Completing a non-leaf depth-1 task should clear focus (no candidate found)."""
        import json as json_module

        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            # Create parent A with children, and sibling parent B
            result = runner.invoke(main, ["add", "Epic", "-p", "test"])
            assert result.exit_code == 0

            result = runner.invoke(main, ["add", "Meaty A", "-p", "test", "--parent", "te-1"])
            assert result.exit_code == 0

            result = runner.invoke(main, ["add", "Meaty B", "-p", "test", "--parent", "te-1"])
            assert result.exit_code == 0

            # Give Meaty A a subtask (making it non-leaf)
            result = runner.invoke(main, ["add", "Step A1", "-p", "test", "--parent", "te-2"])
            assert result.exit_code == 0

            # Focus on Meaty A (non-leaf depth-1, has subtask)
            self._set_focus(runner, "te-2")
            assert self._get_focus(tmpdir) == "te-2"

            # Complete Meaty A - depth 1, non-leaf: no sibling candidate found
            result = runner.invoke(main, ["done", "te-2", "--json"])
            assert result.exit_code == 0

            output = json_module.loads(result.output)
            assert output.get("focus_cleared") is True
            assert output.get("suggest_next") is True
            assert output.get("depth_class") == "subissue"
            assert "focus_advanced_to" not in output
            assert self._get_focus(tmpdir) is None

    def test_done_leaf_no_traverse_up(self):
        """Completing last leaf under a parent should NOT traverse up to uncle tasks."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            # Epic -> Meaty A (with step), Meaty B
            result = runner.invoke(main, ["add", "Epic", "-p", "test"])
            assert result.exit_code == 0

            result = runner.invoke(main, ["add", "Meaty A", "-p", "test", "--parent", "te-1"])
            assert result.exit_code == 0

            result = runner.invoke(main, ["add", "Meaty B", "-p", "test", "--parent", "te-1"])
            assert result.exit_code == 0

            result = runner.invoke(main, ["add", "Step A1", "-p", "test", "--parent", "te-2"])
            assert result.exit_code == 0

            # Focus on Step A1 (leaf, only child of Meaty A)
            self._set_focus(runner, "te-4")
            assert self._get_focus(tmpdir) == "te-4"

            # Complete Step A1 - no sibling leaves, should NOT traverse up to Meaty B
            result = runner.invoke(main, ["done", "te-4"])
            assert result.exit_code == 0
            assert "Focus cleared" in result.output
            assert "Focus advanced" not in result.output
            assert self._get_focus(tmpdir) is None


class TestQueueAuthoritativeFocusAdvance:
    """Tests for queue-authoritative focus advancement (bl-207).

    When a completed task is in the queue, focus should advance to the next
    queue item, not the next sibling. Queue is authoritative over sibling logic.
    """

    def _set_focus(self, runner, task_id):
        """Helper to set focus on a task."""
        result = runner.invoke(main, ["focus", task_id])
        assert result.exit_code == 0, f"Failed to set focus: {result.output}"

    def _get_focus(self, tmpdir):
        """Read this isolated worktree's database focus."""
        from bloon.cli.common import focus_root
        from bloon.db import get_focus

        conn = get_connection(Path(tmpdir) / "bloon.db")
        try:
            row = get_focus(conn, focus_root(Path(tmpdir)))
            return row["task_id"] if row else None
        finally:
            conn.close()

    def test_done_queued_depth0_clears_focus(self):
        """When completing a depth-0 queued task, focus clears (depth 0 always clears)."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            # Create 3 independent tasks (no parent, depth 0)
            for title in ["Task A", "Task B", "Task C"]:
                result = runner.invoke(main, ["add", title, "-p", "test"])
                assert result.exit_code == 0

            # Add all to queue: te-1, te-2, te-3
            for tid in ["te-1", "te-2", "te-3"]:
                result = runner.invoke(main, ["queue", "add", tid])
                assert result.exit_code == 0

            # Focus on te-1
            self._set_focus(runner, "te-1")
            assert self._get_focus(tmpdir) == "te-1"

            # Complete te-1 - depth 0 always clears, even with queue items
            result = runner.invoke(main, ["done", "te-1"])
            assert result.exit_code == 0
            assert "Top-level task completed" in result.output
            assert "Focus advanced" not in result.output
            assert self._get_focus(tmpdir) is None

    def test_done_queued_depth0_json_clears(self):
        """JSON output should show focus_cleared for depth-0 queued task completion."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            for title in ["Task A", "Task B"]:
                result = runner.invoke(main, ["add", title, "-p", "test"])
                assert result.exit_code == 0

            runner.invoke(main, ["queue", "add", "te-1"])
            runner.invoke(main, ["queue", "add", "te-2"])

            self._set_focus(runner, "te-1")

            result = runner.invoke(main, ["done", "te-1", "--json"])
            assert result.exit_code == 0

            output = json_module.loads(result.output)
            assert output.get("focus_cleared") is True
            assert output.get("suggest_next") is True
            assert output.get("depth_class") == "top_level"

    def test_done_queued_task_removes_from_queue(self):
        """Completing a queued task should remove it from the queue."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            for title in ["Task A", "Task B"]:
                result = runner.invoke(main, ["add", title, "-p", "test"])
                assert result.exit_code == 0

            runner.invoke(main, ["queue", "add", "te-1"])
            runner.invoke(main, ["queue", "add", "te-2"])

            self._set_focus(runner, "te-1")

            # Complete te-1
            result = runner.invoke(main, ["done", "te-1"])
            assert result.exit_code == 0

            # Verify te-1 is no longer in the queue
            result = runner.invoke(main, ["queue", "list", "--json"])
            import json

            items = json.loads(result.output)
            task_ids = [i["task_id"] for i in items]
            assert "te-1" not in task_ids
            assert "te-2" in task_ids

    def test_done_queued_depth1_presents_queue_candidate(self):
        """Depth-1 task with queue items should present queue candidate, not auto-advance.

        When a depth-1 subtask is completed and has queue items, the queue
        candidate should be presented but NOT auto-set.
        """
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            # Create parent with siblings (depth 1 children)
            result = runner.invoke(main, ["add", "Parent", "-p", "test"])
            assert result.exit_code == 0
            result = runner.invoke(main, ["add", "Child A", "-p", "test", "--parent", "te-1"])
            assert result.exit_code == 0
            result = runner.invoke(main, ["add", "Child B", "-p", "test", "--parent", "te-1"])
            assert result.exit_code == 0
            # Create an unrelated task
            result = runner.invoke(main, ["add", "Unrelated task", "-p", "test"])
            assert result.exit_code == 0

            # Queue: te-2 (Child A), then te-4 (Unrelated)
            runner.invoke(main, ["queue", "add", "te-2"])
            runner.invoke(main, ["queue", "add", "te-4"])

            self._set_focus(runner, "te-2")

            # Complete te-2 - depth 1, should present candidate not auto-advance
            result = runner.invoke(main, ["done", "te-2"])
            assert result.exit_code == 0
            assert "Next candidate" in result.output
            assert "te-4" in result.output
            assert "(queue)" in result.output
            # Focus should NOT be auto-set
            assert self._get_focus(tmpdir) is None

    def test_done_depth1_non_queued_presents_sibling_candidate(self):
        """Depth-1 task with sibling should present candidate, not auto-advance."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            result = runner.invoke(main, ["add", "Parent", "-p", "test"])
            assert result.exit_code == 0
            result = runner.invoke(main, ["add", "Child A", "-p", "test", "--parent", "te-1"])
            assert result.exit_code == 0
            result = runner.invoke(main, ["add", "Child B", "-p", "test", "--parent", "te-1"])
            assert result.exit_code == 0

            # No queue involved
            self._set_focus(runner, "te-2")

            result = runner.invoke(main, ["done", "te-2"])
            assert result.exit_code == 0
            # Should present candidate, NOT auto-advance
            assert "Next candidate" in result.output
            assert "te-3" in result.output
            assert "Confirm with" in result.output
            assert self._get_focus(tmpdir) is None

    def test_done_last_queued_depth0_clears_focus(self):
        """When completing the last depth-0 task in the queue, focus should clear."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            result = runner.invoke(main, ["add", "Only queued task", "-p", "test"])
            assert result.exit_code == 0

            runner.invoke(main, ["queue", "add", "te-1"])
            self._set_focus(runner, "te-1")

            result = runner.invoke(main, ["done", "te-1"])
            assert result.exit_code == 0
            assert "Top-level task completed" in result.output
            assert self._get_focus(tmpdir) is None

    def test_done_depth0_queued_clears_even_with_remaining_items(self):
        """Completing depth-0 queued task clears focus even when queue has remaining items."""
        runner = CliRunner()
        with runner.isolated_filesystem() as tmpdir:
            db_path = Path(tmpdir) / "bloon.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
            assert result.exit_code == 0

            for title in ["Task A", "Task B", "Task C"]:
                result = runner.invoke(main, ["add", title, "-p", "test"])
                assert result.exit_code == 0

            runner.invoke(main, ["queue", "add", "te-1"])
            runner.invoke(main, ["queue", "add", "te-2"])
            runner.invoke(main, ["queue", "add", "te-3"])

            # Focus and complete te-1 (depth 0)
            self._set_focus(runner, "te-1")
            result = runner.invoke(main, ["done", "te-1"])
            assert result.exit_code == 0

            # Depth 0 always clears, even with queue items
            assert "Top-level task completed" in result.output
            assert self._get_focus(tmpdir) is None
