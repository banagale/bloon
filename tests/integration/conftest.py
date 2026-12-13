"""Integration test fixtures for bloon + Claude Code workflows."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SUBPROCESS_TIMEOUT = 30


class IntegrationEnv:
    """Helper class for integration test environment."""

    def __init__(self, tmp_path: Path, env: dict, conn):
        self.tmp_path = tmp_path
        self.env = env
        self.conn = conn
        self._hooks_dir = None
        # The Python running pytest and the entry point share a uv environment.
        self.bloon = Path(sys.executable).with_name("bloon")
        if not self.bloon.is_file():
            pytest.fail(f"Expected {self.bloon}; run integration tests with uv run pytest")

    @property
    def process_env(self) -> dict:
        env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        env.update(self.env)
        stub_dir = str(self.tmp_path / "launchctl-stub-bin")
        path = env["PATH"].removeprefix(stub_dir + os.pathsep)
        env["PATH"] = os.pathsep.join((stub_dir, str(self.bloon.parent), path))
        return env

    def run_command(self, command, *, input_data=None, check=False):
        return subprocess.run(
            command,
            env=self.process_env,
            input=json.dumps(input_data) if input_data is not None else None,
            stdin=subprocess.DEVNULL if input_data is None else None,
            capture_output=True,
            text=True,
            cwd=self.tmp_path,
            check=check,
            timeout=SUBPROCESS_TIMEOUT,
        )

    @property
    def hooks_dir(self) -> Path:
        """Get the hooks directory from the installed package."""
        if self._hooks_dir is None:
            import bloon

            self._hooks_dir = Path(bloon.__file__).parent / "hooks"
        return self._hooks_dir

    def run_hook(self, hook_name: str, input_data: dict = None) -> tuple[int, str, str]:
        """
        Execute a bloon hook script.

        Args:
            hook_name: Name of the hook script (e.g., 'bloon-session-start.sh')
            input_data: JSON data to pass to stdin

        Returns:
            Tuple of (exit_code, stdout, stderr)
        """
        hook_path = self.hooks_dir / hook_name

        if not hook_path.exists():
            raise FileNotFoundError(f"Hook not found: {hook_name} at {hook_path}")

        result = self.run_command(["/bin/bash", hook_path], input_data=input_data)
        return result.returncode, result.stdout, result.stderr

    def run_bloon(self, *args) -> tuple[int, str, str]:
        """Run the entry point from the same environment as pytest."""
        result = self.run_command([self.bloon, *args])
        return result.returncode, result.stdout, result.stderr

    def create_task(self, title: str, project: str = "test", prefix: str = "te") -> str:
        """Create a task and return its ID."""
        from bloon.db import create_project, create_task, get_next_task_id

        try:
            create_project(self.conn, project, prefix)
        except Exception:
            pass  # Project may already exist

        task_id = get_next_task_id(self.conn, project)
        create_task(self.conn, task_id, title, project)
        return task_id

    @property
    def worktree_root(self) -> str:
        """The root session start records for sessions in this environment."""
        from bloon.cli.common import focus_root

        return str(focus_root(self.tmp_path))

    def create_session(self, session_id: str, task_id: str | None = None) -> dict:
        """Create a session in the database, started in this environment's worktree."""
        from bloon.db import create_session

        return create_session(self.conn, session_id, task_id, worktree_root=self.worktree_root)

    def focus_task(self, task_id: str):
        """Set the isolated worktree's database focus and derived cache."""
        from bloon.cli.common import focus_root, refresh_focus_cache
        from bloon.db import set_focus

        root = focus_root(self.tmp_path)
        set_focus(self.conn, root, task_id)
        self.conn.commit()
        refresh_focus_cache(self.conn, root)

    def unfocus_task(self):
        """Clear the isolated worktree's focus."""
        from bloon.cli.common import focus_root, refresh_focus_cache
        from bloon.db import clear_focus

        root = focus_root(self.tmp_path)
        clear_focus(self.conn, root)
        self.conn.commit()
        refresh_focus_cache(self.conn, root)

    def read_current_task(self) -> str | None:
        """Read the isolated worktree's database focus."""
        from bloon.cli.common import focus_root
        from bloon.db import get_focus

        row = get_focus(self.conn, focus_root(self.tmp_path))
        return row["task_id"] if row else None

    def get_activity(self, task_id: str) -> list:
        """Get activity entries for a task."""
        from bloon.db import get_activity

        return get_activity(self.conn, task_id)

    def get_comments(self, task_id: str) -> list:
        """Get comments for a task."""
        from bloon.db import get_comments

        return get_comments(self.conn, task_id)


@pytest.fixture
def integration_env(tmp_path):
    """
    Create isolated environment for integration tests.

    Provides:
    - Isolated temp directory
    - Fresh bloon database
    - Mock Claude Code environment variables
    - Per-test home, configuration and state from the shared fixture
    """
    import uuid

    session_id = str(uuid.uuid4())

    env = {
        "BLOON_DB_PATH": str(tmp_path / "test.db"),
        "CLAUDE_SESSION_ID": session_id,
        "CLAUDE_PROJECT_DIR": str(tmp_path),
        "CLAUDE_ENV_FILE": str(tmp_path / "claude-env"),
    }

    # Initialize bloon DB
    from bloon.db import get_connection, init_db

    conn = get_connection(env["BLOON_DB_PATH"])
    init_db(conn)

    yield IntegrationEnv(tmp_path, env, conn)

    conn.close()
