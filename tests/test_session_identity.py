"""Session time, registration and recovery scope."""

import json
import time
from datetime import UTC, datetime, timedelta

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.cli.common import focus_root
from bloon.db import (
    create_project,
    create_task,
    get_active_session_for_task,
    get_activity,
    get_connection,
    get_focus,
    get_interrupted_sessions,
    get_session,
    get_total_session_time,
    init_db,
    list_sessions,
    parse_session_time,
    set_focus,
    update_task,
)

# Etc/GMT+8 is UTC-8: POSIX inverts the sign of Etc zone names.
NON_UTC_ZONES = ["Etc/GMT+8", "Asia/Tokyo"]


@pytest.fixture
def timezone(monkeypatch):
    """Switch the process timezone for one test, restoring it afterwards."""

    def switch(name):
        monkeypatch.setenv("TZ", name)
        time.tzset()

    yield switch
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """Two worktrees and an isolated database, with the first as cwd."""
    db_path = tmp_path / "sessions.db"
    monkeypatch.setenv("BLOON_DB_PATH", str(db_path))
    first, second = tmp_path / "first", tmp_path / "second"
    for root in (first, second):
        (root / ".git").mkdir(parents=True)
    conn = get_connection(db_path)
    init_db(conn)
    create_project(conn, "example", "ex")
    for index in range(1, 4):
        create_task(conn, f"ex-{index}", f"Task {index}", "example")
    conn.commit()
    monkeypatch.chdir(first)
    yield conn, first, second
    conn.close()


def _invoke(*args):
    return CliRunner().invoke(main, list(args))


def _start(root, session_id):
    result = _invoke("hook", "session-start", "--session-id", session_id, "--cwd", str(root))
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def _checked(*args):
    result = _invoke("session", "check", *args, "--json")
    assert result.exit_code == 0, result.output
    return [row["session_id"] for row in json.loads(result.output)["sessions"]]


def _status_sessions(*args):
    result = _invoke("status", *args, "--json")
    assert result.exit_code == 0, result.output
    return [row["session_id"] for row in json.loads(result.output)["interrupted_sessions"]]


def _focus(conn, root):
    row = get_focus(conn, focus_root(root))
    return row["task_id"] if row else None


def _backdate(conn, session_id, started):
    conn.execute("UPDATE sessions SET started_at = ? WHERE id = ?", (started, session_id))
    conn.commit()


@pytest.mark.parametrize("zone", NON_UTC_ZONES)
def test_fresh_session_in_non_utc_zone_is_not_interrupted(workspace, timezone, zone):
    conn, first, _ = workspace
    timezone(zone)
    set_focus(conn, focus_root(first), "ex-1")
    conn.commit()

    data = _start(first, "fresh-session")
    assert data["session_started"] is True
    stored = get_session(conn, "fresh-session")
    assert parse_session_time(stored["started_at"]).utcoffset() == timedelta(0)
    assert get_interrupted_sessions(conn) == []
    assert _checked("--global") == []
    assert _status_sessions("--global") == []

    # A second session start in the same root does not report the first one.
    assert _start(first, "other-session")["interrupted_sessions"] == []

    ended = _invoke("session", "end", "fresh-session", "--json")
    assert ended.exit_code == 0, ended.output
    record = json.loads(ended.output)
    duration = parse_session_time(record["ended_at"]) - parse_session_time(record["started_at"])
    assert timedelta(0) <= duration < timedelta(minutes=1)
    assert 0 <= get_total_session_time(conn, "ex-1") < 60


def test_mixed_legacy_and_utc_sessions_order_by_actual_time(workspace, timezone):
    conn, first, _ = workspace
    timezone("Etc/GMT+8")  # UTC-8
    root = str(focus_root(first))
    # Legacy 09:00 local is 17:00 UTC, later than the 16:30 UTC session, though
    # it sorts first as text.
    for session_id, started in (
        ("legacy-later", "2026-01-05T09:00:00"),
        ("utc-earlier", "2026-01-05T16:30:00+00:00"),
    ):
        conn.execute(
            "INSERT INTO sessions (id, task_id, started_at, worktree_root) "
            "VALUES (?, 'ex-1', ?, ?)",
            (session_id, started, root),
        )
    conn.commit()

    assert [s["id"] for s in list_sessions(conn)] == ["legacy-later", "utc-earlier"]
    assert [s["id"] for s in list_sessions(conn, limit=1)] == ["legacy-later"]
    assert get_active_session_for_task(conn, "ex-1")["id"] == "legacy-later"
    listed = _invoke("session", "list", "--limit", "1", "--json")
    assert listed.exit_code == 0, listed.output
    assert [s["id"] for s in json.loads(listed.output)] == ["legacy-later"]


@pytest.mark.parametrize("zone", NON_UTC_ZONES)
def test_legacy_naive_timestamps_are_machine_local(workspace, timezone, zone):
    conn, first, _ = workspace
    timezone(zone)
    root = str(focus_root(first))
    local_now = datetime.now()
    rows = [
        ("legacy-fresh", local_now - timedelta(minutes=30), None),
        ("legacy-old", local_now - timedelta(hours=2), None),
        ("legacy-ended", local_now - timedelta(hours=3), local_now - timedelta(hours=1)),
    ]
    for session_id, started, ended in rows:
        conn.execute(
            "INSERT INTO sessions (id, task_id, started_at, ended_at, worktree_root) "
            "VALUES (?, 'ex-1', ?, ?, ?)",
            (session_id, started.isoformat(), ended.isoformat() if ended else None, root),
        )
    conn.commit()

    assert parse_session_time(rows[0][1].isoformat()) == rows[0][1].astimezone()
    assert [s["id"] for s in get_interrupted_sessions(conn, worktree_root=root)] == ["legacy-old"]
    assert _checked() == ["legacy-old"]
    assert get_total_session_time(conn, "ex-1") == 2 * 3600

    # A new aware end time on a legacy naive start measures the real interval.
    ended = _invoke("session", "end", "legacy-old", "--json")
    assert ended.exit_code == 0, ended.output
    assert 0 <= get_total_session_time(conn, "ex-1") - 4 * 3600 < 60
    stored = conn.execute("SELECT started_at FROM sessions WHERE id = 'legacy-old'").fetchone()
    assert stored["started_at"] == rows[1][1].isoformat()


def test_repeated_hook_registration_keeps_start_and_link(workspace):
    conn, first, _ = workspace
    set_focus(conn, focus_root(first), "ex-1")
    conn.commit()

    first_start = _start(first, "repeated-session")
    assert first_start["session_started"] is True
    _backdate(conn, "repeated-session", "2000-01-01T00:00:00+00:00")
    original = get_session(conn, "repeated-session")

    # Focus moves before the session is resumed.
    set_focus(conn, focus_root(first), "ex-2")
    conn.commit()
    for _ in range(2):
        again = _start(first, "repeated-session")
        assert again["session_started"] is True
        assert "session_error" not in again

    assert get_session(conn, "repeated-session") == original
    assert original["task_id"] == "ex-1"
    started = [
        row
        for task in ("ex-1", "ex-2")
        for row in get_activity(conn, task, session_id="repeated-session")
        if row["event_type"] == "started"
    ]
    assert [(row["task_id"], row["event_type"]) for row in started] == [("ex-1", "started")]
    assert _focus(conn, first) == "ex-2"


def test_repeated_cli_registration_keeps_start_and_link(workspace):
    conn, first, _ = workspace
    created = _invoke("session", "start", "ex-1", "--session-id", "cli-session", "--json")
    assert created.exit_code == 0, created.output
    original = json.loads(created.output)

    again = _invoke("session", "start", "ex-2", "--session-id", "cli-session", "--json")
    assert again.exit_code == 0, again.output
    assert json.loads(again.output) == original
    assert get_session(conn, "cli-session")["task_id"] == "ex-1"
    assert [row["event_type"] for row in get_activity(conn, "ex-1", session_id="cli-session")] == [
        "started"
    ]
    assert get_activity(conn, "ex-2", session_id="cli-session") == []


def test_registration_from_another_root_is_refused(workspace, monkeypatch):
    conn, first, second = workspace
    assert _start(first, "rooted-session")["session_started"] is True
    original = get_session(conn, "rooted-session")

    moved = _start(second, "rooted-session")
    assert moved["session_started"] is False
    assert "another worktree" in moved["session_error"]

    monkeypatch.chdir(second)
    refused = _invoke("session", "start", "--session-id", "rooted-session", "--json")
    assert refused.exit_code != 0
    assert refused.stdout == ""
    assert "another worktree" in json.loads(refused.stderr)["error"]
    assert get_session(conn, "rooted-session") == original


def test_interruption_suggestions_default_to_current_worktree(workspace, monkeypatch):
    conn, first, second = workspace
    set_focus(conn, focus_root(first), "ex-1")
    set_focus(conn, focus_root(second), "ex-2")
    conn.commit()
    old = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    for session_id, task_id, root in [
        ("first-crash", "ex-3", first),
        ("second-crash", "ex-3", second),
    ]:
        conn.execute(
            "INSERT INTO sessions (id, task_id, started_at, worktree_root) VALUES (?, ?, ?, ?)",
            (session_id, task_id, old, str(focus_root(root))),
        )
    conn.commit()

    assert _checked("--task", "ex-3") == ["first-crash"]
    assert sorted(_checked("--global", "--task", "ex-3")) == ["first-crash", "second-crash"]
    assert _status_sessions("-p", "example") == ["first-crash"]
    assert sorted(_status_sessions("--global")) == ["first-crash", "second-crash"]

    startup = _start(second, "new-second-session")
    assert startup["task_id"] == "ex-2"
    assert startup["interrupted_sessions"] == []

    monkeypatch.chdir(second)
    assert _checked("--task", "ex-3") == ["second-crash"]

    # Suggestions never move focus in either worktree.
    assert _focus(conn, first) == "ex-1"
    assert _focus(conn, second) == "ex-2"
    assert get_session(conn, "new-second-session")["task_id"] == "ex-2"


@pytest.mark.parametrize("status", ["done", "archived", "closed"])
def test_terminal_tasks_are_never_linked_or_suggested(workspace, status):
    conn, first, _ = workspace
    root = focus_root(first)
    set_focus(conn, root, "ex-1")
    old = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    conn.execute(
        "INSERT INTO sessions (id, task_id, started_at, worktree_root) VALUES (?, 'ex-1', ?, ?)",
        ("terminal-crash", old, str(root)),
    )
    update_task(conn, "ex-1", status=status)
    conn.commit()

    assert get_interrupted_sessions(conn) == []
    assert _checked("--global") == []
    assert _status_sessions("--global") == []

    startup = _start(first, "after-terminal")
    assert startup["task_id"] is None
    assert startup["stale_focus_task"]["status"] == status
    assert startup["stored_focus"] == "ex-1"
    assert _focus(conn, first) == "ex-1"
    assert get_session(conn, "after-terminal")["task_id"] is None
    assert get_activity(conn, "ex-1", session_id="after-terminal") == []

    refused = _invoke("session", "start", "ex-1", "--session-id", "explicit-terminal", "--json")
    assert refused.exit_code != 0
    assert f"is {status}" in json.loads(refused.stderr)["error"]
    assert get_session(conn, "explicit-terminal") is None


def test_summary_reports_linked_session_time(workspace, tmp_path):
    conn, _, _ = workspace
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for index, minutes in enumerate((30, 45)):
        conn.execute(
            "INSERT INTO sessions (id, task_id, started_at, ended_at) VALUES (?, 'ex-1', ?, ?)",
            (
                f"linked-{index}",
                start.isoformat(),
                (start + timedelta(minutes=minutes)).isoformat(),
            ),
        )
    conn.commit()

    output = tmp_path / "summary.md"
    result = _invoke("summary", "ex-1", "--output", str(output))
    assert result.exit_code == 0, result.output
    text = output.read_text()
    assert "- Linked session time: 1h 15m (ended sessions, summed)" in text
    assert "focused time" not in text.lower()


def test_session_list_shows_local_start_time(workspace, timezone):
    conn, _, _ = workspace
    timezone("Etc/GMT+8")
    conn.execute(
        "INSERT INTO sessions (id, started_at) VALUES ('listed-session', ?)",
        ("2026-01-01T12:00:00+00:00",),
    )
    conn.commit()
    result = _invoke("session", "list")
    assert result.exit_code == 0, result.output
    assert "2026-01-01 04:00" in result.output
