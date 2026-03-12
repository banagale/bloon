"""Tests for work queue functionality."""

import json
import tempfile
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.db import (
    get_connection,
    init_db,
    create_project,
    create_task,
    update_task,
    queue_add,
    queue_remove,
    queue_list,
    queue_next,
    queue_clear,
    queue_count,
    queue_reorder,
    queue_set,
)


def _extract_task_id(output: str) -> str:
    """Extract task ID from CLI output."""
    for line in output.split("\n"):
        if line.startswith("Created") or "Created" in line:
            # Look for pattern like "bl-1" or "te-1"
            import re
            match = re.search(r"\b([a-z]{2,4}-\d+)\b", line)
            if match:
                return match.group(1)
    return ""


class TestQueueDB:
    """Test queue database operations."""

    def test_queue_add_basic(self):
        """Test adding a task to the queue."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            # Create project and task
            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Test task", "test")

            # Add to queue
            position = queue_add(conn, "te-1")
            assert position == 0

            # Verify in queue
            items = queue_list(conn)
            assert len(items) == 1
            assert items[0]["task_id"] == "te-1"

    def test_queue_add_top(self):
        """Test adding a task at the front of the queue."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Task 1", "test")
            create_task(conn, "te-2", "Task 2", "test")

            queue_add(conn, "te-1")
            queue_add(conn, "te-2", top=True)

            items = queue_list(conn)
            assert items[0]["task_id"] == "te-2"
            assert items[1]["task_id"] == "te-1"

    def test_queue_add_duplicate_fails(self):
        """Test that adding duplicate task fails."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Test task", "test")

            queue_add(conn, "te-1")
            with pytest.raises(ValueError, match="already in the queue"):
                queue_add(conn, "te-1")

    def test_queue_add_nonexistent_fails(self):
        """Test that adding nonexistent task fails."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            with pytest.raises(ValueError, match="not found"):
                queue_add(conn, "te-999")

    def test_queue_remove(self):
        """Test removing a task from the queue."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Task 1", "test")
            create_task(conn, "te-2", "Task 2", "test")
            create_task(conn, "te-3", "Task 3", "test")

            queue_add(conn, "te-1")
            queue_add(conn, "te-2")
            queue_add(conn, "te-3")

            # Remove middle item
            removed = queue_remove(conn, "te-2")
            assert removed is True

            # Verify positions reordered
            items = queue_list(conn)
            assert len(items) == 2
            assert items[0]["task_id"] == "te-1"
            assert items[0]["position"] == 0
            assert items[1]["task_id"] == "te-3"
            assert items[1]["position"] == 1

    def test_queue_remove_not_in_queue(self):
        """Test removing a task not in the queue."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Test task", "test")

            removed = queue_remove(conn, "te-1")
            assert removed is False

    def test_queue_next_empty(self):
        """Test getting next from empty queue."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            task = queue_next(conn)
            assert task is None

    def test_queue_next_basic(self):
        """Test getting next task from queue."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Task 1", "test")
            queue_add(conn, "te-1")

            task = queue_next(conn)
            assert task is not None
            assert task["id"] == "te-1"

    def test_queue_next_with_subtasks(self):
        """Test that next returns first subtask for umbrella tasks."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Umbrella", "test")
            create_task(conn, "te-2", "Subtask 1", "test", parent_id="te-1", priority=2)
            create_task(conn, "te-3", "Subtask 2", "test", parent_id="te-1", priority=1)

            queue_add(conn, "te-1")

            # Should return te-3 (higher priority subtask)
            task = queue_next(conn)
            assert task is not None
            assert task["id"] == "te-3"

    def test_queue_clear(self):
        """Test clearing the queue."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Task 1", "test")
            create_task(conn, "te-2", "Task 2", "test")

            queue_add(conn, "te-1")
            queue_add(conn, "te-2")

            cleared = queue_clear(conn)
            assert cleared == 2
            assert queue_count(conn) == 0

    def test_queue_reorder_move_up(self):
        """Test reordering a task to an earlier position."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Task 1", "test")
            create_task(conn, "te-2", "Task 2", "test")
            create_task(conn, "te-3", "Task 3", "test")

            queue_add(conn, "te-1")  # pos 0
            queue_add(conn, "te-2")  # pos 1
            queue_add(conn, "te-3")  # pos 2

            # Move te-3 to position 0
            result = queue_reorder(conn, "te-3", 0)
            assert result is True

            items = queue_list(conn)
            assert items[0]["task_id"] == "te-3"
            assert items[1]["task_id"] == "te-1"
            assert items[2]["task_id"] == "te-2"

    def test_queue_reorder_move_down(self):
        """Test reordering a task to a later position."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Task 1", "test")
            create_task(conn, "te-2", "Task 2", "test")
            create_task(conn, "te-3", "Task 3", "test")

            queue_add(conn, "te-1")  # pos 0
            queue_add(conn, "te-2")  # pos 1
            queue_add(conn, "te-3")  # pos 2

            # Move te-1 to position 2
            result = queue_reorder(conn, "te-1", 2)
            assert result is True

            items = queue_list(conn)
            assert items[0]["task_id"] == "te-2"
            assert items[1]["task_id"] == "te-3"
            assert items[2]["task_id"] == "te-1"

    def test_queue_reorder_same_position(self):
        """Test reordering to same position is no-op."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Task 1", "test")

            queue_add(conn, "te-1")

            result = queue_reorder(conn, "te-1", 0)
            assert result is True

    def test_queue_reorder_not_in_queue(self):
        """Test reordering a task not in queue returns False."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Task 1", "test")

            result = queue_reorder(conn, "te-1", 0)
            assert result is False

    def test_queue_reorder_negative_position_raises(self):
        """Test that negative position raises ValueError."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Task 1", "test")

            queue_add(conn, "te-1")

            with pytest.raises(ValueError, match="must be non-negative"):
                queue_reorder(conn, "te-1", -1)

    def test_queue_reorder_beyond_end_clamps(self):
        """Test that position beyond queue end is clamped."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Task 1", "test")
            create_task(conn, "te-2", "Task 2", "test")

            queue_add(conn, "te-1")  # pos 0
            queue_add(conn, "te-2")  # pos 1

            # Move te-1 to position 100 (should clamp to 1)
            result = queue_reorder(conn, "te-1", 100)
            assert result is True

            items = queue_list(conn)
            assert items[0]["task_id"] == "te-2"
            assert items[0]["position"] == 0
            assert items[1]["task_id"] == "te-1"
            assert items[1]["position"] == 1

    def test_queue_next_skips_closed_tasks(self):
        """Test that queue_next skips closed tasks."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Task 1", "test")
            create_task(conn, "te-2", "Task 2", "test")
            create_task(conn, "te-3", "Task 3", "test")

            queue_add(conn, "te-1")  # pos 0
            queue_add(conn, "te-2")  # pos 1
            queue_add(conn, "te-3")  # pos 2

            # Close the first task
            update_task(conn, "te-1", status="done")

            # queue_next should return te-2, not te-1
            task = queue_next(conn)
            assert task is not None
            assert task["id"] == "te-2"

    def test_queue_next_all_closed_returns_none(self):
        """Test that queue_next returns None when all tasks are closed."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Task 1", "test")
            create_task(conn, "te-2", "Task 2", "test")

            queue_add(conn, "te-1")
            queue_add(conn, "te-2")

            # Close both tasks
            update_task(conn, "te-1", status="done")
            update_task(conn, "te-2", status="done")

            task = queue_next(conn)
            assert task is None

    def test_queue_set_basic(self):
        """Test queue_set replaces entire queue."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Task 1", "test")
            create_task(conn, "te-2", "Task 2", "test")
            create_task(conn, "te-3", "Task 3", "test")

            # Add one item first
            queue_add(conn, "te-1")
            assert queue_count(conn) == 1

            # Set replaces entirely
            count = queue_set(conn, ["te-3", "te-2"])
            assert count == 2

            items = queue_list(conn)
            assert len(items) == 2
            assert items[0]["task_id"] == "te-3"
            assert items[0]["position"] == 0
            assert items[1]["task_id"] == "te-2"
            assert items[1]["position"] == 1

    def test_queue_set_empty_clears(self):
        """Test queue_set with empty list clears the queue."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Task 1", "test")

            queue_add(conn, "te-1")
            count = queue_set(conn, [])
            assert count == 0
            assert queue_count(conn) == 0

    def test_queue_set_duplicate_raises(self):
        """Test queue_set rejects duplicate task IDs."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Task 1", "test")

            with pytest.raises(ValueError, match="Duplicate"):
                queue_set(conn, ["te-1", "te-1"])

    def test_queue_set_nonexistent_raises(self):
        """Test queue_set rejects nonexistent task IDs."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            with pytest.raises(ValueError, match="not found"):
                queue_set(conn, ["te-999"])

    def test_queue_add_respects_outer_transaction(self):
        """Test that queue_add() doesn't commit caller's transaction.

        Regression test for bl-125 iter-03 fix. When queue_add is called
        from within an existing transaction, it should not commit that
        transaction - otherwise the caller can't rollback on error.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)

            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Task 1", "test")

            # Start an explicit outer transaction
            conn.execute("BEGIN")
            assert conn.in_transaction

            # Add to queue - this should NOT commit the outer transaction
            queue_add(conn, "te-1")

            # Verify we're still in a transaction
            assert conn.in_transaction, "queue_add() committed the outer transaction!"

            # Verify the queue item was written (inside transaction)
            assert queue_count(conn) == 1, "queue_add() didn't write to queue"

            # Rollback the outer transaction
            conn.execute("ROLLBACK")

            # Verify queue_add was rolled back too - queue should be empty
            assert queue_count(conn) == 0, "queue_add() committed despite outer transaction"


class TestQueueCLI:
    """Test queue CLI commands."""

    def test_cli_queue_add(self):
        """Test bloon queue add command."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            # Create project and task first
            result = runner.invoke(main, ["add", "Test task", "-p", "test", "--prefix", "te"])
            assert result.exit_code == 0
            task_id = _extract_task_id(result.output)

            # Add to queue
            result = runner.invoke(main, ["queue", "add", task_id])
            assert result.exit_code == 0
            assert "Added to queue" in result.output

    def test_cli_queue_list(self):
        """Test bloon queue list command."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            # Create and add tasks
            result = runner.invoke(main, ["add", "Task 1", "-p", "test", "--prefix", "te"])
            task_id = _extract_task_id(result.output)
            runner.invoke(main, ["queue", "add", task_id])

            # List queue
            result = runner.invoke(main, ["queue", "list"])
            assert result.exit_code == 0
            assert task_id in result.output

    def test_cli_queue_list_json(self):
        """Test bloon queue list --json command."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["add", "Test task", "-p", "test", "--prefix", "te"])
            task_id = _extract_task_id(result.output)
            runner.invoke(main, ["queue", "add", task_id])

            result = runner.invoke(main, ["queue", "list", "--json"])
            assert result.exit_code == 0

            import json
            items = json.loads(result.output)
            assert len(items) == 1
            assert items[0]["task_id"] == task_id

    def test_cli_queue_next(self):
        """Test bloon queue next command."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["add", "Test task", "-p", "test", "--prefix", "te"])
            task_id = _extract_task_id(result.output)
            runner.invoke(main, ["queue", "add", task_id])

            result = runner.invoke(main, ["queue", "next"])
            assert result.exit_code == 0
            assert "Next:" in result.output
            assert task_id in result.output

    def test_cli_queue_remove(self):
        """Test bloon queue remove command."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["add", "Test task", "-p", "test", "--prefix", "te"])
            task_id = _extract_task_id(result.output)
            runner.invoke(main, ["queue", "add", task_id])

            result = runner.invoke(main, ["queue", "remove", task_id])
            assert result.exit_code == 0
            assert "Removed from queue" in result.output

    def test_cli_queue_clear(self):
        """Test bloon queue clear command."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["add", "Test task", "-p", "test", "--prefix", "te"])
            task_id = _extract_task_id(result.output)
            runner.invoke(main, ["queue", "add", task_id])

            result = runner.invoke(main, ["queue", "clear", "-p", "test", "-y"])
            assert result.exit_code == 0
            assert "Cleared 1 items" in result.output

    def test_cli_queue_set(self):
        """Test bloon queue set command."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            # Create 3 tasks
            ids = []
            for i, title in enumerate(["Task A", "Task B", "Task C"]):
                result = runner.invoke(main, ["add", title, "-p", "test", "--prefix", "te"])
                assert result.exit_code == 0
                ids.append(_extract_task_id(result.output))

            # Set queue
            result = runner.invoke(main, ["queue", "set", ids[2], ids[0], ids[1], "-p", "test"])
            assert result.exit_code == 0
            assert "Queue set with 3 items" in result.output

            # Verify order
            result = runner.invoke(main, ["queue", "list", "--json"])
            items = json.loads(result.output)
            assert items[0]["task_id"] == ids[2]
            assert items[1]["task_id"] == ids[0]
            assert items[2]["task_id"] == ids[1]

    def test_cli_queue_set_json(self):
        """Test bloon queue set --json."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["add", "Task A", "-p", "test", "--prefix", "te"])
            tid = _extract_task_id(result.output)

            result = runner.invoke(main, ["queue", "set", tid, "-p", "test", "--json"])
            assert result.exit_code == 0

            output = json.loads(result.output)
            assert output["set"] == 1
            assert len(output["items"]) == 1

    def test_cli_queue_set_replaces_existing(self):
        """Test that queue set replaces existing queue."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            ids = []
            for title in ["Task A", "Task B", "Task C"]:
                result = runner.invoke(main, ["add", title, "-p", "test", "--prefix", "te"])
                ids.append(_extract_task_id(result.output))

            # Add first two to queue
            runner.invoke(main, ["queue", "add", ids[0]])
            runner.invoke(main, ["queue", "add", ids[1]])

            # Set to just the third
            result = runner.invoke(main, ["queue", "set", ids[2], "-p", "test"])
            assert result.exit_code == 0

            result = runner.invoke(main, ["queue", "list", "--json"])
            items = json.loads(result.output)
            assert len(items) == 1
            assert items[0]["task_id"] == ids[2]

    def test_cli_queue_move(self):
        """Test bloon queue move command."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            ids = []
            for title in ["Task A", "Task B", "Task C"]:
                result = runner.invoke(main, ["add", title, "-p", "test", "--prefix", "te"])
                ids.append(_extract_task_id(result.output))

            runner.invoke(main, ["queue", "set", ids[0], ids[1], ids[2], "-p", "test"])

            # Move last to front
            result = runner.invoke(main, ["queue", "move", ids[2], "--to", "0"])
            assert result.exit_code == 0
            assert "Moved" in result.output

            result = runner.invoke(main, ["queue", "list", "--json"])
            items = json.loads(result.output)
            assert items[0]["task_id"] == ids[2]

    def test_cli_queue_move_not_in_queue(self):
        """Test bloon queue move for task not in queue."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["add", "Task A", "-p", "test", "--prefix", "te"])
            tid = _extract_task_id(result.output)

            result = runner.invoke(main, ["queue", "move", tid, "--to", "0"])
            assert result.exit_code != 0
            assert "not in the queue" in result.output

    def test_cli_queue_add_multiple(self):
        """Test bloon queue add with multiple task IDs."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            ids = []
            for title in ["Task A", "Task B"]:
                result = runner.invoke(main, ["add", title, "-p", "test", "--prefix", "te"])
                ids.append(_extract_task_id(result.output))

            result = runner.invoke(main, ["queue", "add", ids[0], ids[1]])
            assert result.exit_code == 0
            assert "Added to queue" in result.output

            result = runner.invoke(main, ["queue", "list", "--json"])
            items = json.loads(result.output)
            assert len(items) == 2

    def test_cli_queue_add_from_subtasks(self):
        """Test bloon queue add --from-subtasks."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            # Create parent with subtasks
            result = runner.invoke(main, ["add", "Parent", "-p", "test", "--prefix", "te"])
            assert result.exit_code == 0
            parent_id = _extract_task_id(result.output)

            child_ids = []
            for title in ["Child A", "Child B", "Child C"]:
                result = runner.invoke(main, ["add", title, "-p", "test", "--parent", parent_id])
                assert result.exit_code == 0
                child_ids.append(_extract_task_id(result.output))

            # Close one child so it shouldn't be added
            runner.invoke(main, ["done", child_ids[1]])

            # Add from subtasks
            result = runner.invoke(main, ["queue", "add", "--from-subtasks", parent_id])
            assert result.exit_code == 0

            result = runner.invoke(main, ["queue", "list", "--json"])
            items = json.loads(result.output)
            task_ids = [i["task_id"] for i in items]
            # Only open children should be added
            assert child_ids[0] in task_ids
            assert child_ids[1] not in task_ids  # was closed
            assert child_ids[2] in task_ids

    def test_cli_queue_clear_fails_closed_without_project(self):
        """Test queue clear errors instead of silently clearing global queue."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["add", "Task A", "-p", "test", "--prefix", "te"])
            tid = _extract_task_id(result.output)
            runner.invoke(main, ["queue", "add", tid])

            # Without -p or --global, should fail closed
            result = runner.invoke(main, ["queue", "clear", "-y"])
            assert result.exit_code != 0
            assert "No project specified" in result.output

    def test_cli_queue_set_rejects_cross_project_tasks(self):
        """Test queue set rejects tasks from wrong project."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            runner.env = {"BLOON_DB_PATH": str(db_path)}

            result = runner.invoke(main, ["add", "Task A", "-p", "alpha", "--prefix", "al"])
            alpha_id = _extract_task_id(result.output)
            result = runner.invoke(main, ["add", "Task B", "-p", "beta", "--prefix", "be"])
            beta_id = _extract_task_id(result.output)

            result = runner.invoke(main, ["queue", "set", beta_id, "-p", "alpha"])
            assert result.exit_code != 0
            assert "belongs to project beta, not alpha" in result.output
