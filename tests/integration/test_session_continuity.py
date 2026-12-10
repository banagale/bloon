"""
Integration tests for session lifecycle and continuity.

Tests session start/end hooks and interrupted session detection.
"""

import json
from types import SimpleNamespace
from unittest.mock import Mock

from click.testing import CliRunner

from bloon.cli import main


def _add_interruption(conn, session_id, task_id, root, hours_ago):
    conn.execute(
        "INSERT INTO sessions (id, task_id, started_at, worktree_root) "
        "VALUES (?, ?, datetime('now', ?), ?)",
        (session_id, task_id, f"-{hours_ago} hours", root),
    )


def _startup_data(workspace, session_id, *flags):
    result = CliRunner().invoke(
        main, ["hook", "session-start", "--cwd", str(workspace), "--session-id", session_id, *flags]
    )
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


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

    register = Mock(wraps=db.create_session)
    comments = Mock(wraps=db.get_comments)
    monkeypatch.setattr(db, "create_session", register)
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
            INSERT INTO sessions (id, started_at)
            VALUES (?, datetime('now', '-2 hours'))
            """,
            (old_session_id,),
        )
        integration_env.conn.commit()

        # Run session check via CLI
        exit_code, stdout, stderr = integration_env.run_bloon("session", "check", "--json")

        assert exit_code == 0
        import json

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
            VALUES (?, ?, datetime('now', '-2 hours'), ?)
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

        # Output should mention interrupted session
        assert "INTERRUPTED" in stdout or "interrupted" in stdout.lower(), (
            f"Should warn about interrupted session. Got: {stdout}"
        )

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
            VALUES (?, ?, datetime('now', '-2 hours'), ?)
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

        # Should NOT contain interrupted session warning
        assert "INTERRUPTED" not in stdout, (
            f"Should not warn about interrupted session for done task. Got: {stdout}"
        )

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
            VALUES (?, ?, datetime('now', '-2 hours'), ?)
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

        # SHOULD still contain interrupted session warning
        assert "INTERRUPTED" in stdout, (
            f"Should warn about interrupted session for open task. Got: {stdout}"
        )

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
            VALUES (?, ?, datetime('now', '-2 hours'), ?)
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
        return stdout, session

    def test_other_project_interrupted_session_is_not_surfaced_or_linked(self, integration_env):
        from bloon.db import get_activity

        other_task = integration_env.create_task("Other project task", "other", "ot")
        self._interrupted(
            integration_env, "other-crashed-session", other_task, "/tmp/example/other-project"
        )

        stdout, session = self._start(integration_env)

        assert "INTERRUPTED" not in stdout, stdout
        assert other_task not in stdout, stdout
        assert session["task_id"] is None
        assert session["worktree_root"] == integration_env.worktree_root
        assert get_activity(integration_env.conn, other_task, event_types=["started"]) == []
        assert integration_env.read_current_task() is None

    def test_legacy_interrupted_session_without_root_is_not_surfaced(self, integration_env):
        task_id = integration_env.create_task("Recorded before roots")
        integration_env.conn.execute(
            "INSERT INTO sessions (id, task_id, started_at) "
            "VALUES ('legacy-session', ?, datetime('now', '-2 hours'))",
            (task_id,),
        )
        integration_env.conn.commit()

        stdout, session = self._start(integration_env)

        assert "INTERRUPTED" not in stdout, stdout
        assert session["task_id"] is None

    def test_same_worktree_interrupted_session_is_surfaced_but_not_linked(self, integration_env):
        from bloon.db import get_activity

        task_id = integration_env.create_task("Interrupted here")
        self._interrupted(
            integration_env, "here-crashed-session", task_id, integration_env.worktree_root
        )

        stdout, session = self._start(integration_env)

        assert "INTERRUPTED SESSION DETECTED" in stdout, stdout
        assert task_id in stdout
        assert f"This session is not linked to {task_id}." in stdout
        assert "Current focus" not in stdout
        assert "I will track work" not in stdout
        assert session["task_id"] is None
        assert get_activity(integration_env.conn, task_id, event_types=["started"]) == []
        assert integration_env.read_current_task() is None
