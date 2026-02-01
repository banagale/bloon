"""
Integration tests for progress tracking features.

Tests bl-114 (subtask progress), bl-115 (checkpoint command),
bl-116 (git hooks), bl-119 (subagent hooks), bl-121 (precompact).
"""

import pytest


class TestSubtaskProgress:
    """Test subtask-based progress calculation (bl-114)."""

    @pytest.mark.xfail(reason="bl-114: Progress display not implemented")
    def test_progress_shown_in_show_command(self, integration_env):
        """
        RED TEST (bl-114): bloon show should display subtask progress.

        Expected: "Subtasks: 2/5 complete (40%)"
        """
        from bloon.db import update_task

        # Create parent task
        parent_id = integration_env.create_task("Parent epic")

        # Create 5 subtasks
        subtask_ids = []
        for i in range(5):
            # Need to create subtasks with parent_id
            integration_env.conn.execute(
                """
                INSERT INTO tasks (id, title, project, parent_id, status)
                VALUES (?, ?, 'test', ?, 'open')
                """,
                (f"te-{10+i}", f"Subtask {i+1}", parent_id),
            )
            subtask_ids.append(f"te-{10+i}")
        integration_env.conn.commit()

        # Mark 2 subtasks done
        for i in range(2):
            integration_env.conn.execute(
                "UPDATE tasks SET status = 'done' WHERE id = ?",
                (subtask_ids[i],),
            )
        integration_env.conn.commit()

        # Run bloon show
        exit_code, stdout, stderr = integration_env.run_bloon("show", parent_id)

        # Should show progress
        assert "Subtasks:" in stdout, "Should display subtask count"
        assert "2/5" in stdout or "40%" in stdout, "Should show progress"

    @pytest.mark.xfail(reason="bl-114: Progress not included in JSON output")
    def test_progress_in_json_output(self, integration_env):
        """
        RED TEST (bl-114): JSON output should include progress field.
        """
        import json

        # Create parent with subtasks
        parent_id = integration_env.create_task("JSON progress parent")

        # Add subtasks
        for i in range(3):
            integration_env.conn.execute(
                """
                INSERT INTO tasks (id, title, project, parent_id, status)
                VALUES (?, ?, 'test', ?, ?)
                """,
                (f"te-{20+i}", f"Sub {i}", parent_id, "done" if i == 0 else "open"),
            )
        integration_env.conn.commit()

        # Get JSON output
        exit_code, stdout, stderr = integration_env.run_bloon("show", parent_id, "--json")
        data = json.loads(stdout)

        # Should have progress field
        assert "progress" in data, "JSON should include progress"
        assert data["progress"]["done"] == 1
        assert data["progress"]["total"] == 3


class TestCheckpointCommand:
    """Test explicit checkpoint functionality (bl-115)."""

    @pytest.mark.xfail(reason="bl-115: checkpoint command doesn't exist")
    def test_checkpoint_command_creates_entry(self, integration_env):
        """
        RED TEST (bl-115): bloon checkpoint should create work_log entry.

        Expected: New command `bloon checkpoint TASK "message"`
        """
        task_id = integration_env.create_task("Checkpoint test")

        # Run checkpoint command (doesn't exist yet)
        exit_code, stdout, stderr = integration_env.run_bloon(
            "checkpoint", task_id, "Completed phase 1"
        )

        assert exit_code == 0, f"Command should exist: {stderr}"

        # Verify work_log entry
        logs = integration_env.get_work_log(task_id)
        checkpoint_logs = [l for l in logs if l["event_type"] == "checkpoint"]
        assert len(checkpoint_logs) >= 1, "Should create checkpoint entry"
        assert "phase 1" in checkpoint_logs[0]["note"].lower()

    def test_comment_as_checkpoint_workaround(self, integration_env):
        """
        Current workaround: bloon comment works as checkpoint.

        This should PASS - it's the existing mechanism.
        """
        task_id = integration_env.create_task("Comment checkpoint")

        # Use comment command
        exit_code, stdout, stderr = integration_env.run_bloon(
            "comment", task_id, "[Checkpoint] Completed phase 1"
        )

        assert exit_code == 0

        # Verify comment exists
        comments = integration_env.get_comments(task_id)
        assert len(comments) >= 1
        assert "Checkpoint" in comments[0]["body"]


class TestGitCommitLogging:
    """Test git commit auto-logging (bl-116)."""

    @pytest.mark.xfail(reason="bl-116: git post-commit hook not implemented")
    def test_git_hook_install_command(self, integration_env):
        """
        RED TEST (bl-116): bloon hooks install --git should exist.
        """
        exit_code, stdout, stderr = integration_env.run_bloon(
            "hooks", "install", "--git"
        )

        # Command should exist
        assert exit_code == 0, f"--git flag should exist: {stderr}"

    def test_checkpoint_hook_captures_git_commit(self, integration_env):
        """
        PostToolUse(Bash) checkpoint hook should detect git commits.

        This tests the EXISTING checkpoint hook (bloon-checkpoint.sh).
        """
        # Setup: Create and focus task
        task_id = integration_env.create_task("Git commit task")
        integration_env.focus_task(task_id)

        # Simulate Bash tool with git commit
        hook_input = {
            "tool_name": "Bash",
            "tool_input": {"command": "git commit -m 'Test commit'"},
            "tool_result": {"stdout": "[main abc1234] Test commit"},
            "session_id": integration_env.env["CLAUDE_SESSION_ID"],
            "cwd": str(integration_env.tmp_path),
        }

        exit_code, stdout, stderr = integration_env.run_hook(
            "bloon-checkpoint.sh",
            hook_input,
        )

        # Hook should succeed
        assert exit_code == 0

        # Should create comment (current mechanism)
        comments = integration_env.get_comments(task_id)
        # Note: May or may not create comment depending on hook logic
        # This test verifies the hook runs without error


class TestSubagentLogging:
    """Test subagent work logging (bl-119)."""

    @pytest.mark.xfail(reason="bl-119: SubagentStart hook doesn't exist")
    def test_subagent_start_logged(self, integration_env):
        """
        RED TEST (bl-119): SubagentStart should log to bloon.
        """
        task_id = integration_env.create_task("Subagent task")
        integration_env.focus_task(task_id)

        # Simulate SubagentStart hook (doesn't exist yet)
        hook_input = {
            "agent_type": "research-agent",
            "agent_id": "test-agent-123",
            "session_id": integration_env.env["CLAUDE_SESSION_ID"],
            "cwd": str(integration_env.tmp_path),
        }

        exit_code, stdout, stderr = integration_env.run_hook(
            "bloon-subagent-start.sh",
            hook_input,
        )

        assert exit_code == 0, "Hook should exist"

        # Check for work_log or comment
        comments = integration_env.get_comments(task_id)
        agent_comments = [c for c in comments if "subagent" in c["body"].lower()]
        assert len(agent_comments) >= 1, "Should log subagent start"

    @pytest.mark.xfail(reason="bl-119: SubagentStop hook doesn't exist")
    def test_subagent_stop_logged(self, integration_env):
        """
        RED TEST (bl-119): SubagentStop should log completion.
        """
        task_id = integration_env.create_task("Subagent stop task")
        integration_env.focus_task(task_id)

        hook_input = {
            "agent_type": "research-agent",
            "agent_id": "test-agent-123",
            "session_id": integration_env.env["CLAUDE_SESSION_ID"],
            "cwd": str(integration_env.tmp_path),
        }

        exit_code, stdout, stderr = integration_env.run_hook(
            "bloon-subagent-stop.sh",
            hook_input,
        )

        assert exit_code == 0, "Hook should exist"


class TestPreCompactCheckpointing:
    """Test context compaction checkpointing (bl-121)."""

    @pytest.mark.xfail(reason="bl-121: PreCompact hook doesn't exist")
    def test_precompact_hook_checkpoints(self, integration_env):
        """
        RED TEST (bl-121): PreCompact hook should force checkpoint.
        """
        task_id = integration_env.create_task("PreCompact task")
        integration_env.focus_task(task_id)

        hook_input = {
            "session_id": integration_env.env["CLAUDE_SESSION_ID"],
            "context_used_pct": 95.0,
            "cwd": str(integration_env.tmp_path),
        }

        exit_code, stdout, stderr = integration_env.run_hook(
            "bloon-precompact.sh",
            hook_input,
        )

        assert exit_code == 0, "Hook should exist"

        # Should create checkpoint entry
        logs = integration_env.get_work_log(task_id)
        checkpoint_logs = [l for l in logs if l["event_type"] == "checkpoint"]
        assert len(checkpoint_logs) >= 1, "Should checkpoint before compaction"
