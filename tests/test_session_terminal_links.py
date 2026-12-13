"""Session links never newly point at a terminal task; existing links survive."""

import json
from contextlib import closing

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.db import (
    TerminalTaskLinkError,
    create_project,
    create_session,
    create_task,
    end_session,
    get_activity,
    get_connection,
    get_session,
    init_db,
    register_session,
    update_session,
)


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "test.db"
    with closing(get_connection(path)) as conn:
        init_db(conn)
        create_project(conn, "product", "pd")
        create_task(conn, "pd-1", "Finished task", "product")
        create_task(conn, "pd-2", "Open task", "product")
        conn.execute("UPDATE tasks SET status = 'done' WHERE id = 'pd-1'")
        conn.commit()
    return path


def _invoke(db_path, *args):
    return CliRunner(env={"BLOON_DB_PATH": str(db_path)}).invoke(main, list(args))


def test_session_update_refuses_a_terminal_task(db_path):
    with closing(get_connection(db_path)) as conn:
        create_session(conn, "first")

    result = _invoke(db_path, "session", "update", "first", "--task", "pd-1", "--json")

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "pd-1 is done" in json.loads(result.stderr)["error"]
    with closing(get_connection(db_path)) as conn:
        assert get_session(conn, "first")["task_id"] is None


def test_session_update_still_links_an_open_task(db_path):
    with closing(get_connection(db_path)) as conn:
        create_session(conn, "first")

    result = _invoke(db_path, "session", "update", "first", "--task", "pd-2", "--json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["task_id"] == "pd-2"


def test_update_session_refuses_a_terminal_task_in_the_database_operation(db_path):
    with closing(get_connection(db_path)) as conn:
        create_session(conn, "first", "pd-2")

        with pytest.raises(TerminalTaskLinkError, match="pd-1 is done"):
            update_session(conn, "first", task_id="pd-1", context_used_pct=5.0)

        assert not conn.in_transaction
        session = get_session(conn, "first")
        assert session["task_id"] == "pd-2"
        assert session["context_used_pct"] is None


def test_register_session_refuses_a_new_terminal_link(db_path):
    with closing(get_connection(db_path)) as conn:
        with pytest.raises(TerminalTaskLinkError):
            register_session(conn, "first", task_id="pd-1", worktree_root="/tmp/example")

        assert not conn.in_transaction
        assert get_session(conn, "first") is None
        assert get_activity(conn, "pd-1") == []


def test_existing_links_to_a_task_completed_later_are_preserved(db_path, tmp_path, monkeypatch):
    from bloon.cli.common import focus_root

    monkeypatch.chdir(tmp_path)
    root = str(focus_root())
    with closing(get_connection(db_path)) as conn:
        register_session(conn, "first", task_id="pd-2", worktree_root=root)
        conn.execute("UPDATE tasks SET status = 'done' WHERE id = 'pd-2'")
        conn.commit()

        session, created = register_session(conn, "first", task_id=None, worktree_root=root)
        assert not created
        assert session["task_id"] == "pd-2"

        # Field updates that keep the link, and ending the session, still work.
        assert update_session(conn, "first", task_id="pd-2", total_cost_usd=1.5)["task_id"] == (
            "pd-2"
        )
        assert end_session(conn, "first")["task_id"] == "pd-2"

    result = _invoke(db_path, "session", "start", "--session-id", "first", "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["task_id"] == "pd-2"
