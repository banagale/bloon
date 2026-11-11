"""done flag conflicts and re-completion (bl-633)."""

import json
import tempfile
from pathlib import Path

from click.testing import CliRunner

from bloon.cli.main import main
from bloon.db import get_connection


def _setup(runner, count=2):
    for i in range(count):
        r = runner.invoke(main, ["add", f"Task {i}", "-p", "example", "--prefix", "ex"])
        assert r.exit_code == 0, r.output


def _row(db_path, task_id):
    conn = get_connection(db_path)
    try:
        return conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    finally:
        conn.close()


def test_wontfix_and_duplicate_of_conflict():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}
        _setup(runner)
        result = runner.invoke(main, ["done", "ex-1", "--wontfix", "--duplicate-of", "ex-2"])
        assert result.exit_code == 2
        assert "mutually exclusive" in result.output
        assert _row(db_path, "ex-1")["status"] == "open"


def test_duplicate_of_self_rejected():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}
        _setup(runner)
        result = runner.invoke(main, ["done", "ex-1", "--duplicate-of", "ex-1"])
        assert result.exit_code == 2
        assert _row(db_path, "ex-1")["status"] == "open"


def test_done_on_done_task_is_noop_and_keeps_completed_at():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}
        _setup(runner, 1)
        assert runner.invoke(main, ["done", "ex-1", "--note", "first"]).exit_code == 0
        before = _row(db_path, "ex-1")["completed_at"]
        assert before

        result = runner.invoke(main, ["done", "ex-1", "--note", "second"])
        assert result.exit_code == 0, result.output
        assert "already done" in result.output
        row = _row(db_path, "ex-1")
        assert row["completed_at"] == before

        conn = get_connection(db_path)
        try:
            bodies = [r["body"] for r in conn.execute("SELECT body FROM task_comments")]
            closed = conn.execute(
                "SELECT COUNT(*) FROM task_activity WHERE event_type = 'closed'"
            ).fetchone()[0]
        finally:
            conn.close()
        assert bodies == ["first"]
        assert closed == 1

        as_json = runner.invoke(main, ["done", "ex-1", "--json"])
        assert as_json.exit_code == 0
        payload = json.loads(as_json.output)
        assert payload["already_done"] is True
        assert payload["completed_at"] == before


def test_duplicate_ids_complete_once():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}
        _setup(runner, 1)
        result = runner.invoke(main, ["done", "ex-1", "ex-1", "EX-1"])
        assert result.exit_code == 0, result.output
        assert result.output.count("Completed ex-1") == 1
        conn = get_connection(db_path)
        try:
            closed = conn.execute(
                "SELECT COUNT(*) FROM task_activity WHERE event_type = 'closed'"
            ).fetchone()[0]
        finally:
            conn.close()
        assert closed == 1
