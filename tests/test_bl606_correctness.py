"""Regression tests for bl-606: queue and JSON-output correctness.

Covers findings M4 (json errors to stderr via a shared failure helper,
aggregated multi-ID documents), M5 (queue next reuses the ready predicate and
recurses into nested umbrellas), M6 (queue add multi-ID aggregation + nonzero
exit), M7 (queue move reports the clamped position), and the L13 queue item
(queue add rejects terminal-state tasks).
"""

import json
import tempfile
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.db import (
    create_project,
    create_task,
    get_connection,
    init_db,
    queue_add,
    queue_next,
    queue_reorder,
)

FAR_FUTURE = "2099-01-01"


def _fresh_db(tmpdir: str):
    """Create an isolated DB with a single project and return (path, conn)."""
    db_path = Path(tmpdir) / "test.db"
    conn = get_connection(db_path)
    init_db(conn)
    create_project(conn, "test", "te")
    return db_path, conn


def _runner_env(db_path: Path) -> dict:
    return {
        "BLOON_DB_PATH": str(db_path),
        "BLOON_SUPPRESS_CLOUD_WARN": "1",
    }


# ---------------------------------------------------------------------------
# M5: queue next reuses the ready predicate and recurses into nested umbrellas
# ---------------------------------------------------------------------------


class TestQueueNextReadyPredicate:
    def test_skips_blocked_subtask(self):
        """A blocked subtask must not surface; the ready sibling wins."""
        with tempfile.TemporaryDirectory() as tmpdir:
            _, conn = _fresh_db(tmpdir)
            create_task(conn, "te-1", "Umbrella", "test")
            create_task(
                conn, "te-2", "Blocked child", "test",
                parent_id="te-1", blocked_by="waiting on vendor",
            )
            create_task(conn, "te-3", "Ready child", "test", parent_id="te-1")

            queue_add(conn, "te-1")

            task = queue_next(conn)
            assert task is not None
            assert task["id"] == "te-3"

    def test_skips_deferred_subtask(self):
        """A deferred subtask must not surface; the ready sibling wins."""
        with tempfile.TemporaryDirectory() as tmpdir:
            _, conn = _fresh_db(tmpdir)
            create_task(conn, "te-1", "Umbrella", "test")
            create_task(
                conn, "te-2", "Deferred child", "test",
                parent_id="te-1", defer=FAR_FUTURE,
            )
            create_task(conn, "te-3", "Ready child", "test", parent_id="te-1")

            queue_add(conn, "te-1")

            task = queue_next(conn)
            assert task is not None
            assert task["id"] == "te-3"

    def test_skips_deferred_queue_head(self):
        """A deferred leaf at the head of the queue is skipped for a ready one."""
        with tempfile.TemporaryDirectory() as tmpdir:
            _, conn = _fresh_db(tmpdir)
            create_task(conn, "te-1", "Deferred leaf", "test", defer=FAR_FUTURE)
            create_task(conn, "te-2", "Ready leaf", "test")

            queue_add(conn, "te-1")
            queue_add(conn, "te-2")

            task = queue_next(conn)
            assert task is not None
            assert task["id"] == "te-2"

    def test_skips_blocked_queue_head(self):
        """A blocked leaf at the head of the queue is skipped for a ready one."""
        with tempfile.TemporaryDirectory() as tmpdir:
            _, conn = _fresh_db(tmpdir)
            create_task(conn, "te-1", "Blocked leaf", "test", blocked_by="later")
            create_task(conn, "te-2", "Ready leaf", "test")

            queue_add(conn, "te-1")
            queue_add(conn, "te-2")

            task = queue_next(conn)
            assert task is not None
            assert task["id"] == "te-2"

    def test_recurses_into_nested_umbrella(self):
        """queue next descends through nested umbrellas to the first ready leaf."""
        with tempfile.TemporaryDirectory() as tmpdir:
            _, conn = _fresh_db(tmpdir)
            create_task(conn, "te-1", "Top umbrella", "test")
            create_task(conn, "te-2", "Mid umbrella", "test", parent_id="te-1")
            create_task(conn, "te-3", "Deep leaf", "test", parent_id="te-2")

            queue_add(conn, "te-1")

            task = queue_next(conn)
            assert task is not None
            assert task["id"] == "te-3"

    def test_all_subtasks_blocked_advances_to_next_item(self):
        """When an umbrella has no ready leaf, the scan moves to the next item."""
        with tempfile.TemporaryDirectory() as tmpdir:
            _, conn = _fresh_db(tmpdir)
            create_task(conn, "te-1", "Umbrella", "test")
            create_task(
                conn, "te-2", "Blocked child", "test",
                parent_id="te-1", blocked_by="x",
            )
            create_task(conn, "te-3", "Standalone ready", "test")

            queue_add(conn, "te-1")
            queue_add(conn, "te-3")

            task = queue_next(conn)
            assert task is not None
            assert task["id"] == "te-3"


# ---------------------------------------------------------------------------
# L13: queue add rejects terminal-state tasks
# ---------------------------------------------------------------------------


class TestQueueAddRejectsTerminal:
    @pytest.mark.parametrize("status", ["done", "archived", "closed"])
    def test_rejects_terminal_status(self, status):
        with tempfile.TemporaryDirectory() as tmpdir:
            _, conn = _fresh_db(tmpdir)
            create_task(conn, "te-1", "Finished", "test", status=status)
            with pytest.raises(ValueError, match=status):
                queue_add(conn, "te-1")

    def test_cli_queue_add_done_task_errors(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path, conn = _fresh_db(tmpdir)
            create_task(conn, "te-1", "Finished", "test", status="done")
            conn.close()

            runner = CliRunner()
            runner.env = _runner_env(db_path)
            result = runner.invoke(main, ["queue", "add", "te-1", "--json"])
            assert result.exit_code == 1
            # stdout carries the aggregated document; the failure is recorded there.
            doc = json.loads(result.stdout)
            assert doc["added"] == []
            assert len(doc["failed"]) == 1
            assert doc["failed"][0]["task_id"] == "te-1"


# ---------------------------------------------------------------------------
# M7: queue move reports the actual clamped position
# ---------------------------------------------------------------------------


class TestQueueMoveClamped:
    def test_reorder_returns_clamped_position(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            _, conn = _fresh_db(tmpdir)
            create_task(conn, "te-1", "Task 1", "test")
            create_task(conn, "te-2", "Task 2", "test")
            queue_add(conn, "te-1")
            queue_add(conn, "te-2")

            # Requested 99, only 2 items -> clamped to 1.
            assert queue_reorder(conn, "te-1", 99) == 1

    def test_cli_move_reports_clamped_position(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path, conn = _fresh_db(tmpdir)
            create_task(conn, "te-1", "Task 1", "test")
            create_task(conn, "te-2", "Task 2", "test")
            queue_add(conn, "te-1")
            queue_add(conn, "te-2")
            conn.close()

            runner = CliRunner()
            runner.env = _runner_env(db_path)
            result = runner.invoke(
                main, ["queue", "move", "te-1", "99", "--json"]
            )
            assert result.exit_code == 0
            doc = json.loads(result.stdout)
            # Actual clamped position, not the requested 99.
            assert doc["position"] == 1

    def test_cli_move_reports_clamped_position_text(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path, conn = _fresh_db(tmpdir)
            create_task(conn, "te-1", "Task 1", "test")
            create_task(conn, "te-2", "Task 2", "test")
            queue_add(conn, "te-1")
            queue_add(conn, "te-2")
            conn.close()

            runner = CliRunner()
            runner.env = _runner_env(db_path)
            result = runner.invoke(main, ["queue", "move", "te-1", "99"])
            assert result.exit_code == 0
            assert "position 1" in result.output
            assert "position 99" not in result.output


# ---------------------------------------------------------------------------
# M6: queue add multi-ID emits one aggregated document + nonzero exit
# ---------------------------------------------------------------------------


class TestQueueAddAggregation:
    def test_multi_id_single_json_document_partial_failure(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path, conn = _fresh_db(tmpdir)
            create_task(conn, "te-1", "Real task", "test")
            conn.close()

            runner = CliRunner()
            runner.env = _runner_env(db_path)
            result = runner.invoke(
                main, ["queue", "add", "te-1", "te-999", "--json"]
            )
            # Partial failure -> nonzero exit.
            assert result.exit_code == 1
            # Exactly one JSON document on stdout (json.loads over the whole
            # stream would raise on two concatenated docs).
            doc = json.loads(result.stdout)
            assert [a["task_id"] for a in doc["added"]] == ["te-1"]
            assert len(doc["failed"]) == 1
            assert doc["failed"][0]["task_id"] == "te-999"

    def test_multi_id_all_success_exit_zero(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path, conn = _fresh_db(tmpdir)
            create_task(conn, "te-1", "Task 1", "test")
            create_task(conn, "te-2", "Task 2", "test")
            conn.close()

            runner = CliRunner()
            runner.env = _runner_env(db_path)
            result = runner.invoke(
                main, ["queue", "add", "te-1", "te-2", "--json"]
            )
            assert result.exit_code == 0
            doc = json.loads(result.stdout)
            assert len(doc["added"]) == 2
            assert doc["failed"] == []


# ---------------------------------------------------------------------------
# M4: json errors go to stderr; stdout stays clean; multi-ID done aggregates
# ---------------------------------------------------------------------------


class TestJsonStderrContract:
    def _setup(self, tmpdir):
        db_path, conn = _fresh_db(tmpdir)
        create_task(conn, "te-1", "A task", "test")
        conn.close()
        runner = CliRunner()
        runner.env = _runner_env(db_path)
        return runner

    def _assert_json_error_on_stderr(self, result):
        """stdout is clean; the JSON error document is on stderr; exit nonzero."""
        assert result.exit_code != 0
        assert result.stdout.strip() == ""
        doc = json.loads(result.stderr)
        assert "error" in doc
        return doc

    def test_show_error_stderr(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            runner = self._setup(tmpdir)
            result = runner.invoke(main, ["show", "te-999", "--json"])
            self._assert_json_error_on_stderr(result)

    def test_edit_error_stderr(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            runner = self._setup(tmpdir)
            result = runner.invoke(
                main, ["edit", "te-999", "--title", "X", "--json"]
            )
            self._assert_json_error_on_stderr(result)

    def test_add_error_stderr(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            runner = self._setup(tmpdir)
            # Unknown project positional with --title -> validation error.
            result = runner.invoke(
                main, ["add", "nosuchproject", "--title", "X", "--json"]
            )
            self._assert_json_error_on_stderr(result)

    def test_search_error_stderr(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            runner = self._setup(tmpdir)
            # Neither QUERY nor --ref nor --has-attachments.
            result = runner.invoke(main, ["search", "-p", "test", "--json"])
            self._assert_json_error_on_stderr(result)

    def test_done_single_error_stderr(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            runner = self._setup(tmpdir)
            result = runner.invoke(
                main, ["done", "te-999", "--no-git", "--json"]
            )
            doc = self._assert_json_error_on_stderr(result)
            assert doc["task_id"] == "te-999"

    def test_done_multi_id_single_aggregated_document(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            runner = self._setup(tmpdir)
            result = runner.invoke(
                main, ["done", "te-1", "te-999", "--no-git", "--json"]
            )
            # Partial failure -> nonzero exit.
            assert result.exit_code == 1
            # One aggregated document on stdout (not two concatenated docs).
            doc = json.loads(result.stdout)
            assert [c["id"] for c in doc["completed"]] == ["te-1"]
            assert len(doc["failed"]) == 1
            assert doc["failed"][0]["task_id"] == "te-999"

    def test_done_single_success_flat_document(self):
        """Single-ID success keeps the flat task document for AI consumers."""
        with tempfile.TemporaryDirectory() as tmpdir:
            runner = self._setup(tmpdir)
            result = runner.invoke(
                main, ["done", "te-1", "--no-git", "--json"]
            )
            assert result.exit_code == 0
            doc = json.loads(result.stdout)
            assert doc["id"] == "te-1"
            assert doc["status"] == "done"
