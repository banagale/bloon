"""Regression tests for delete refusing to cascade silently (bl-627)."""

import tempfile
from pathlib import Path

from click.testing import CliRunner

from bloon.cli.main import main
from bloon.db import get_connection


def _setup(runner):
    ids = []
    r = runner.invoke(main, ["add", "Parent task", "-p", "example", "--prefix", "ex"])
    assert r.exit_code == 0, r.output
    ids.append("ex-1")
    for title, parent in (("Child task", "ex-1"), ("Grandchild task", "ex-2")):
        r = runner.invoke(main, ["add", title, "-p", "example", "--parent", parent])
        assert r.exit_code == 0, r.output
    return ids


def _exists(db_path, task_id):
    conn = get_connection(db_path)
    try:
        return conn.execute("SELECT 1 FROM tasks WHERE id = ?", (task_id,)).fetchone() is not None
    finally:
        conn.close()


def test_delete_refuses_with_descendants_even_with_force():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}
        _setup(runner)

        result = runner.invoke(main, ["delete", "ex-1", "--force"])
        assert result.exit_code != 0
        assert "ex-2" in result.output and "ex-3" in result.output
        assert "--recursive" in result.output
        for tid in ("ex-1", "ex-2", "ex-3"):
            assert _exists(db_path, tid)


def test_delete_dry_run_lists_every_task_with_recursive():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}
        _setup(runner)

        result = runner.invoke(main, ["delete", "ex-1", "--recursive", "--dry-run"])
        assert result.exit_code == 0, result.output
        for tid in ("ex-1", "ex-2", "ex-3"):
            assert f"Would delete {tid}" in result.output
            assert _exists(db_path, tid)


def test_delete_prompt_lists_descendants_and_decline_keeps_all():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}
        _setup(runner)

        result = runner.invoke(main, ["delete", "ex-1", "-r"], input="n\n")
        assert "ex-2" in result.output and "ex-3" in result.output
        for tid in ("ex-1", "ex-2", "ex-3"):
            assert _exists(db_path, tid)


def test_delete_recursive_force_removes_all():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}
        _setup(runner)

        result = runner.invoke(main, ["delete", "ex-1", "--recursive", "--force"])
        assert result.exit_code == 0, result.output
        for tid in ("ex-1", "ex-2", "ex-3"):
            assert not _exists(db_path, tid)


def test_delete_leaf_needs_no_recursive():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}
        _setup(runner)

        result = runner.invoke(main, ["delete", "ex-3", "--force"])
        assert result.exit_code == 0, result.output
        assert not _exists(db_path, "ex-3")
        assert _exists(db_path, "ex-1") and _exists(db_path, "ex-2")
