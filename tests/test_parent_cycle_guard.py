"""Regression tests for parent-cycle safety (bl-600).

Covers three guards against parent cycles:
1. ``edit --parent`` rejects any change that would place a task in its own
   ancestor chain (not merely direct self-parenting).
2. ``delete`` terminates promptly on a pre-existing cycle instead of looping
   forever inside its recursive CTE while holding the write lock.
3. ``done`` terminates its roadmap walk on a pre-existing cycle.
"""

import tempfile
import threading
from pathlib import Path

from click.testing import CliRunner

from bloon.cli.main import main
from bloon.db import get_connection


def _run_with_timeout(fn, timeout=15.0):
    """Run ``fn`` in a daemon thread; fail if it does not finish in time.

    A hang inside the guarded code path would otherwise stall the whole
    suite indefinitely. The daemon thread is abandoned on timeout and the
    assertion makes the failure explicit.
    """
    box = {}

    def target():
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 - re-raised below
            box["exc"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), (
        f"operation did not complete within {timeout}s "
        "(likely an infinite loop on a parent cycle)"
    )
    if "exc" in box:
        raise box["exc"]
    return box["value"]


def _make_cycle(db_path):
    """Directly write a two-node parent cycle (te-1 <-> te-2) into the DB.

    This predates the guard on purpose: it simulates data that could exist
    before the fix landed, so delete/done must survive it.
    """
    conn = get_connection(db_path)
    conn.execute(
        "UPDATE tasks SET parent_id = ? WHERE id = ?", ("te-2", "te-1")
    )
    conn.commit()
    conn.close()


def _seed_two_tasks(runner):
    """te-1 (parent) and te-2 (child of te-1)."""
    result = runner.invoke(main, ["project", "add", "test", "--prefix", "te"])
    assert result.exit_code == 0, result.output
    result = runner.invoke(main, ["add", "Parent", "-p", "test"])
    assert result.exit_code == 0, result.output
    result = runner.invoke(
        main, ["add", "Child", "-p", "test", "--parent", "te-1"]
    )
    assert result.exit_code == 0, result.output


def test_edit_parent_rejects_ancestor_cycle():
    """Reparenting a task under its own descendant is rejected clearly."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        _seed_two_tasks(runner)

        # te-1 is the parent of te-2; making te-2 the parent of te-1 would
        # form the cycle te-1 -> te-2 -> te-1.
        result = runner.invoke(main, ["edit", "te-1", "--parent", "te-2"])
        assert result.exit_code != 0, result.output
        assert "cycle" in result.output.lower()

        # And the cycle must not have been written.
        conn = get_connection(db_path)
        row = conn.execute(
            "SELECT parent_id FROM tasks WHERE id = ?", ("te-1",)
        ).fetchone()
        conn.close()
        assert row["parent_id"] is None


def test_edit_parent_still_rejects_self_parenting():
    """Direct self-parenting remains rejected."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        _seed_two_tasks(runner)

        result = runner.invoke(main, ["edit", "te-1", "--parent", "te-1"])
        assert result.exit_code != 0, result.output


def test_delete_terminates_on_preexisting_cycle():
    """delete completes promptly on a cycle that predates the guard."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        _seed_two_tasks(runner)
        _make_cycle(db_path)

        result = _run_with_timeout(
            lambda: runner.invoke(main, ["delete", "te-1", "--force"])
        )
        assert result.exit_code == 0, result.output

        # Both cycled tasks are gone.
        conn = get_connection(db_path)
        remaining = conn.execute(
            "SELECT COUNT(*) AS n FROM tasks WHERE id IN ('te-1', 'te-2')"
        ).fetchone()["n"]
        conn.close()
        assert remaining == 0


def test_done_terminates_on_preexisting_cycle():
    """done completes its roadmap walk on a cycle that predates the guard."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        _seed_two_tasks(runner)
        _make_cycle(db_path)

        result = _run_with_timeout(
            lambda: runner.invoke(main, ["done", "te-2"])
        )
        assert result.exit_code == 0, result.output
