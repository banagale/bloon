"""Completion advancement and startup use the shared selection rule.

Exclusions are resolved relative to the worktree of the event: the completing
command's worktree, or the SessionStart event's ``cwd``.
"""

import json
import sqlite3
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.cli.common import focus_root
from bloon.db import (
    create_project,
    create_task,
    find_next_focus_task,
    get_connection,
    get_focus,
    init_db,
    queue_add,
    set_focus,
)


@pytest.fixture
def worktrees(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Root -> child -> four leaves, focused in this and another worktree."""
    db_path = tmp_path / "selection.db"
    monkeypatch.setenv("BLOON_DB_PATH", str(db_path))
    conn = get_connection(db_path)
    init_db(conn)
    create_project(conn, "example", "ex")
    create_task(conn, "ex-1", "Root", "example")
    create_task(conn, "ex-2", "Child", "example", parent_id="ex-1")
    create_task(conn, "ex-3", "Leaf focused here", "example", priority=0, parent_id="ex-2")
    create_task(conn, "ex-4", "Leaf focused elsewhere", "example", priority=0, parent_id="ex-2")
    create_task(conn, "ex-5", "Leaf with an active child", "example", priority=1, parent_id="ex-2")
    create_task(conn, "ex-6", "Active child", "example", status="in_progress", parent_id="ex-5")
    create_task(conn, "ex-7", "Eligible leaf", "example", priority=2, parent_id="ex-2")

    current = tmp_path / "current"
    other = tmp_path / "other"
    for root in (current, other):
        (root / ".git").mkdir(parents=True)
    set_focus(conn, focus_root(current), "ex-3")
    set_focus(conn, focus_root(other), "ex-4")
    conn.commit()
    monkeypatch.chdir(current)
    yield conn, current, other
    conn.close()


def _done(task_id: str) -> dict:
    result = CliRunner().invoke(main, ["done", task_id, "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def _focus(conn: sqlite3.Connection, root: Path) -> str | None:
    row = get_focus(conn, focus_root(root))
    return row["task_id"] if row else None


def test_sibling_fallback_skips_focused_elsewhere_and_active_children(worktrees):
    conn, current, other = worktrees

    output = _done("ex-3")
    assert output["focus_advanced_to"] == "ex-7"
    assert output["focus_source"] == "sibling"
    assert _focus(conn, current) == "ex-7"
    assert _focus(conn, other) == "ex-4"


def test_find_next_focus_task_applies_the_ready_set_and_exclusions(worktrees):
    conn, _, _ = worktrees

    assert find_next_focus_task(conn, "ex-3") == "ex-4"
    assert find_next_focus_task(conn, "ex-3", exclude={"ex-4"}) == "ex-7"


def test_queue_advancement_skips_a_task_focused_elsewhere(worktrees):
    conn, current, other = worktrees
    create_task(conn, "ex-8", "Queued eligible", "example", priority=3)
    queue_add(conn, "ex-4")
    queue_add(conn, "ex-8")
    conn.commit()

    output = _done("ex-3")
    assert output["focus_advanced_to"] == "ex-8"
    assert output["focus_source"] == "queue"
    assert _focus(conn, current) == "ex-8"
    assert _focus(conn, other) == "ex-4"


def _startup(root: Path, session_id: str) -> dict:
    result = CliRunner().invoke(
        main, ["hook", "session-start", "--session-id", session_id, "--cwd", str(root)]
    )
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def test_startup_next_excludes_relative_to_the_event_worktree(worktrees, tmp_path, monkeypatch):
    conn, current, other = worktrees
    create_task(conn, "ex-8", "Queued eligible", "example", priority=3)
    queue_add(conn, "ex-4")
    queue_add(conn, "ex-8")
    conn.commit()
    # The hook process runs from neither worktree; only the event's cwd counts.
    monkeypatch.chdir(tmp_path)

    assert _startup(current, "from-current")["queue"]["next"]["id"] == "ex-8"
    assert _startup(other, "from-other")["queue"]["next"]["id"] == "ex-4"


def test_startup_p1_suggestions_use_the_ready_set(worktrees, tmp_path, monkeypatch):
    conn, current, other = worktrees
    conn.execute("DELETE FROM focus WHERE worktree_root = ?", (str(focus_root(current)),))
    conn.execute("UPDATE tasks SET priority = 2 WHERE id = 'ex-3'")
    conn.execute("UPDATE tasks SET priority = 1 WHERE id IN ('ex-4', 'ex-5', 'ex-7')")
    conn.commit()
    monkeypatch.chdir(tmp_path)

    suggested = {row["id"] for row in _startup(current, "fresh")["p1_suggestions"]}
    # ex-4 is focused in the other worktree and ex-5 has an active child.
    assert suggested == {"ex-7"}
