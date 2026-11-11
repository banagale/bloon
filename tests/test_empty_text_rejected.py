"""add, comment and checkpoint reject empty or whitespace-only text (bl-632)."""

import tempfile
from pathlib import Path

from click.testing import CliRunner

from bloon.cli.main import main
from bloon.db import get_connection


def _env(tmpdir):
    return {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}


def _count(tmpdir, sql):
    conn = get_connection(Path(tmpdir) / "test.db")
    try:
        return conn.execute(sql).fetchone()[0]
    finally:
        conn.close()


def test_add_rejects_empty_and_whitespace_titles():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = _env(tmpdir)
        ok = runner.invoke(main, ["add", "Real task", "-p", "example", "--prefix", "ex"])
        assert ok.exit_code == 0, ok.output
        for args in (
            ["add", "", "-p", "example"],
            ["add", "   ", "-p", "example"],
            ["add", "--title", "  ", "-p", "example"],
            ["add", "example", "\t"],
        ):
            result = runner.invoke(main, args)
            assert result.exit_code == 2, (args, result.output)
        assert _count(tmpdir, "SELECT COUNT(*) FROM tasks") == 1


def test_comment_rejects_empty_text_instead_of_listing():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = _env(tmpdir)
        runner.invoke(main, ["add", "Real task", "-p", "example", "--prefix", "ex"])
        for text in ("", "   "):
            result = runner.invoke(main, ["comment", "ex-1", text])
            assert result.exit_code == 2, result.output
        assert _count(tmpdir, "SELECT COUNT(*) FROM task_comments") == 0
        # No message still lists, and a real message still adds.
        assert runner.invoke(main, ["comment", "ex-1"]).exit_code == 0
        assert runner.invoke(main, ["comment", "ex-1", "hello"]).exit_code == 0
        assert _count(tmpdir, "SELECT COUNT(*) FROM task_comments") == 1


def test_checkpoint_rejects_empty_text():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = _env(tmpdir)
        runner.invoke(main, ["add", "Real task", "-p", "example", "--prefix", "ex"])
        for text in ("", "  \n "):
            result = runner.invoke(main, ["checkpoint", "ex-1", text])
            assert result.exit_code == 2, result.output
        assert (
            _count(tmpdir, "SELECT COUNT(*) FROM task_activity WHERE event_type = 'checkpoint'")
            == 0
        )
        assert runner.invoke(main, ["checkpoint", "ex-1", "progress"]).exit_code == 0
