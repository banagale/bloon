"""Tests for :mod:`bloon.view.resolve`.

Every supported target form and every failure mode. A reading surface that
silently resolves to the wrong task is worse than one that refuses, so each
failure is asserted to carry an actionable message.
"""

import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.db import get_connection
from bloon.view.payload import open_readonly
from bloon.view.resolve import (
    KNOWN_TARGETS,
    TargetResolutionError,
    resolve_focus,
    resolve_latest,
    resolve_parent,
    resolve_root,
    resolve_target,
    resolve_task_id,
)

PROJECT = "viewres"
PREFIX = "vr"


@pytest.fixture(autouse=True)
def _never_touch_the_real_database(tmp_path, monkeypatch):
    """Belt and braces: nothing in this module can reach the user's DB."""
    monkeypatch.setenv("BLOON_DB_PATH", str(tmp_path / "guard.db"))


@contextmanager
def workspace():
    """The mandated isolation pattern: a temp dir plus BLOON_DB_PATH."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}
        yield runner, db_path


def _extract_task_id(output: str) -> str:
    for line in output.splitlines():
        if "Created" in line:
            return line.split()[1].rstrip(":")
    return output.split()[1].rstrip(":")


def _add(
    runner: CliRunner, title: str, *args: str, project: str = PROJECT, prefix: str = PREFIX
) -> str:
    result = runner.invoke(main, ["add", title, "-p", project, "--prefix", prefix, *args])
    assert result.exit_code == 0, result.output
    return _extract_task_id(result.output)


def _run(runner: CliRunner, *args: str) -> None:
    result = runner.invoke(main, list(args))
    assert result.exit_code == 0, result.output


def _set_created_at(db_path: Path, task_ids: list[str], value: str) -> None:
    conn = sqlite3.connect(db_path)
    for task_id in task_ids:
        conn.execute("UPDATE tasks SET created_at = ? WHERE id = ?", (value, task_id))
    conn.commit()
    conn.close()


def _set_focus(directory: Path, db_path: Path, task_id: str) -> None:
    from bloon.cli.common import focus_root
    from bloon.db import get_connection, set_focus

    conn = get_connection(db_path)
    try:
        set_focus(conn, focus_root(directory), task_id)
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Bare and aliased IDs
# ---------------------------------------------------------------------------


def test_bare_id_resolves_to_itself():
    with workspace() as (runner, db_path):
        task_id = _add(runner, "A task")
        conn = get_connection(db_path)
        try:
            resolved = resolve_target(conn, task_id)
        finally:
            conn.close()
        assert resolved.task_id == task_id
        assert resolved.kind == "id"
        assert resolved.redirected_from is None
        assert resolved.project == PROJECT


def test_id_resolution_is_case_insensitive():
    with workspace() as (runner, db_path):
        task_id = _add(runner, "A task")
        conn = get_connection(db_path)
        try:
            assert resolve_target(conn, task_id.upper()).task_id == task_id
            assert resolve_target(conn, f"  {task_id}  ").task_id == task_id
        finally:
            conn.close()


def test_moved_task_resolves_through_its_alias_and_reports_the_redirect():
    with workspace() as (runner, db_path):
        task_id = _add(runner, "Task that moves")
        _run(runner, "project", "add", "elsewhere", "--prefix", "el")
        _run(runner, "move", task_id, "elsewhere", "--yes")

        conn = get_connection(db_path)
        try:
            resolved = resolve_target(conn, task_id)
        finally:
            conn.close()
        assert resolved.task_id != task_id
        assert resolved.redirected_from == task_id


def test_unknown_task_id_reports_it_is_not_found():
    with workspace() as (runner, db_path):
        _add(runner, "A task")
        conn = get_connection(db_path)
        try:
            with pytest.raises(TargetResolutionError) as excinfo:
                resolve_target(conn, "vr-9999")
        finally:
            conn.close()
        assert "vr-9999" in str(excinfo.value)
        assert "not found" in str(excinfo.value)


def test_unknown_word_lists_the_supported_targets():
    with workspace() as (runner, db_path):
        _add(runner, "A task")
        conn = get_connection(db_path)
        try:
            with pytest.raises(TargetResolutionError) as excinfo:
                resolve_target(conn, "whatever")
        finally:
            conn.close()
        message = str(excinfo.value)
        assert "whatever" in message
        for target in KNOWN_TARGETS:
            assert target in message


def test_next_is_explicitly_not_a_reading_target():
    with workspace() as (runner, db_path):
        _add(runner, "A task")
        conn = get_connection(db_path)
        try:
            with pytest.raises(TargetResolutionError) as excinfo:
                resolve_target(conn, "next")
        finally:
            conn.close()
        assert "queue" in str(excinfo.value)


def test_resolution_works_on_a_readonly_connection():
    with workspace() as (runner, db_path):
        task_id = _add(runner, "A task")
        conn = open_readonly(db_path)
        try:
            assert resolve_task_id(conn, task_id).task_id == task_id
            assert resolve_latest(conn, project=PROJECT).task_id == task_id
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# latest
# ---------------------------------------------------------------------------


def test_latest_returns_the_most_recently_created_task_in_the_project():
    with workspace() as (runner, db_path):
        _add(runner, "Older")
        newest = _add(runner, "Newer")
        _add(runner, "Other project", project="sideline", prefix="sl")

        conn = get_connection(db_path)
        try:
            resolved = resolve_latest(conn, project=PROJECT)
        finally:
            conn.close()
        assert resolved.task_id == newest
        assert resolved.kind == "latest"
        assert resolved.project == PROJECT


def test_latest_global_widens_to_every_project():
    with workspace() as (runner, db_path):
        _add(runner, "In the scoped project")
        newest = _add(runner, "In another project", project="sideline", prefix="sl")

        conn = get_connection(db_path)
        try:
            scoped = resolve_latest(conn, project=PROJECT)
            widened = resolve_latest(conn, scope_global=True)
        finally:
            conn.close()
        assert scoped.task_id != newest
        assert widened.task_id == newest
        assert widened.project is None


def test_latest_breaks_ties_on_task_id_not_string_order():
    """vr-10 is newer than vr-9 even though it sorts earlier as a string."""
    with workspace() as (runner, db_path):
        ids = [_add(runner, f"Task {n}") for n in range(1, 11)]
        _set_created_at(db_path, ids, "2026-07-21T09:00:00.000000")

        conn = get_connection(db_path)
        try:
            resolved = resolve_latest(conn, project=PROJECT)
        finally:
            conn.close()
        assert resolved.task_id == f"{PREFIX}-10"
        assert max(ids) == f"{PREFIX}-9"  # the answer string ordering would give


def test_latest_uses_the_cwd_detected_project(tmp_path, monkeypatch):
    with workspace() as (runner, db_path):
        scoped = _add(runner, "In the detected project")
        _add(runner, "Newer, but elsewhere", project="sideline", prefix="sl")

        (tmp_path / "project-config.yaml").write_text(f"repo: {PROJECT}\n")
        monkeypatch.chdir(tmp_path)

        conn = get_connection(db_path)
        try:
            resolved = resolve_target(conn, "latest")
        finally:
            conn.close()
        assert resolved.task_id == scoped
        assert resolved.project == PROJECT


def test_latest_without_a_detected_project_says_how_to_widen(tmp_path, monkeypatch):
    with workspace() as (runner, db_path):
        _add(runner, "A task")
        monkeypatch.chdir(tmp_path)

        conn = get_connection(db_path)
        try:
            with pytest.raises(TargetResolutionError) as excinfo:
                resolve_target(conn, "latest")
        finally:
            conn.close()
        assert "--global" in str(excinfo.value)


def test_latest_in_an_empty_project_reports_no_tasks():
    with workspace() as (runner, db_path):
        _add(runner, "A task")
        conn = get_connection(db_path)
        try:
            with pytest.raises(TargetResolutionError) as excinfo:
                resolve_latest(conn, project="nothing-here")
        finally:
            conn.close()
        assert "No tasks" in str(excinfo.value)


# ---------------------------------------------------------------------------
# focus
# ---------------------------------------------------------------------------


def test_focus_resolves_the_focused_task(tmp_path, monkeypatch):
    with workspace() as (runner, db_path):
        task_id = _add(runner, "The focused task")
        _set_focus(tmp_path, db_path, task_id)
        monkeypatch.chdir(tmp_path)

        conn = get_connection(db_path)
        try:
            resolved = resolve_target(conn, "focus")
        finally:
            conn.close()
        assert resolved.task_id == task_id
        assert resolved.kind == "focus"


def test_empty_target_means_focus(tmp_path, monkeypatch):
    with workspace() as (runner, db_path):
        task_id = _add(runner, "The focused task")
        _set_focus(tmp_path, db_path, task_id)
        monkeypatch.chdir(tmp_path)

        conn = get_connection(db_path)
        try:
            assert resolve_target(conn, "").task_id == task_id
            assert resolve_target(conn, None).task_id == task_id
        finally:
            conn.close()


def test_focus_unset_says_how_to_set_it(tmp_path, monkeypatch):
    with workspace() as (runner, db_path):
        _add(runner, "A task")
        monkeypatch.chdir(tmp_path)

        conn = get_connection(db_path)
        try:
            with pytest.raises(TargetResolutionError) as excinfo:
                resolve_focus(conn)
        finally:
            conn.close()
        assert "bloon focus" in str(excinfo.value)


def test_deleting_a_focused_task_clears_focus(tmp_path, monkeypatch):
    with workspace() as (runner, db_path):
        task_id = _add(runner, "A task")
        _set_focus(tmp_path, db_path, task_id)
        monkeypatch.chdir(tmp_path)

        conn = get_connection(db_path)
        try:
            from bloon.db import delete_task

            assert delete_task(conn, task_id)
            with pytest.raises(TargetResolutionError) as excinfo:
                resolve_focus(conn)
        finally:
            conn.close()
        assert "No focus task" in str(excinfo.value)


# ---------------------------------------------------------------------------
# parent / umbrella / root
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("target", ["parent", "umbrella"])
def test_parent_and_umbrella_resolve_to_the_immediate_parent(target):
    with workspace() as (runner, db_path):
        root = _add(runner, "Root")
        mid = _add(runner, "Middle", "--parent", root)
        leaf = _add(runner, "Leaf", "--parent", mid)

        conn = get_connection(db_path)
        try:
            resolved = resolve_target(conn, target, base_task_id=leaf)
        finally:
            conn.close()
        assert resolved.task_id == mid
        assert resolved.kind == "parent"
        assert resolved.base_task_id == leaf


def test_root_resolves_to_the_topmost_ancestor():
    with workspace() as (runner, db_path):
        root = _add(runner, "Root")
        mid = _add(runner, "Middle", "--parent", root)
        leaf = _add(runner, "Leaf", "--parent", mid)

        conn = get_connection(db_path)
        try:
            resolved = resolve_target(conn, "root", base_task_id=leaf)
        finally:
            conn.close()
        assert resolved.task_id == root
        assert resolved.kind == "root"


def test_root_of_a_top_level_task_is_itself():
    with workspace() as (runner, db_path):
        task_id = _add(runner, "Top level")
        conn = get_connection(db_path)
        try:
            assert resolve_root(conn, task_id).task_id == task_id
        finally:
            conn.close()


def test_parent_of_a_top_level_task_is_an_error():
    with workspace() as (runner, db_path):
        task_id = _add(runner, "Top level")
        conn = get_connection(db_path)
        try:
            with pytest.raises(TargetResolutionError) as excinfo:
                resolve_parent(conn, task_id)
        finally:
            conn.close()
        assert task_id in str(excinfo.value)
        assert "no parent" in str(excinfo.value)


def test_root_survives_a_parent_cycle():
    with workspace() as (runner, db_path):
        first = _add(runner, "Cycle A")
        second = _add(runner, "Cycle B", "--parent", first)
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE tasks SET parent_id = ? WHERE id = ?", (second, first))
        conn.commit()
        conn.close()

        conn = get_connection(db_path)
        try:
            resolved = resolve_root(conn, second)
        finally:
            conn.close()
        assert resolved.task_id in {first, second}


def test_relative_target_defaults_to_the_focus_task(tmp_path, monkeypatch):
    with workspace() as (runner, db_path):
        root = _add(runner, "Root")
        child = _add(runner, "Child", "--parent", root)
        _set_focus(tmp_path, db_path, child)
        monkeypatch.chdir(tmp_path)

        conn = get_connection(db_path)
        try:
            assert resolve_target(conn, "parent").task_id == root
            assert resolve_target(conn, "root").task_id == root
        finally:
            conn.close()


def test_relative_target_without_a_base_or_focus_says_so(tmp_path, monkeypatch):
    with workspace() as (runner, db_path):
        _add(runner, "A task")
        monkeypatch.chdir(tmp_path)

        conn = get_connection(db_path)
        try:
            with pytest.raises(TargetResolutionError) as excinfo:
                resolve_target(conn, "umbrella")
        finally:
            conn.close()
        message = str(excinfo.value)
        assert "umbrella" in message
        assert "bloon focus" in message


def test_relative_target_with_an_unknown_base_reports_the_base():
    with workspace() as (runner, db_path):
        _add(runner, "A task")
        conn = get_connection(db_path)
        try:
            with pytest.raises(TargetResolutionError) as excinfo:
                resolve_parent(conn, "vr-9999")
        finally:
            conn.close()
        assert "vr-9999" in str(excinfo.value)
