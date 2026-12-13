"""
Integration tests for progress tracking features.

Covers subtask progress, explicit checkpoints, and PreCompact.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


class TestSubtaskProgress:
    """Test subtask-based progress calculation."""

    def test_progress_shown_in_show_command(self, integration_env):
        """
        bloon show should display subtask progress.

        Format: "Subtasks (N): X/Y complete (Z%)"
        """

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
                (f"te-{10 + i}", f"Subtask {i + 1}", parent_id),
            )
            subtask_ids.append(f"te-{10 + i}")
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

        # Should show progress (format: "Subtasks (N): X/Y complete (Z%)")
        assert "Subtasks" in stdout, "Should display subtask section"
        assert "2/5" in stdout, "Should show done/total count"
        assert "40%" in stdout, "Should show percentage"

    def test_progress_in_json_output(self, integration_env):
        """
        JSON output should include progress field with done/total/percent.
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
                (f"te-{20 + i}", f"Sub {i}", parent_id, "done" if i == 0 else "open"),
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
    """Test explicit checkpoint functionality."""

    def test_checkpoint_command_creates_entry(self, integration_env):
        """
        bloon checkpoint should create work_log entry with event_type='checkpoint'.
        """
        task_id = integration_env.create_task("Checkpoint test")

        # Run checkpoint command (doesn't exist yet)
        exit_code, stdout, stderr = integration_env.run_bloon(
            "checkpoint", task_id, "Completed phase 1"
        )

        assert exit_code == 0, f"Command should exist: {stderr}"

        # Verify activity entry
        logs = integration_env.get_activity(task_id)
        checkpoint_logs = [entry for entry in logs if entry["event_type"] == "checkpoint"]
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
    """Test git commit auto-logging."""

    def test_installed_git_hook_creates_checkpoint(self, integration_env):
        git_env = {**os.environ, **integration_env.env}
        git_env["PATH"] = f"{Path(sys.executable).parent}{os.pathsep}{git_env['PATH']}"
        git_env["GIT_CONFIG_GLOBAL"] = os.devnull
        git_env["GIT_CONFIG_NOSYSTEM"] = "1"
        git_options = {
            "cwd": integration_env.tmp_path,
            "env": git_env,
            "check": True,
            "capture_output": True,
            "timeout": 15,
        }
        subprocess.run(["git", "init"], **git_options)
        task_id = integration_env.create_task("Record project progress")
        integration_env.focus_task(task_id)

        exit_code, stdout, stderr = integration_env.run_bloon(
            "hooks", "install", "--project", "--git", "--json"
        )
        assert exit_code == 0, stderr
        assert json.loads(stdout)["git_hook_installed"]

        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Example",
                "-c",
                "user.email=user@example.test",
                "commit",
                "--allow-empty",
                "-m",
                "Record progress",
            ],
            **git_options,
        )

        checkpoints = [
            row
            for row in integration_env.get_activity(task_id)
            if row["event_type"] == "checkpoint"
        ]
        assert len(checkpoints) == 1
        assert checkpoints[0]["note"].endswith(": Record progress")


def test_completing_task_does_not_comment_on_either_task(integration_env):
    from bloon.db import create_project, create_task

    conn = integration_env.conn
    create_project(conn, "product", "pd")
    create_task(conn, "pd-1", "Parent", "product")
    create_task(conn, "pd-2", "Phase", "product", parent_id="pd-1")
    create_task(conn, "pd-3", "First step", "product", parent_id="pd-2")
    create_task(conn, "pd-4", "Second step", "product", parent_id="pd-2")
    integration_env.focus_task("pd-3")

    exit_code, stdout, stderr = integration_env.run_bloon("done", "pd-3", "--json")
    assert exit_code == 0, stderr
    assert json.loads(stdout)["focus_advanced_to"] == "pd-4"
    assert integration_env.get_comments("pd-3") == []
    assert integration_env.get_comments("pd-4") == []


class TestPreCompactCheckpointing:
    """Test context compaction checkpointing."""

    @pytest.mark.xfail(reason="bl-121: PreCompact hook doesn't exist")
    def test_precompact_hook_checkpoints(self, integration_env):
        """
        RED TEST: PreCompact hook should force checkpoint.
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
        logs = integration_env.get_activity(task_id)
        checkpoint_logs = [entry for entry in logs if entry["event_type"] == "checkpoint"]
        assert len(checkpoint_logs) >= 1, "Should checkpoint before compaction"
