"""Duplicate completion fails cleanly when its relationship cannot be written."""

import json
import sqlite3
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.cli.common import focus_cache_path, refresh_focus_cache
from bloon.db import (
    add_link,
    create_project,
    create_task,
    get_connection,
    get_focus,
    init_db,
    set_focus,
)


def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int = 4) -> Path:
    db_path = tmp_path / "done.db"
    monkeypatch.setenv("BLOON_DB_PATH", str(db_path))
    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    conn = get_connection(db_path)
    init_db(conn)
    create_project(conn, "sample", "sa")
    for i in range(1, count + 1):
        create_task(conn, f"sa-{i}", f"Task {i}", "sample")
    root = tmp_path / "worktree"
    root.mkdir()
    (root / "project-config.yaml").write_text("project: sample\n")
    monkeypatch.chdir(root)
    set_focus(conn, root, "sa-1")
    conn.commit()
    refresh_focus_cache(conn, root)
    conn.close()
    return root


def _state(tmp_path: Path, root: Path, task_id: str) -> dict:
    conn = get_connection(tmp_path / "done.db")
    try:
        return {
            "status": conn.execute("SELECT status FROM tasks WHERE id = ?", (task_id,)).fetchone()[
                0
            ],
            "comments": conn.execute(
                "SELECT COUNT(*) FROM task_comments WHERE task_id = ?", (task_id,)
            ).fetchone()[0],
            "links": conn.execute(
                "SELECT COUNT(*) FROM task_links WHERE source_task_id = ?", (task_id,)
            ).fetchone()[0],
            "activity": conn.execute(
                "SELECT COUNT(*) FROM task_activity WHERE task_id = ?", (task_id,)
            ).fetchone()[0],
            "focus": (get_focus(conn, root) or {}).get("task_id"),
        }
    finally:
        conn.close()


def _unchanged(tmp_path: Path, root: Path) -> None:
    assert _state(tmp_path, root, "sa-1") == {
        "status": "open",
        "comments": 0,
        "links": 0,
        "activity": 0,
        "focus": "sa-1",
    }
    assert focus_cache_path(root).read_text().startswith("sa-1\n")


def _fail_link_insert(*_args: object, **_kwargs: object) -> int:
    raise sqlite3.OperationalError("injected link failure")


def test_link_write_failure_leaves_task_unchanged_and_reports_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _setup(tmp_path, monkeypatch)
    monkeypatch.setattr("bloon.cli.tasks.add_link", _fail_link_insert)

    result = CliRunner().invoke(
        main, ["done", "sa-1", "--note", "Completion note", "--duplicate-of", "sa-2"]
    )

    assert result.exit_code == 1
    assert "Failed sa-1" in result.output
    assert "injected link failure" in result.output
    assert "Completed" not in result.output
    _unchanged(tmp_path, root)


def test_link_activity_failure_rolls_back_inserted_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The link row is inserted before its audit activity fails, so only a
    # rollback of the whole per-task transaction removes it again.
    root = _setup(tmp_path, monkeypatch)
    import bloon.db as db

    real_add_activity = db.add_activity

    def fail_link_activity(conn, task_id, event_type, *args, **kwargs):
        if event_type == "link_added":
            raise sqlite3.OperationalError("injected activity failure")
        return real_add_activity(conn, task_id, event_type, *args, **kwargs)

    monkeypatch.setattr(db, "add_activity", fail_link_activity)

    result = CliRunner().invoke(
        main, ["done", "sa-1", "--note", "Completion note", "--duplicate-of", "sa-2", "--json"]
    )

    assert result.exit_code == 1
    assert "injected activity failure" in result.output
    _unchanged(tmp_path, root)


def test_closed_activity_failure_rolls_back_link_and_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _setup(tmp_path, monkeypatch)

    def fail_activity(*_args: object, **_kwargs: object) -> int:
        raise sqlite3.OperationalError("injected closed activity failure")

    monkeypatch.setattr("bloon.cli.tasks.add_activity", fail_activity)

    result = CliRunner().invoke(
        main, ["done", "sa-1", "--note", "Completion note", "--duplicate-of", "sa-2"]
    )

    assert result.exit_code == 1
    assert "Failed sa-1" in result.output
    _unchanged(tmp_path, root)


def test_identical_existing_duplicates_link_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _setup(tmp_path, monkeypatch)
    conn = get_connection(tmp_path / "done.db")
    add_link(conn, "sa-1", "duplicates", "sa-2")
    conn.close()

    result = CliRunner().invoke(main, ["done", "sa-1", "--duplicate-of", "sa-2"])

    assert result.exit_code == 0, result.output
    state = _state(tmp_path, root, "sa-1")
    assert state["status"] == "done"
    assert state["links"] == 1
    conn = get_connection(tmp_path / "done.db")
    try:
        reason = conn.execute("SELECT state_reason FROM tasks WHERE id = 'sa-1'").fetchone()[0]
    finally:
        conn.close()
    assert reason == "duplicate"


def test_other_existing_link_does_not_satisfy_duplicate_completion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A different relationship between the same tasks is not the duplicate
    # link; completion still writes its own.
    root = _setup(tmp_path, monkeypatch)
    conn = get_connection(tmp_path / "done.db")
    add_link(conn, "sa-1", "relates_to", "sa-2")
    conn.close()

    result = CliRunner().invoke(main, ["done", "sa-1", "--duplicate-of", "sa-2"])

    assert result.exit_code == 0, result.output
    assert _state(tmp_path, root, "sa-1")["links"] == 2


def _fail_link_for(task_id: str):
    import bloon.cli.tasks as tasks

    real_add_link = tasks.add_link

    def add_link_or_fail(conn, source_id, *args, **kwargs):
        if source_id == task_id:
            raise sqlite3.IntegrityError("injected link failure")
        return real_add_link(conn, source_id, *args, **kwargs)

    return add_link_or_fail


def test_mixed_batch_keeps_successes_names_failure_and_exits_nonzero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _setup(tmp_path, monkeypatch)
    monkeypatch.setattr("bloon.cli.tasks.add_link", _fail_link_for("sa-2"))

    result = CliRunner().invoke(main, ["done", "sa-1", "sa-2", "sa-3", "--duplicate-of", "sa-4"])

    assert result.exit_code == 1
    assert "Completed sa-1" in result.output
    assert "Completed sa-3" in result.output
    assert "Failed sa-2" in result.output
    assert _state(tmp_path, root, "sa-1")["status"] == "done"
    assert _state(tmp_path, root, "sa-3")["status"] == "done"
    assert _state(tmp_path, root, "sa-2") == {
        "status": "open",
        "comments": 0,
        "links": 0,
        "activity": 0,
        "focus": None,
    }


def test_mixed_batch_json_reports_completed_and_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _setup(tmp_path, monkeypatch)
    monkeypatch.setattr("bloon.cli.tasks.add_link", _fail_link_for("sa-2"))

    result = CliRunner().invoke(
        main, ["done", "sa-1", "sa-2", "sa-3", "--duplicate-of", "sa-4", "--json"]
    )

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert [item["id"] for item in payload["completed"]] == ["sa-1", "sa-3"]
    assert [item["task_id"] for item in payload["failed"]] == ["sa-2"]
    assert "injected link failure" in payload["failed"][0]["error"]
    assert _state(tmp_path, root, "sa-2")["status"] == "open"
