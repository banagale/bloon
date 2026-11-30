"""
Integration tests for session lifecycle and continuity.

Tests session start/end hooks and interrupted session detection.
"""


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
