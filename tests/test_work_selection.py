"""Work selection agrees across status next, suggest, queue next and start-gather.

One fixture covers nested umbrellas, blocked, deferred, active-child,
focused-elsewhere and cross-project cases, and every command must agree on
which tasks are eligible.
"""

import json
import os
import shutil
import sqlite3
import stat
from datetime import date, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.db import (
    add_link,
    create_project,
    create_task,
    get_connection,
    init_db,
    queue_add,
    set_focus,
)

needs_jq = pytest.mark.skipif(shutil.which("jq") is None, reason="start-gather.sh needs jq")
needs_bloon = pytest.mark.skipif(
    shutil.which("bloon") is None, reason="start-gather.sh calls bloon on PATH"
)

# Queue order, with the task each queue item should yield (None = nothing).
QUEUED = {
    "fi-4": None,  # blocked by fi-5
    "fi-6": None,  # deferred
    "fi-7": None,  # its only child is in progress
    "fi-9": None,  # focused in another worktree
    "se-1": "se-1",  # another project, outside a first-project scope
    "fi-1": "fi-3",  # umbrella -> nested umbrella fi-2 -> ready leaf fi-3
}
READY_FIRST = {"fi-3", "fi-5"}


def _fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> sqlite3.Connection:
    db_path = tmp_path / "selection.db"
    monkeypatch.setenv("BLOON_DB_PATH", str(db_path))
    conn = get_connection(db_path)
    init_db(conn)
    create_project(conn, "first", "fi")
    create_project(conn, "second", "se")
    create_project(conn, "empty", "em")

    later = (date.today() + timedelta(days=30)).isoformat()
    create_task(conn, "fi-1", "Umbrella", "first", priority=3)
    create_task(conn, "fi-2", "Nested umbrella", "first", priority=3, parent_id="fi-1")
    create_task(conn, "fi-3", "Deep leaf", "first", priority=3, parent_id="fi-2")
    create_task(conn, "fi-4", "Blocked leaf", "first", priority=0)
    create_task(conn, "fi-5", "Blocker", "first", priority=2)
    add_link(conn, "fi-5", "blocks", "fi-4")
    create_task(conn, "fi-6", "Deferred leaf", "first", priority=0, defer=later)
    create_task(conn, "fi-7", "Active parent", "first", priority=0)
    create_task(conn, "fi-8", "Active child", "first", status="in_progress", parent_id="fi-7")
    create_task(conn, "fi-9", "Focused elsewhere", "first", priority=0)
    create_task(conn, "se-1", "Other project", "second", priority=0)
    for task_id in QUEUED:
        queue_add(conn, task_id)

    current = tmp_path / "current"
    other = tmp_path / "other"
    current.mkdir()
    other.mkdir()
    set_focus(conn, current, "fi-1")
    set_focus(conn, other, "fi-9")
    conn.commit()
    monkeypatch.chdir(current)
    return conn


def _invoke(*args: str) -> object:
    result = CliRunner().invoke(main, list(args))
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def _ids(rows: list[dict]) -> list[str]:
    return [row["id"] for row in rows]


def test_commands_agree_on_eligible_tasks(tmp_path, monkeypatch):
    _fixture(tmp_path, monkeypatch)

    assert _invoke("queue", "next", "-p", "first", "--json")["id"] == "fi-3"
    status = _invoke("status", "-p", "first", "--json")
    assert status["queue"]["next"]["id"] == "fi-3"
    # Status still lists the raw queue rows; only "next" applies eligibility.
    assert status["queue"]["items"][0]["task_id"] == "fi-4"

    ready = _invoke("ready", "-p", "first", "--json")
    assert set(_ids(ready)) == READY_FIRST

    suggestions = _invoke("suggest", "-p", "first", "--json", "--limit", "10")
    assert set(_ids(suggestions)) == READY_FIRST
    assert suggestions[0]["id"] == "fi-3"
    assert suggestions[0]["reason"] == "next in queue (subtask of fi-1)"


def test_global_selection_includes_other_projects_but_not_ineligible_tasks(tmp_path, monkeypatch):
    _fixture(tmp_path, monkeypatch)

    assert _invoke("queue", "next", "--global", "--json")["id"] == "se-1"
    assert _invoke("status", "--global", "--json")["queue"]["next"]["id"] == "se-1"
    suggestions = _invoke("suggest", "--global", "--json", "--limit", "10")
    assert _ids(suggestions)[:2] == ["se-1", "fi-3"]
    assert set(_ids(suggestions)) == READY_FIRST | {"se-1"}
    assert not {"fi-4", "fi-6", "fi-7", "fi-8", "fi-9"} & set(_ids(suggestions))


def test_focused_elsewhere_is_excluded_for_an_explicit_other_project(tmp_path, monkeypatch):
    _fixture(tmp_path, monkeypatch)
    # The cwd belongs to no project; -p still skips work focused elsewhere.
    for command in (("ready",), ("suggest",)):
        rows = _invoke(*command, "-p", "first", "--json")
        assert "fi-9" not in _ids(rows)


def test_nothing_eligible_in_the_queue_gives_no_next(tmp_path, monkeypatch):
    conn = _fixture(tmp_path, monkeypatch)
    conn.execute("DELETE FROM work_queue WHERE task_id = 'fi-1'")
    conn.commit()

    assert _invoke("queue", "next", "-p", "first", "--json") == {"next": None}
    assert _invoke("status", "-p", "first", "--json")["queue"]["next"] is None
    suggestions = _invoke("suggest", "-p", "first", "--json")
    assert not any("queue" in row["reason"] for row in suggestions)


def _gather(tmp_path: Path, *args: str) -> dict:
    result = CliRunner().invoke(main, ["start-gather", str(tmp_path / "current"), *args])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


@needs_jq
@needs_bloon
def test_gather_suggestions_match_suggest(tmp_path, monkeypatch):
    _fixture(tmp_path, monkeypatch)

    data = _gather(tmp_path, "--bloon", "--project", "first")
    assert data["errors"] == []
    assert data["project"] == {"requested": "first", "used": "first", "resolution": "registered"}
    assert _ids(data["suggestions"]) == _ids(_invoke("suggest", "-p", "first", "--json"))
    assert [row["task_id"] for row in data["queue"]] == [k for k in QUEUED if k != "se-1"]
    assert data["focus"]["task_id"] == "fi-1"
    # P0 alerts stay global and separate from the scoped fields.
    assert {row["id"] for row in data["p0_alerts"]} == {"fi-4", "fi-6", "fi-7", "fi-9", "se-1"}


@needs_jq
@needs_bloon
def test_explicit_empty_project_stays_selected_when_focus_is_elsewhere(tmp_path, monkeypatch):
    _fixture(tmp_path, monkeypatch)

    data = _gather(tmp_path, "--bloon", "--project", "empty")
    assert data["errors"] == []
    assert data["project"] == {"requested": "empty", "used": "empty", "resolution": "registered"}
    assert data["queue"] == []
    assert data["suggestions"] == []
    assert data["recent_created"] == []
    # Focus is reported, but it does not change the selected project.
    assert data["focus"]["task_id"] == "fi-1"


@needs_jq
@needs_bloon
def test_unregistered_name_resolves_through_focus(tmp_path, monkeypatch):
    _fixture(tmp_path, monkeypatch)

    data = _gather(tmp_path, "--bloon", "--project", "first-repo")
    assert data["project"] == {"requested": "first-repo", "used": "first", "resolution": "focus"}
    assert _ids(data["suggestions"]) == _ids(_invoke("suggest", "-p", "first", "--json"))


def _failing_bloon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_on: str) -> None:
    """Put a bloon wrapper first on PATH that fails one subcommand."""
    real = shutil.which("bloon")
    assert real is not None
    shim = tmp_path / "shim-bin"
    shim.mkdir()
    wrapper = shim / "bloon"
    wrapper.write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = "{fail_on}" ]; then echo "synthetic {fail_on} failure" >&2; exit 3; fi\n'
        f'exec "{real}" "$@"\n'
    )
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{shim}{os.pathsep}{os.environ['PATH']}")


@needs_jq
@needs_bloon
def test_failed_query_is_distinct_from_empty_result(tmp_path, monkeypatch):
    _fixture(tmp_path, monkeypatch)
    _failing_bloon(tmp_path, monkeypatch, "suggest")

    data = _gather(tmp_path, "--bloon", "--project", "empty")
    assert data["suggestions"] is None
    assert data["errors"] == [{"field": "suggestions", "message": "synthetic suggest failure"}]
    # A successful empty result in the same run stays an empty array.
    assert data["queue"] == []


@needs_jq
@needs_bloon
def test_failed_project_lookup_keeps_the_explicit_project(tmp_path, monkeypatch):
    _fixture(tmp_path, monkeypatch)
    _failing_bloon(tmp_path, monkeypatch, "project")

    data = _gather(tmp_path, "--bloon", "--project", "empty")
    assert data["project"] == {"requested": "empty", "used": "empty", "resolution": "unverified"}
    assert data["errors"] == [{"field": "project", "message": "synthetic project failure"}]
    assert data["suggestions"] == []


@needs_jq
@needs_bloon
def test_gather_runs_every_scoped_query_in_the_supplied_root(tmp_path, monkeypatch):
    _fixture(tmp_path, monkeypatch)
    expected = _ids(_invoke("suggest", "-p", "first", "--json", "--limit", "5"))
    # From the other worktree, fi-9 is its own focus and so eligible there.
    monkeypatch.chdir(tmp_path / "other")
    assert "fi-9" in _ids(_invoke("suggest", "-p", "first", "--json", "--limit", "5"))

    data = _gather(tmp_path, "--bloon", "--project", "first")
    assert data["errors"] == []
    assert data["focus"]["task_id"] == "fi-1"
    assert _ids(data["suggestions"]) == expected


def _scripted_bloon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, body: str):
    """Put a bloon wrapper first on PATH that prints BODY for one subcommand."""
    real = shutil.which("bloon")
    assert real is not None
    shim = tmp_path / "shim-bin"
    shim.mkdir()
    wrapper = shim / "bloon"
    wrapper.write_text(
        "#!/bin/sh\n"
        f"if [ \"$1\" = \"{command}\" ]; then printf '%s' '{body}'; exit 0; fi\n"
        f'exec "{real}" "$@"\n'
    )
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{shim}{os.pathsep}{os.environ['PATH']}")


@needs_jq
@needs_bloon
@pytest.mark.parametrize(
    "body",
    [
        "not json",
        '{"current_focus": "fi-1"} {"current_focus": "fi-1"}',
        "[]",
        '{"current_focus": 7}',
    ],
)
def test_malformed_focus_status_is_reported(tmp_path, monkeypatch, body):
    _fixture(tmp_path, monkeypatch)
    _scripted_bloon(tmp_path, monkeypatch, "status", body)

    data = _gather(tmp_path, "--bloon", "--project", "first")
    assert data["focus"] == {"task_id": None, "task_json": None}
    assert [error["field"] for error in data["errors"]] == ["focus"]


@needs_jq
@needs_bloon
def test_more_than_one_json_document_is_a_failed_query(tmp_path, monkeypatch):
    _fixture(tmp_path, monkeypatch)
    _scripted_bloon(tmp_path, monkeypatch, "suggest", "[] []")

    data = _gather(tmp_path, "--bloon", "--project", "first")
    assert data["suggestions"] is None
    assert [error["field"] for error in data["errors"]] == ["suggestions"]
