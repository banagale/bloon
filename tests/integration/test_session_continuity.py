"""
Integration tests for session lifecycle and continuity.

Tests session start/end hooks and interrupted session detection.
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from click.testing import CliRunner

from bloon.cli import main


def _add_interruption(conn, session_id, task_id, root, hours_ago):
    conn.execute(
        "INSERT INTO sessions (id, task_id, started_at, worktree_root) "
        "VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now', ?), ?)",
        (session_id, task_id, f"-{hours_ago} hours", root),
    )


def _startup_data(workspace, session_id, *flags):
    result = CliRunner().invoke(
        main, ["hook", "session-start", "--cwd", str(workspace), "--session-id", session_id, *flags]
    )
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def _session_start_context(stdout):
    output = json.loads(stdout)["hookSpecificOutput"]
    assert output["hookEventName"] == "SessionStart"
    context = output["additionalContext"]
    assert 0 < len(context.encode("utf-8")) <= 700, context
    return context


def test_compact_projection_preserves_legacy_state_and_skips_enrichment(
    integration_env, monkeypatch
):
    from bloon import config, db, external_pm
    from bloon.cli.common import focus_cache_path

    env = integration_env
    conn = env.conn
    organizer = env.create_task("Organizer detail")
    focus = env.create_task("Focused detail " + "試" * 1000)
    db.update_task(conn, focus, parent_id=organizer, done_when="Criteria detail " * 100)
    db.add_comment(conn, focus, "Checkpoint detail " * 100)
    env.focus_task(focus)
    first_p0 = organizer
    db.update_task(conn, first_p0, priority=0, due="2099-01-01")
    for _ in range(5):
        db.update_task(conn, env.create_task("Priority detail", "other", "ot"), priority=0)
    p1 = env.create_task("Lower priority detail")
    db.update_task(conn, p1, priority=1)

    for index in range(4):
        _add_interruption(conn, f"prior-session-{index}", focus, env.worktree_root, 3 + index)
    _add_interruption(conn, "prior-wrong-task", p1, env.worktree_root, 2)
    _add_interruption(conn, "prior-wrong-root", focus, "/tmp/example/other", 2)
    db.queue_add(conn, organizer)
    for _ in range(6):
        db.queue_add(conn, env.create_task("Queue detail", "other", "ot"))
    conn.commit()
    legacy_path = env.tmp_path / "legacy.db"
    compact_path = env.tmp_path / "compact.db"
    for path in (legacy_path, compact_path):
        copied = db.get_connection(path)
        conn.backup(copied)
        copied.close()

    register = Mock(wraps=db.register_session)
    comments = Mock(wraps=db.get_comments)
    monkeypatch.setattr(db, "register_session", register)
    monkeypatch.setattr(db, "get_comments", comments)
    monkeypatch.setattr(config, "get_project_from_cwd", lambda: "test")
    monkeypatch.setattr(
        external_pm, "get_external_pm_config", lambda _: SimpleNamespace(pm_type="test")
    )
    unshadowed = Mock(return_value=SimpleNamespace(success=True, issues=[]))
    stale = Mock(return_value=SimpleNamespace(stale=[], skipped_count=0, error=None))
    monkeypatch.setattr(external_pm, "get_unshadowed_issues", unshadowed)
    monkeypatch.setattr(external_pm, "find_stale_shadows", stale)

    monkeypatch.setenv("BLOON_DB_PATH", str(legacy_path))
    legacy = _startup_data(env.tmp_path, "current-session", "--json")
    assert {"warnings", "stored_focus", "focus", "parent", "external_pm"} <= legacy.keys()
    assert legacy["ok"] and legacy["session_started"]
    assert legacy["stored_focus"] == legacy["task_id"] == focus
    assert legacy["focus"]["title"].endswith("試" * 1000)
    assert legacy["parent"]["id"] == organizer
    assert len(legacy["p0_tasks"]) == 3
    assert legacy["p1_suggestions"] == []
    assert [row["session_id"] for row in legacy["interrupted_sessions"]] == [
        "prior-session-0",
        "prior-session-1",
    ]
    assert legacy["interrupted_sessions"][0]["recent_comments"][0]["body"].startswith("Checkpoint")
    assert legacy["queue"]["count"] == 7
    assert len(legacy["queue"]["items"]) == 5
    assert legacy["queue"]["next"]["id"] == focus
    assert register.call_count == 1
    assert comments.call_count == 2
    assert unshadowed.call_count == stale.call_count == 1

    register.reset_mock()
    comments.reset_mock()
    unshadowed.reset_mock()
    stale.reset_mock()
    cache = focus_cache_path(env.worktree_root)
    legacy_cache = cache.read_bytes()
    cache.unlink()
    monkeypatch.setenv("BLOON_DB_PATH", str(compact_path))
    compact = _startup_data(env.tmp_path, "current-session", "--startup-context", "--json")
    context = compact.pop("startup_context")
    assert compact == {
        key: legacy[key] for key in ("ok", "session_id", "task_id", "session_started")
    }
    assert len(context.encode("utf-8")) <= 640
    assert f"bloon read {focus} --markdown" in context
    assert f"P0 {organizer} (5 omitted)" in context
    assert "bloon list --global --status open --priority 0 --include-parents" in context
    assert "Interrupted prior-session-0 (3 omitted)" in context
    assert "match exact session_id" in context
    assert f"bloon session check --task {focus} --json" in context
    assert f"Queue (6 omitted): next {focus}, queued {organizer}" in context
    assert "bloon queue list --global" in context
    assert "detail" not in context
    assert "P1" not in context
    assert register.call_count == 1
    comments.assert_not_called()
    unshadowed.assert_not_called()
    stale.assert_not_called()
    assert cache.read_bytes() == legacy_cache

    for path in (legacy_path, compact_path):
        copied = db.get_connection(path)
        session = db.get_session(copied, "current-session")
        assert session["task_id"] == focus
        assert session["worktree_root"] == env.worktree_root
        assert db.get_focus(copied, env.worktree_root)["task_id"] == focus
        activity = db.get_activity(copied, focus, session_id="current-session")
        assert [entry["event_type"] for entry in activity] == ["started"]
        copied.close()


def test_compact_fresh_start_counts_all_p1_rows(integration_env, monkeypatch):
    from bloon.db import update_task

    env = integration_env
    for _ in range(6):
        update_task(env.conn, env.create_task("Fresh start detail", "other", "ot"), priority=1)
    env.conn.commit()
    monkeypatch.setenv("BLOON_DB_PATH", env.env["BLOON_DB_PATH"])

    data = _startup_data(env.tmp_path, "new-session", "--startup-context")
    context = data["startup_context"]
    assert data["session_started"] is True
    assert data["task_id"] is None
    assert "No focused task." in context
    assert "P1 ot-1 (5 omitted)" in context
    assert "bloon list --global --status open --priority 1 --include-parents" in context
    assert "Fresh start detail" not in context


def test_compact_resume_links_the_full_task_and_finds_an_older_current_session(
    integration_env, monkeypatch
):
    env = integration_env
    monkeypatch.setenv("BLOON_DB_PATH", env.env["BLOON_DB_PATH"])
    task_id = env.create_task("Interrupted task")
    _add_interruption(env.conn, "resumed-session", None, env.worktree_root, 30)
    _add_interruption(env.conn, "prior-linked-session", task_id, env.worktree_root, 3)
    for index in range(21):
        _add_interruption(env.conn, f"newer-session-{index}", None, env.worktree_root, 1)
        env.conn.execute(
            "UPDATE sessions SET ended_at = strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now') "
            "WHERE id = ?",
            (f"newer-session-{index}",),
        )
    env.conn.commit()

    data = _startup_data(env.tmp_path, "resumed-session", "--startup-context")
    context = data["startup_context"]
    assert data["task_id"] is None
    assert "Interrupted prior-linked-session" in context
    assert f"bloon read {task_id} --markdown" in context
    assert "bloon session list --all --limit -1 --json" in context
    assert len(context.encode("utf-8")) <= 640

    runner = CliRunner()
    regular = runner.invoke(main, ["session", "list", "--all", "--json"])
    assert regular.exit_code == 0, regular.output
    assert all(row["id"] != "resumed-session" for row in json.loads(regular.output))
    lookup = runner.invoke(main, ["session", "list", "--all", "--limit", "-1", "--json"])
    assert lookup.exit_code == 0, lookup.output
    assert any(row["id"] == "resumed-session" for row in json.loads(lookup.output))


def test_compact_projection_drops_optional_queue_sample_at_byte_limit():
    from bloon.cli.hooks import _render_startup_context

    current, focus, priority, prior, ready, queued = [char * 48 for char in "abcdef"]
    context = _render_startup_context(
        current,
        focus,
        [{"id": priority}] * 101,
        [],
        [{"id": prior, "task_id": focus}] * 101,
        [{"task_id": queued}] * 101,
        {"id": ready},
    )
    assert len(context.encode("utf-8")) <= 640
    assert f"P0 {priority} (100 omitted)" in context
    assert f"Interrupted {prior} (100 omitted)" in context
    assert f"Queue (101 omitted): next {ready}; bloon queue list --global" in context
    assert queued not in context


@pytest.fixture
def installed_startup(integration_env):
    if shutil.which("jq") is None:
        pytest.skip("jq is required by the installed SessionStart hook")

    env = integration_env
    workspace = env.tmp_path
    # The integration fixture creates an empty copied-hook directory. The
    # current installer points directly to packaged files and needs no copy.
    (workspace / ".claude/hooks").rmdir()
    env.env.update(
        BLOON_CONFIG_PATH=str(workspace / "config.yaml"),
        CLAUDE_ENV_FILE=str(workspace / "claude env"),
        PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
    )

    def cli(*args):
        return subprocess.run(
            ["bloon", *args],
            cwd=workspace,
            env={**os.environ, **env.env},
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        ).stdout

    cli("hooks", "install", "--project")
    settings = json.loads((workspace / ".claude/settings.json").read_text())
    (session_start,) = settings["hooks"]["SessionStart"]
    (handler,) = session_start["hooks"]
    command = shlex.split(handler["command"])
    assert Path(command[-1]).name == "bloon-session-start.sh"

    def run(source, session_id, *, scenario, **fields):
        assert re.fullmatch(session_start["matcher"], source)
        event = {"session_id": session_id, "cwd": str(workspace), "source": source, **fields}
        completed = subprocess.run(
            command,
            cwd=workspace,
            env={**os.environ, **env.env},
            input=json.dumps(event),
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert completed.stderr == ""
        context = _session_start_context(completed.stdout)
        print(f"{scenario} ({source}): {len(context.encode('utf-8'))} decoded bytes")
        return context

    return run, cli


def test_installed_session_start_resumes_with_global_signals(integration_env, installed_startup):
    from bloon import db

    env = integration_env
    conn = env.conn
    run, cli = installed_startup
    workspace = env.tmp_path
    configured_hooks = workspace / "other hooks"
    configured_hooks.mkdir()
    version = "X" * 900
    stale = configured_hooks / "bloon-session-start.sh"
    stale.write_text(f'BLOON_HOOKS_VERSION="{version}"\n')
    settings_file = workspace / ".claude/settings.json"
    settings = json.loads(settings_file.read_text())
    settings["hooks"]["SessionStart"][0]["hooks"].append(
        {"type": "command", "command": f"/bin/bash {shlex.quote(str(stale))}"}
    )
    settings_file.write_text(json.dumps(settings))

    organizer = env.create_task("Organizer task detail", "other", "ot")
    focus = env.create_task("Focused task detail " + "試" * 1000, "other", "ot")
    db.update_task(conn, organizer, priority=0, due="2099-01-01")
    criteria = "- Complete the synthetic criteria"
    db.update_task(conn, focus, parent_id=organizer, done_when=criteria)
    db.add_comment(conn, focus, "Synthetic checkpoint detail")
    attachment = workspace / "primary.md"
    attachment.write_text("Primary attachment detail.\n")
    cli("attachment", "add", focus, str(attachment), "--primary")
    env.focus_task(focus)

    db.queue_add(conn, organizer)
    for _ in range(6):
        db.update_task(conn, env.create_task("Global priority detail"), priority=0)
        db.queue_add(conn, env.create_task("Queue task detail"))
    prior = "session-shared-prefix-" + "a" * 26
    other_prior = "session-shared-prefix-" + "b" * 26
    _add_interruption(conn, prior, focus, env.worktree_root, 3)
    _add_interruption(conn, other_prior, focus, env.worktree_root, 4)
    _add_interruption(conn, "unrelated-worktree", focus, "/tmp/example/other", 2)
    conn.commit()

    session_id = "startup-" + "a" * 40
    transcript = str(workspace / "synthetic transcript.jsonl")
    start = run(
        "startup", session_id, scenario="combined stale-version signals", transcript_path=transcript
    )
    assert "Stale hooks: bloon hooks check." in start
    assert "Registration unconfirmed." not in start
    assert f"Session {session_id}; bloon session list --all --limit -1 --json" in start
    assert f"bloon read {focus} --markdown" in start
    assert f"P0 {organizer} (6 omitted)" in start
    assert f"Interrupted {prior} (1 omitted)" in start
    assert f"Queue (6 omitted): next {focus}, queued {organizer}" in start
    for excluded in (version, other_prior, "unrelated-worktree", "detail", criteria, "/tmp"):
        assert excluded not in start

    details = cli("read", focus, "--markdown")
    assert criteria in details
    assert "Synthetic checkpoint detail" in details
    assert "Primary attachment detail." in details
    sessions = json.loads(cli("session", "check", "--task", focus, "--json"))["sessions"]
    session_ids = {row["session_id"] for row in sessions}
    assert {prior, other_prior} <= session_ids
    assert next(row for row in sessions if row["session_id"] == prior)["task_id"] == focus
    p0 = json.loads(
        cli(
            "list", "--global", "--status", "open", "--priority", "0", "--include-parents", "--json"
        )
    )
    assert organizer in {row["id"] for row in p0}
    assert len(p0) == 7
    queue = json.loads(cli("queue", "list", "--global", "--json"))
    assert [item["task_id"] for item in queue[:1]] == [organizer]
    assert len(queue) == 7
    assert focus not in {item["task_id"] for item in queue}
    assert session_id in {
        row["id"] for row in json.loads(cli("session", "list", "--all", "--json"))
    }

    # An old resume ID can qualify as an interruption by age. Keep suggestions
    # about prior sessions and preserve exactly one record and activity event.
    # A repeated registration from the same root is confirmed without changes.
    conn.execute(
        "UPDATE sessions SET started_at = "
        "strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now', '-2 hours') WHERE id = ?",
        (session_id,),
    )
    conn.commit()
    recorded = db.get_session(conn, session_id)
    assert recorded["transcript_path"] == transcript
    for _ in range(2):
        resume = run("resume", session_id, scenario="combined repeated resume")
        assert resume == start
    assert db.get_session(conn, session_id) == recorded
    assert recorded["task_id"] == focus
    assert recorded["worktree_root"] == env.worktree_root
    assert [row["event_type"] for row in db.get_activity(conn, focus, session_id=session_id)] == [
        "started"
    ]
    assert env.read_current_task() == focus


def test_installed_startup_clears_stale_focus_and_reports_blocked_queue(
    integration_env, installed_startup
):
    from bloon import db
    from bloon.cli.common import focus_cache_path

    env = integration_env
    conn = env.conn
    run, cli = installed_startup
    empty = run("startup", "empty-session", scenario="empty startup")
    assert "Session empty-session;" in empty
    assert "No focused task." in empty
    assert "Stale hooks:" not in empty
    assert "unavailable" not in empty
    db.end_session(conn, "empty-session")

    done = env.create_task("Completed task")
    env.focus_task(done)
    cache = focus_cache_path(env.worktree_root)
    assert cache.is_file()
    db.update_task(conn, done, status="done")
    _add_interruption(conn, "completed-session", done, env.worktree_root, 2)
    _add_interruption(conn, "taskless-session", None, env.worktree_root, 4)
    queued = env.create_task("Blocked queue task")
    blocker = env.create_task("Blocker task")
    db.add_link(conn, blocker, "blocks", queued)
    db.queue_add(conn, queued)
    conn.commit()

    session_id = "session-" + "試" * 100 + "\n"
    context = run(
        "resume", session_id, scenario="stale focus, taskless interruption and blocked queue"
    )
    assert "Session (ID omitted);" in context
    assert "No focused task." in context
    assert "Interrupted taskless-session (0 omitted)" in context
    assert "bloon session check --json" in context
    assert f"Queue (0 omitted): no ready action, queued {queued}" in context
    assert "completed-session" not in context
    assert "試" not in context
    assert db.get_session(conn, session_id)["task_id"] is None
    assert env.read_current_task() is None
    assert not cache.exists()
    assert "taskless-session" in {
        row["session_id"] for row in json.loads(cli("session", "check", "--json"))["sessions"]
    }


def test_installed_startup_uses_focus_lookup_for_unsuitable_identifiers(
    integration_env, installed_startup
):
    from bloon import db

    env = integration_env
    run, cli = installed_startup
    db.create_project(env.conn, "example", "ex")
    task_id = "ex-" + "試" * 50
    prior = "prior-" + "x" * 43
    title = "Task with an unsuitable display identifier"
    db.create_task(env.conn, task_id, title, "example", priority=0)
    env.focus_task(task_id)
    db.queue_add(env.conn, task_id)
    _add_interruption(env.conn, prior, task_id, env.worktree_root, 2)
    env.conn.commit()

    context = run("startup", "example-session", scenario="unsuitable task and prior identifiers")
    assert "bloon read focus --markdown" in context
    assert "P0 (1 omitted); bloon list" in context
    assert "Interrupted session ID omitted (1 omitted); bloon session check --json" in context
    assert "Queue (1 omitted): next ID omitted; bloon queue next --global" in context
    assert task_id not in context and prior[:48] not in context
    assert title in cli("read", "focus", "--markdown")
    assert db.get_session(env.conn, "example-session")["task_id"] == task_id


def test_installed_startup_fails_open_if_database_is_unavailable(
    integration_env, installed_startup
):
    env = integration_env
    run, _ = installed_startup
    env.env["BLOON_DB_PATH"] = str(env.tmp_path)
    context = run("startup", "example-session", scenario="database unavailable")
    assert context == "Bloon startup context unavailable."
    assert not Path(env.env["CLAUDE_ENV_FILE"]).exists()


def test_installed_start_and_end_in_a_negative_offset_zone(integration_env, installed_startup):
    from bloon import db

    env = integration_env
    run, cli = installed_startup
    # Etc/GMT+8 is UTC-8. Naive local start times once looked eight hours old.
    env.env["TZ"] = "Etc/GMT+8"
    task_id = env.create_task("Zone task")
    env.focus_task(task_id)

    first = run("startup", "zone-session", scenario="negative offset startup")
    assert "Registration unconfirmed." not in first
    assert run("startup", "zone-other", scenario="second negative offset startup") == (
        first.replace("zone-session", "zone-other")
    )
    assert json.loads(cli("session", "check", "--json")) == {"interrupted": False, "sessions": []}
    assert json.loads(cli("status", "--global", "--json"))["interrupted_sessions"] == []

    completed = subprocess.run(
        ["bash", str(env.hooks_dir / "bloon-session-end.sh")],
        cwd=env.tmp_path,
        env={**os.environ, **env.env},
        input=json.dumps({"session_id": "zone-session"}),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert completed.returncode == 0, completed.stderr
    record = db.get_session(env.conn, "zone-session")
    assert record["started_at"].endswith("+00:00")
    assert record["ended_at"].endswith("+00:00")
    assert 0 <= db.get_total_session_time(env.conn, task_id) < 60
    assert [row["event_type"] for row in db.get_activity(env.conn, task_id)].count("started") == 2


class TestSessionLifecycle:
    """Test complete session lifecycle via hooks."""

    def test_session_start_hook_creates_session(self, integration_env):
        """
        SessionStart hook should create a bloon session.
        """
        from bloon.db import get_session

        session_id = integration_env.env["CLAUDE_SESSION_ID"]

        # Simulate SessionStart hook
        hook_input = {
            "session_id": session_id,
            "transcript_path": "/path/to/transcript.jsonl",
            "model": "claude-sonnet-4",
            "cwd": str(integration_env.tmp_path),
        }

        exit_code, stdout, stderr = integration_env.run_hook(
            "bloon-session-start.sh",
            hook_input,
        )

        # Hook should succeed
        assert exit_code == 0, f"Hook failed: {stderr}"
        assert "No focused task." in _session_start_context(stdout)

        # Session should exist in DB
        session = get_session(integration_env.conn, session_id)
        assert session is not None, "Session should be created"
        assert session["id"] == session_id

    def test_session_start_with_focused_task(self, integration_env):
        """
        SessionStart should link to focused task if one exists.
        """
        from bloon.db import get_session

        # Setup: Create and focus task
        task_id = integration_env.create_task("Focused at start")
        integration_env.focus_task(task_id)

        session_id = integration_env.env["CLAUDE_SESSION_ID"]

        # Run SessionStart hook
        hook_input = {
            "session_id": session_id,
            "cwd": str(integration_env.tmp_path),
        }

        integration_env.run_hook("bloon-session-start.sh", hook_input)

        # Session should be linked to task
        session = get_session(integration_env.conn, session_id)
        assert session is not None
        assert session["task_id"] == task_id

    def test_session_end_hook_closes_session(self, integration_env):
        """
        SessionEnd hook should properly close the session.
        """
        from bloon.db import get_session

        # Setup: Create session first
        session_id = integration_env.env["CLAUDE_SESSION_ID"]
        integration_env.create_session(session_id)

        # Run SessionEnd hook
        hook_input = {"session_id": session_id}
        exit_code, stdout, stderr = integration_env.run_hook(
            "bloon-session-end.sh",
            hook_input,
        )

        assert exit_code == 0, f"Hook failed: {stderr}"

        # Session should have ended_at
        session = get_session(integration_env.conn, session_id)
        assert session["ended_at"] is not None


class TestInterruptedSessionDetection:
    """Test detection of crashed/interrupted sessions."""

    def test_session_check_detects_interrupted(self, integration_env):
        """
        bloon session check should detect sessions without ended_at.
        """
        # Create a session directly (simulating crash - no end)
        old_session_id = "crashed-session-" + integration_env.env["CLAUDE_SESSION_ID"][:8]

        # Insert old session without ended_at
        integration_env.conn.execute(
            """
            INSERT INTO sessions (id, started_at, worktree_root)
            VALUES (?, strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now', '-2 hours'), ?)
            """,
            (old_session_id, integration_env.worktree_root),
        )
        integration_env.conn.commit()

        # Run session check via CLI
        exit_code, stdout, stderr = integration_env.run_bloon("session", "check", "--json")

        assert exit_code == 0
        data = json.loads(stdout)
        assert data["interrupted"] is True
        assert len(data["sessions"]) >= 1

    def test_session_start_hook_warns_about_interrupted(self, integration_env):
        """
        SessionStart hook should include warning about interrupted sessions.
        """
        # Create interrupted session
        old_session_id = "old-crashed-" + integration_env.env["CLAUDE_SESSION_ID"][:8]
        task_id = integration_env.create_task("Old task")

        integration_env.conn.execute(
            """
            INSERT INTO sessions (id, task_id, started_at, worktree_root)
            VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now', '-2 hours'), ?)
            """,
            (old_session_id, task_id, integration_env.worktree_root),
        )
        integration_env.conn.commit()

        # Start new session
        new_session_id = integration_env.env["CLAUDE_SESSION_ID"]
        hook_input = {
            "session_id": new_session_id,
            "cwd": str(integration_env.tmp_path),
        }

        exit_code, stdout, stderr = integration_env.run_hook(
            "bloon-session-start.sh",
            hook_input,
        )

        assert exit_code == 0, stderr
        assert f"Interrupted {old_session_id}" in _session_start_context(stdout)

    def test_no_interrupted_warning_when_task_done(self, integration_env):
        """
        SessionStart hook should NOT warn about interrupted sessions when
        the task has been completed (status=done). Stale database focus
        should be cleared.
        """
        from bloon.db import update_task

        # Create a task and an interrupted session for it
        task_id = integration_env.create_task("Task completed elsewhere")
        old_session_id = "old-crashed-" + integration_env.env["CLAUDE_SESSION_ID"][:8]

        integration_env.conn.execute(
            """
            INSERT INTO sessions (id, task_id, started_at, worktree_root)
            VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now', '-2 hours'), ?)
            """,
            (old_session_id, task_id, integration_env.worktree_root),
        )
        integration_env.conn.commit()

        # Mark task as done (simulates completion in another session)
        update_task(integration_env.conn, task_id, status="done")
        integration_env.conn.commit()

        # Focus on the done task (stale marker)
        integration_env.focus_task(task_id)

        # Start new session
        new_session_id = integration_env.env["CLAUDE_SESSION_ID"]
        hook_input = {
            "session_id": new_session_id,
            "cwd": str(integration_env.tmp_path),
        }

        exit_code, stdout, stderr = integration_env.run_hook(
            "bloon-session-start.sh",
            hook_input,
        )

        assert exit_code == 0, f"Hook failed: {stderr}"

        assert "Interrupted " not in _session_start_context(stdout)

        # The .claude/current-task file should have been cleared
        assert integration_env.read_current_task() is None, (
            "Stale current-task file should be removed when task is done"
        )

    def test_interrupted_warning_still_shows_for_open_task(self, integration_env):
        """
        Verify that interrupted session warnings still work for tasks
        that are NOT done (regression test).
        """
        # Create a task and an interrupted session for it
        task_id = integration_env.create_task("Still in progress")
        old_session_id = "old-crashed-" + integration_env.env["CLAUDE_SESSION_ID"][:8]

        integration_env.conn.execute(
            """
            INSERT INTO sessions (id, task_id, started_at, worktree_root)
            VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now', '-2 hours'), ?)
            """,
            (old_session_id, task_id, integration_env.worktree_root),
        )
        integration_env.conn.commit()

        # Focus on the task (NOT done)
        integration_env.focus_task(task_id)

        # Start new session
        new_session_id = integration_env.env["CLAUDE_SESSION_ID"]
        hook_input = {
            "session_id": new_session_id,
            "cwd": str(integration_env.tmp_path),
        }

        exit_code, stdout, stderr = integration_env.run_hook(
            "bloon-session-start.sh",
            hook_input,
        )

        assert exit_code == 0, f"Hook failed: {stderr}"

        assert f"Interrupted {old_session_id}" in _session_start_context(stdout)

        # current-task should still exist
        assert integration_env.read_current_task() == task_id, (
            "current-task should persist for open tasks"
        )


class TestSessionMetrics:
    """Test session metrics tracking."""

    def test_session_update_captures_metrics(self, integration_env):
        """
        Session can be updated with context and cost metrics.
        """
        from bloon.db import get_session

        # Create session
        session_id = integration_env.env["CLAUDE_SESSION_ID"]
        integration_env.create_session(session_id)

        # Update via CLI
        exit_code, stdout, stderr = integration_env.run_bloon(
            "session",
            "update",
            session_id,
            "--context-pct",
            "65.5",
            "--cost",
            "0.42",
        )

        assert exit_code == 0

        # Verify
        session = get_session(integration_env.conn, session_id)
        assert session["context_used_pct"] == 65.5
        assert session["total_cost_usd"] == 0.42


class TestInterruptedSessionScope:
    """bl-662: interrupted sessions are scoped to the worktree and never adopted."""

    def _interrupted(self, env, session_id: str, task_id: str, worktree_root: str) -> None:
        env.conn.execute(
            """
            INSERT INTO sessions (id, task_id, started_at, worktree_root)
            VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now', '-2 hours'), ?)
            """,
            (session_id, task_id, worktree_root),
        )
        env.conn.commit()

    def _start(self, env) -> tuple[str, dict]:
        from bloon.db import get_session

        new_session_id = env.env["CLAUDE_SESSION_ID"]
        exit_code, stdout, stderr = env.run_hook(
            "bloon-session-start.sh",
            {"session_id": new_session_id, "cwd": str(env.tmp_path)},
        )
        assert exit_code == 0, f"Hook failed: {stderr}"
        session = get_session(env.conn, new_session_id)
        assert session is not None
        return _session_start_context(stdout), session

    def test_other_project_interrupted_session_is_not_surfaced_or_linked(self, integration_env):
        from bloon.db import get_activity

        other_task = integration_env.create_task("Other project task", "other", "ot")
        self._interrupted(
            integration_env, "other-crashed-session", other_task, "/tmp/example/other-project"
        )

        context, session = self._start(integration_env)

        assert "Interrupted " not in context, context
        assert other_task not in context, context
        assert session["task_id"] is None
        assert session["worktree_root"] == integration_env.worktree_root
        assert get_activity(integration_env.conn, other_task, event_types=["started"]) == []
        assert integration_env.read_current_task() is None

    def test_legacy_interrupted_session_without_root_is_not_surfaced(self, integration_env):
        task_id = integration_env.create_task("Recorded before roots")
        integration_env.conn.execute(
            "INSERT INTO sessions (id, task_id, started_at) "
            "VALUES ('legacy-session', ?, strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now', '-2 hours'))",
            (task_id,),
        )
        integration_env.conn.commit()

        context, session = self._start(integration_env)

        assert "Interrupted " not in context, context
        assert session["task_id"] is None

    def test_same_worktree_interrupted_session_is_surfaced_but_not_linked(self, integration_env):
        from bloon.db import get_activity

        task_id = integration_env.create_task("Interrupted here")
        self._interrupted(
            integration_env, "here-crashed-session", task_id, integration_env.worktree_root
        )

        context, session = self._start(integration_env)

        assert "Interrupted here-crashed-session" in context, context
        assert f"bloon session check --task {task_id} --json" in context
        assert "No focused task." in context
        assert session["task_id"] is None
        assert get_activity(integration_env.conn, task_id, event_types=["started"]) == []
        assert integration_env.read_current_task() is None
