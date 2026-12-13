"""Integration test fixtures for bloon + Claude Code workflows."""

import json
import os
import subprocess
from pathlib import Path

import pytest


class IntegrationEnv:
    """Helper class for integration test environment."""

    def __init__(self, tmp_path: Path, env: dict, conn):
        self.tmp_path = tmp_path
        self.env = env
        self.conn = conn
        self._hooks_dir = None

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

        # Merge test env with current env (test env takes precedence)
        merged_env = {**os.environ, **self.env}

        result = subprocess.run(
            ["bash", str(hook_path)],
            env=merged_env,
            input=json.dumps(input_data) if input_data else None,
            capture_output=True,
            text=True,
            cwd=str(self.tmp_path),
        )
        return result.returncode, result.stdout, result.stderr

    def run_bloon(self, *args) -> tuple[int, str, str]:
        """Run a bloon CLI command."""
        merged_env = {**os.environ, **self.env}

        result = subprocess.run(
            ["uv", "run", "bloon", *args],
            env=merged_env,
            capture_output=True,
            text=True,
            cwd=str(self.tmp_path),
        )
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
    - Clean .claude/ directory structure
    """
    import uuid

    session_id = str(uuid.uuid4())

    # Environment variables for isolation
    env = {
        "BLOON_DB_PATH": str(tmp_path / "test.db"),
        "XDG_STATE_HOME": str(tmp_path / "xdg-state"),
        "XDG_CONFIG_HOME": str(tmp_path / "xdg-config"),
        "BLOON_AUTO_SYNC": "0",
        "CLAUDE_SESSION_ID": session_id,
        "CLAUDE_PROJECT_DIR": str(tmp_path),
        # Use test tmp for HOME to isolate .bloon/
        "HOME": str(tmp_path),
    }

    # Create .claude directory structure
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir()
    (claude_dir / "hooks").mkdir()

    # Create .bloon directory for logs
    bloon_dir = tmp_path / ".bloon"
    bloon_dir.mkdir()

    # Initialize bloon DB
    from bloon.db import get_connection, init_db

    conn = get_connection(env["BLOON_DB_PATH"])
    init_db(conn)

    yield IntegrationEnv(tmp_path, env, conn)

    conn.close()
