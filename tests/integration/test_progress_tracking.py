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

    def test_explicit_checkpoint_appears_once_with_requested_session(self, integration_env):
        task_id = integration_env.create_task("Checkpoint task")
        inherited_session_id = integration_env.env["CLAUDE_SESSION_ID"]
        integration_env.create_session(inherited_session_id, task_id)
        session_id = "example-session"
        integration_env.create_session(session_id, task_id)
        integration_env.conn.execute(
            "UPDATE sessions SET started_at = '2000-01-01T00:00:00' WHERE id = ?",
            (session_id,),
        )
        integration_env.conn.commit()
        message = "Completed phase 1"

        exit_code, stdout, stderr = integration_env.run_bloon(
            "checkpoint", task_id, message, "--session-id", session_id, "--json"
        )
        assert exit_code == 0, stderr
        assert json.loads(stdout)["session_id"] == session_id

        exit_code, stdout, stderr = integration_env.run_bloon("log", task_id, "--json")
        assert exit_code == 0, stderr
        checkpoints = [row for row in json.loads(stdout) if row["event_type"] == "checkpoint"]
        assert [(row["session_id"], row["note"]) for row in checkpoints] == [(session_id, message)]

        summary_path = integration_env.tmp_path / "summary.md"
        exit_code, _, stderr = integration_env.run_bloon(
            "summary", task_id, "--output", str(summary_path)
        )
        assert exit_code == 0, stderr
        assert summary_path.read_text().count(message) == 1

        exit_code, stdout, stderr = integration_env.run_bloon(
            "session", "check", "--task", task_id, "--json"
        )
        assert exit_code == 0, stderr
        recovery = next(
            row for row in json.loads(stdout)["sessions"] if row["session_id"] == session_id
        )
        assert [
            row["note"] for row in recovery["work_log"] if row["event_type"] == "checkpoint"
        ] == [message]

        exit_code, stdout, stderr = integration_env.run_bloon("session", "check", "--task", task_id)
        assert exit_code == 0, stderr
        assert stdout.count(message) == 1

    def test_checkpoint_refuses_unknown_explicit_session(self, integration_env):
        task_id = integration_env.create_task("Checkpoint task")
        integration_env.create_session(integration_env.env["CLAUDE_SESSION_ID"], task_id)

        exit_code, stdout, stderr = integration_env.run_bloon(
            "checkpoint", task_id, "Completed phase 1", "--session-id", "unknown-session", "--json"
        )

        assert exit_code != 0
        assert stdout == ""
        assert json.loads(stderr)["error"] == "Session unknown-session not found"
        assert _checkpoints(integration_env, task_id) == []

    def test_checkpoint_accepts_startup_session_environment(self, integration_env, monkeypatch):
        task_id = integration_env.create_task("Checkpoint task")
        integration_env.env["BLOON_SESSION_ID"] = integration_env.env.pop("CLAUDE_SESSION_ID")
        for name in (
            "CLAUDE_SESSION_ID",
            "CODEX_SESSION_ID",
            "CODEX_THREAD_ID",
            "GEMINI_SESSION_ID",
            "CURSOR_SESSION_ID",
            "COPILOT_SESSION_ID",
        ):
            monkeypatch.delenv(name, raising=False)
        session_id = integration_env.env["BLOON_SESSION_ID"]
        integration_env.create_session(session_id, task_id)

        exit_code, stdout, stderr = integration_env.run_bloon(
            "checkpoint", task_id, "Completed phase 1", "--json"
        )

        assert exit_code == 0, stderr
        assert json.loads(stdout)["session_id"] == session_id

    def test_checkpoint_allows_unregistered_inherited_session(self, integration_env):
        task_id = integration_env.create_task("Checkpoint task")

        exit_code, stdout, stderr = integration_env.run_bloon(
            "checkpoint", task_id, "Completed phase 1", "--json"
        )

        assert exit_code == 0, stderr
        output = json.loads(stdout)
        assert output["session_missing"] is True
        assert output["session_id"] is None
        assert [row["note"] for row in _checkpoints(integration_env, task_id)] == [
            "Completed phase 1"
        ]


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


def _checkpoints(integration_env, task_id):
    return [
        row for row in integration_env.get_activity(task_id) if row["event_type"] == "checkpoint"
    ]


def _run_precompact(integration_env, event):
    env = {**os.environ, **integration_env.env}
    env["PATH"] = f"{Path(sys.executable).parent}{os.pathsep}{env['PATH']}"
    result = subprocess.run(
        ["bash", str(integration_env.hooks_dir / "bloon-precompact.sh")],
        cwd=integration_env.tmp_path,
        env=env,
        input=json.dumps(event),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == result.stderr == ""


@pytest.mark.parametrize(
    ("trigger", "note"),
    [
        ("manual", "Context compaction: manual /compact"),
        ("auto", "Context compaction: auto (context full)"),
    ],
)
def test_precompact_checkpoints_session_task_after_focus_moves(integration_env, trigger, note):
    linked_task = integration_env.create_task("Session task")
    other_task = integration_env.create_task("New focus")
    event_session_id = "event-session"
    integration_env.focus_task(linked_task)
    exit_code, _, stderr = integration_env.run_bloon(
        "session", "start", "--session-id", event_session_id
    )
    assert exit_code == 0, stderr
    integration_env.focus_task(other_task)
    integration_env.create_session(integration_env.env["CLAUDE_SESSION_ID"], other_task)

    _run_precompact(
        integration_env,
        {
            "session_id": event_session_id,
            "trigger": trigger,
            "cwd": str(integration_env.tmp_path),
        },
    )

    checkpoints = _checkpoints(integration_env, linked_task)
    assert [(row["session_id"], row["note"]) for row in checkpoints] == [(event_session_id, note)]
    assert _checkpoints(integration_env, other_task) == []
    assert integration_env.read_current_task() == other_task


@pytest.mark.parametrize("event_session_id", ["unlinked-session", "unknown-session", None])
def test_precompact_skips_events_without_a_linked_task(integration_env, event_session_id):
    task_id = integration_env.create_task("Current focus")
    integration_env.focus_task(task_id)
    integration_env.create_session("unlinked-session")
    integration_env.create_session(integration_env.env["CLAUDE_SESSION_ID"], task_id)

    _run_precompact(
        integration_env,
        {"session_id": event_session_id, "cwd": str(integration_env.tmp_path)},
    )

    assert _checkpoints(integration_env, task_id) == []
