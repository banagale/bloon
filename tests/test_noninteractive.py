"""Non-TTY runs must fail fast with a hint instead of prompting or aborting."""

import json
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.db import create_project, create_task_with_next_id, get_connection, get_task, init_db


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[CliRunner, sqlite3.Connection, Path]]:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        monkeypatch.chdir(root)
        monkeypatch.setattr("bloon.cli.common.stdin_is_interactive", lambda: False)
        runner = CliRunner(env={"BLOON_DB_PATH": str(root / "test.db"), "BLOON_AUTO_SYNC": "0"})
        with closing(get_connection(root / "test.db")) as conn:
            init_db(conn)
            yield runner, conn, root


def _task(conn: sqlite3.Connection, project: str, title: str) -> str:
    return create_task_with_next_id(conn, title, project)["id"]


def test_unknown_project_without_tty_names_prefix(env) -> None:
    runner, conn, _ = env
    result = runner.invoke(main, ["add", "Task", "-p", "example"])
    assert result.exit_code != 0
    assert "--prefix" in result.output
    assert get_project_or_none(conn, "example") is None


def get_project_or_none(conn: sqlite3.Connection, name: str):
    return conn.execute("SELECT * FROM projects WHERE name = ?", (name,)).fetchone()


@pytest.mark.parametrize("value", ["p1", "P0", "high", "urgent", "2", "critical", "low", "medium"])
def test_project_flag_that_looks_like_priority_suggests_priority(env, value: str) -> None:
    runner, conn, _ = env
    result = runner.invoke(main, ["add", "Task", "-p", value])
    assert result.exit_code != 0
    assert "--priority" in result.output
    assert get_project_or_none(conn, value) is None


def test_priority_hint_applies_even_with_a_tty(env, monkeypatch: pytest.MonkeyPatch) -> None:
    runner, _, _ = env
    monkeypatch.setattr("bloon.cli.common.stdin_is_interactive", lambda: True)
    result = runner.invoke(main, ["add", "Task", "-p", "p1"])
    assert result.exit_code != 0
    assert "--priority" in result.output


def test_registered_project_named_like_priority_is_not_blocked(env) -> None:
    runner, conn, _ = env
    create_project(conn, "high", "hi")
    result = runner.invoke(main, ["add", "Task", "-p", "high"])
    assert result.exit_code == 0, result.output


def test_queue_clear_without_tty_names_yes(env) -> None:
    runner, conn, _ = env
    create_project(conn, "example", "ex")
    task_id = _task(conn, "example", "Item")
    assert runner.invoke(main, ["queue", "add", task_id]).exit_code == 0
    result = runner.invoke(main, ["queue", "clear", "-p", "example"])
    assert result.exit_code != 0
    assert "--yes" in result.output
    assert runner.invoke(main, ["queue", "clear", "-p", "example", "--yes"]).exit_code == 0


def _setup_two_projects(conn: sqlite3.Connection) -> tuple[list[str], list[str]]:
    create_project(conn, "alpha", "al")
    create_project(conn, "beta", "be")
    a = [_task(conn, "alpha", f"A{i}") for i in range(3)]
    b = [_task(conn, "beta", f"B{i}") for i in range(2)]
    return a, b


def test_queue_positions_are_contiguous_per_view(env) -> None:
    runner, conn, _ = env
    a, b = _setup_two_projects(conn)
    runner.invoke(main, ["queue", "add", a[0], b[0], a[1], b[1], a[2]])
    runner.invoke(main, ["queue", "remove", a[0]])
    for project, expected in (("alpha", 2), ("beta", 2)):
        out = runner.invoke(main, ["queue", "list", "-p", project, "--json"])
        positions = [i["position"] for i in json.loads(out.output)]
        assert positions == list(range(expected))
    out = runner.invoke(main, ["queue", "list", "--global", "--json"])
    assert [i["position"] for i in json.loads(out.output)] == [0, 1, 2, 3]


def test_queue_move_top_and_bottom_use_view_positions(env) -> None:
    runner, conn, _ = env
    a, b = _setup_two_projects(conn)
    runner.invoke(main, ["queue", "add", a[0], b[0], a[1], a[2]])

    def order(project: str) -> list[str]:
        out = runner.invoke(main, ["queue", "list", "-p", project, "--json"])
        return [i["task_id"] for i in json.loads(out.output)]

    # Move resolves its view from cwd or global; use global positions here.
    result = runner.invoke(main, ["queue", "move", a[2], "--top"])
    assert result.exit_code == 0, result.output
    assert order("alpha") == [a[2], a[0], a[1]]
    result = runner.invoke(main, ["queue", "move", a[2], "--bottom"])
    assert result.exit_code == 0, result.output
    assert order("alpha") == [a[0], a[1], a[2]]
    assert order("beta") == [b[0]]
    assert runner.invoke(main, ["queue", "move", a[0], "--top", "--bottom"]).exit_code != 0


def test_queue_add_of_other_project_task_says_which_queue(env) -> None:
    runner, conn, root = env
    a, b = _setup_two_projects(conn)
    (root / "project-config.yaml").write_text("schema_version: 1\nrepo: alpha\n")
    result = runner.invoke(main, ["queue", "add", b[0]])
    assert result.exit_code == 0, result.output
    assert "beta" in result.output
    assert "queue list -p beta" in result.output
    listed = runner.invoke(main, ["queue", "list", "--json"])
    assert json.loads(listed.output) == []


def test_init_binds_to_project_registered_at_path(env) -> None:
    runner, conn, root = env
    create_project(conn, "alpha", "al")
    runner.invoke(main, ["project", "set-path", "alpha", str(root)])
    result = runner.invoke(main, ["init", "--yes", "--no-focus"])
    assert result.exit_code == 0, result.output
    assert "repo: alpha" in (root / "project-config.yaml").read_text()
    names = [r[0] for r in conn.execute("SELECT name FROM projects")]
    assert names == ["alpha"]


def test_set_path_without_config_explains_detection(env) -> None:
    runner, conn, root = env
    create_project(conn, "alpha", "al")
    result = runner.invoke(main, ["project", "set-path", "alpha", str(root)])
    assert "project-config.yaml" in result.output
    assert "bloon init" in result.output


def test_other_confirmations_name_their_flag(env) -> None:
    runner, conn, _ = env
    create_project(conn, "alpha", "al")
    result = runner.invoke(main, ["project", "delete", "alpha"])
    assert result.exit_code != 0
    assert "--yes" in result.output


def test_delete_without_tty_names_force(env) -> None:
    runner, conn, _ = env
    create_project(conn, "alpha", "al")
    task_id = _task(conn, "alpha", "Item")
    result = runner.invoke(main, ["delete", task_id])
    assert result.exit_code != 0
    assert "--force" in result.output
    assert get_task(conn, task_id) is not None
    assert runner.invoke(main, ["delete", task_id, "--yes"]).exit_code == 0
    assert get_task(conn, task_id) is None


def test_queue_clear_json_still_requires_yes(env) -> None:
    runner, conn, _ = env
    create_project(conn, "example", "ex")
    task_id = _task(conn, "example", "Item")
    runner.invoke(main, ["queue", "add", task_id])
    result = runner.invoke(main, ["queue", "clear", "-p", "example", "--json"])
    assert result.exit_code != 0
    assert "--yes" in result.output
    assert (
        runner.invoke(main, ["queue", "clear", "-p", "example", "--json", "--yes"]).exit_code == 0
    )


def test_summary_output_option_chooses_path(env) -> None:
    runner, conn, root = env
    create_project(conn, "example", "ex")
    task_id = _task(conn, "example", "Item")
    target = root / "out" / "notes.md"
    result = runner.invoke(main, ["summary", task_id, "--output", str(target)])
    assert result.exit_code == 0, result.output
    assert target.exists()
    folder = root / "dir"
    folder.mkdir()
    assert runner.invoke(main, ["summary", task_id, "-o", str(folder)]).exit_code == 0
    assert list(folder.glob("session-summary-*.md"))


def test_time_reports_elapsed_session_time(env) -> None:
    runner, conn, _ = env
    create_project(conn, "example", "ex")
    task_id = _task(conn, "example", "Item")
    assert runner.invoke(main, ["session", "start", task_id, "--session-id", "s1"]).exit_code == 0
    conn.execute("UPDATE sessions SET started_at = ? WHERE id = 's1'", ("2026-01-01T10:00:00",))
    conn.commit()
    active = json.loads(runner.invoke(main, ["time", task_id, "--json"]).output)
    assert active["total_seconds"] == 0
    assert active["active_seconds"] > 3600
    conn.execute("UPDATE sessions SET ended_at = ? WHERE id = 's1'", ("2026-01-01T10:02:05",))
    conn.commit()
    done = json.loads(runner.invoke(main, ["time", task_id, "--json"]).output)
    assert done["total_seconds"] == 125
    assert done["total_formatted"] == "2m"


def test_status_explains_claims_remaining_after_unfocus(env) -> None:
    runner, conn, root = env
    create_project(conn, "example", "ex")
    task_id = _task(conn, "example", "Item")
    (root / "project-config.yaml").write_text("schema_version: 1\nrepo: example\n")
    assert runner.invoke(main, ["focus", task_id]).exit_code == 0
    assert runner.invoke(main, ["unfocus"]).exit_code == 0
    result = runner.invoke(main, ["status"])
    assert "Claimed tasks" in result.output
    assert "unfocus does not release" in result.output
