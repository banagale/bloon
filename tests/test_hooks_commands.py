"""Tests for hooks CLI commands."""

import json
import os
import tempfile
from pathlib import Path

from click.testing import CliRunner

from bloon.cli import main


def test_hooks_list():
    """Test hooks list command."""
    runner = CliRunner()
    result = runner.invoke(main, ["hooks", "list"])
    assert result.exit_code == 0
    assert "bloon-session-start.sh" in result.output
    assert "bloon-session-end.sh" in result.output
    assert "bloon-checkpoint.sh" in result.output
    assert "bloon-statusline.sh" in result.output


def test_hooks_list_json():
    """Test hooks list command with JSON output."""
    runner = CliRunner()
    result = runner.invoke(main, ["hooks", "list", "--json"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert len(data) == 11
    names = [h["name"] for h in data]
    assert "bloon-session-start.sh" in names
    assert "bloon-session-end.sh" in names


def test_hooks_install_fresh():
    """Test hooks install in a fresh directory.

    BL-208: No longer copies files - settings.json points to source hooks.
    Uses --project flag since default is now global.
    """
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        with runner.isolated_filesystem(temp_dir=tmpdir):
            result = runner.invoke(main, ["hooks", "install", "--project"])
            assert result.exit_code == 0
            assert "Created" in result.output
            assert "settings.json" in result.output
            assert "Hooks point to:" in result.output

            # No hooks directory created (hooks run from source)
            hooks_dir = Path(".claude/hooks")
            assert not hooks_dir.exists()

            # Check settings.json was created with source paths
            settings = Path(".claude/settings.json")
            assert settings.exists()
            with open(settings) as f:
                config = json.load(f)
            assert "statusLine" in config
            assert "hooks" in config
            # Paths should be absolute, pointing to bloon source
            assert "bloon" in config["statusLine"]["command"]
            assert "/hooks/" in config["statusLine"]["command"]


def test_hooks_install_json():
    """Test hooks install with JSON output.

    BL-208: New JSON format reflects source-path approach.
    Uses --project flag since default is now global.
    """
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        with runner.isolated_filesystem(temp_dir=tmpdir):
            result = runner.invoke(main, ["hooks", "install", "--project", "--json"])
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data["hooks_updated"] is True
            assert data["settings_created"] is True
            assert "source_dir" in data
            assert "bloon" in data["source_dir"]
            assert data["errors"] == []


def test_hooks_install_idempotent():
    """Test that hooks install is idempotent - running twice has no effect.

    BL-208: Install is idempotent, not skip-based.
    Uses --project flag since default is now global.
    """
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        with runner.isolated_filesystem(temp_dir=tmpdir):
            # First install
            result = runner.invoke(main, ["hooks", "install", "--project"])
            assert result.exit_code == 0
            assert "Created" in result.output

            # Read settings to compare
            with open(".claude/settings.json") as f:
                first_settings = json.load(f)

            # Second install should detect no changes needed
            result = runner.invoke(main, ["hooks", "install", "--project"])
            assert result.exit_code == 0
            assert "No changes needed" in result.output or "already configured" in result.output

            # Settings should be unchanged
            with open(".claude/settings.json") as f:
                second_settings = json.load(f)
            assert first_settings == second_settings


def test_hooks_install_force():
    """Test hooks install with --force updates even if no changes detected.

    BL-208: --force ensures settings are written even if they appear current.
    Uses --project flag since default is now global.
    """
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        with runner.isolated_filesystem(temp_dir=tmpdir):
            # First install
            result = runner.invoke(main, ["hooks", "install", "--project"])
            assert result.exit_code == 0

            # Force reinstall should update even though settings are current
            result = runner.invoke(main, ["hooks", "install", "--project", "--force"])
            assert result.exit_code == 0
            assert "Updated" in result.output
            assert "settings.json" in result.output


def test_hooks_install_merge_settings():
    """Test that hooks install merges with existing settings.json.

    Uses --project flag since default is now global.
    """
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        with runner.isolated_filesystem(temp_dir=tmpdir):
            # Create existing settings
            claude_dir = Path(".claude")
            claude_dir.mkdir()
            existing = {"model": "opus", "customSetting": "value"}
            with open(claude_dir / "settings.json", "w") as f:
                json.dump(existing, f)

            # Install hooks
            result = runner.invoke(main, ["hooks", "install", "--project"])
            assert result.exit_code == 0
            assert "Updated" in result.output

            # Check merged settings
            with open(claude_dir / "settings.json") as f:
                config = json.load(f)
            assert config["customSetting"] == "value"  # Preserved
            assert "statusLine" in config  # Added
            assert "hooks" in config  # Added


def test_hooks_status_not_installed():
    """Test hooks status when not installed."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        with runner.isolated_filesystem(temp_dir=tmpdir):
            result = runner.invoke(main, ["hooks", "status"])
            assert result.exit_code == 0
            assert "Not configured" in result.output


def test_hooks_status_installed():
    """Test hooks status after installation.

    BL-208: Status now checks settings.json for hook configuration,
    not for copied files in .claude/hooks/.
    Uses --project flag since default is now global.
    """
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        with runner.isolated_filesystem(temp_dir=tmpdir):
            # Install first
            runner.invoke(main, ["hooks", "install", "--project"])

            # Check status
            result = runner.invoke(main, ["hooks", "status"])
            assert result.exit_code == 0
            # BL-208: Output now shows "Configured" with hook count and source path
            assert "Configured" in result.output
            assert "hook(s)" in result.output
            assert "Source:" in result.output


def test_hooks_status_json():
    """Test hooks status with JSON output.

    BL-208: Status JSON reflects settings.json configuration, not copied files.
    Uses --project flag since default is now global.
    """
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        with runner.isolated_filesystem(temp_dir=tmpdir):
            # Install first
            runner.invoke(main, ["hooks", "install", "--project"])

            # Check status
            result = runner.invoke(main, ["hooks", "status", "--json"])
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert "project" in data
            assert "global" in data
            assert data["project"]["settings_exists"] is True


def test_hooks_install_statusline_conflict():
    """Test that hooks install errors when non-bloon statusLine exists.

    BL-208: Protect existing statusLine configuration.
    Uses --project flag since default is now global.
    """
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        with runner.isolated_filesystem(temp_dir=tmpdir):
            # Create existing settings with custom statusLine
            claude_dir = Path(".claude")
            claude_dir.mkdir()
            existing = {
                "statusLine": {
                    "type": "command",
                    "command": "/custom/statusline/script.sh",
                }
            }
            with open(claude_dir / "settings.json", "w") as f:
                json.dump(existing, f)

            # Install should fail without --replace-statusline
            result = runner.invoke(main, ["hooks", "install", "--project"])
            assert result.exit_code == 1
            assert "Existing statusLine" in result.output or "existing_statusline" in result.output

            # Install should succeed with --replace-statusline
            result = runner.invoke(main, ["hooks", "install", "--project", "--replace-statusline"])
            assert result.exit_code == 0
            assert "Updated" in result.output or "Created" in result.output


def test_hooks_install_backup():
    """Test that hooks install creates backup of settings.json.

    BL-208: Backup settings before modification.
    Uses --project flag since default is now global.
    """
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        with runner.isolated_filesystem(temp_dir=tmpdir):
            # Create existing settings
            claude_dir = Path(".claude")
            claude_dir.mkdir()
            existing = {"model": "opus", "customSetting": "value"}
            with open(claude_dir / "settings.json", "w") as f:
                json.dump(existing, f)

            # Install hooks
            result = runner.invoke(main, ["hooks", "install", "--project"])
            assert result.exit_code == 0

            # Check backup was created
            backups = list(claude_dir.glob("settings-backup-bloon-*.json"))
            assert len(backups) == 1

            # Verify backup contains original content
            with open(backups[0]) as f:
                backup_content = json.load(f)
            assert backup_content == existing


def test_remove_project_local_bloon_hooks():
    """Test cleanup of project-local bloon hook references."""
    from bloon.cli.hooks import remove_project_local_bloon_hooks

    with tempfile.TemporaryDirectory() as tmpdir:
        settings_path = Path(tmpdir) / "settings.json"

        # Create settings with bloon hooks and other hooks mixed
        settings = {
            "statusLine": {
                "type": "command",
                "command": '"$CLAUDE_PROJECT_DIR"/.claude/hooks/bloon-statusline.sh',
            },
            "hooks": {
                "SessionStart": [
                    {
                        "hooks": [
                            {
                                "type": "command",
                                "command": '"$CLAUDE_PROJECT_DIR"/.claude/hooks/bloon-session-start.sh',
                            },
                            {
                                "type": "command",
                                "command": "some-other-hook.sh",
                            },
                        ]
                    }
                ],
                "SessionEnd": [
                    {
                        "hooks": [
                            {
                                "type": "command",
                                "command": '"$CLAUDE_PROJECT_DIR"/.claude/hooks/bloon-session-end.sh',
                            }
                        ]
                    }
                ],
            },
        }
        with open(settings_path, "w") as f:
            json.dump(settings, f)

        # Run cleanup
        result = remove_project_local_bloon_hooks(settings_path)

        assert result["cleaned"] is True
        assert result["hooks_removed"] == 2  # session-start and session-end
        assert result["error"] is None

        # Verify the file was modified correctly
        with open(settings_path) as f:
            cleaned = json.load(f)

        # statusLine should be preserved (not in hooks section)
        assert "statusLine" in cleaned

        # The other hook should remain
        assert "hooks" in cleaned
        assert "SessionStart" in cleaned["hooks"]
        assert len(cleaned["hooks"]["SessionStart"]) == 1
        assert len(cleaned["hooks"]["SessionStart"][0]["hooks"]) == 1
        assert "some-other-hook.sh" in cleaned["hooks"]["SessionStart"][0]["hooks"][0]["command"]

        # SessionEnd should be removed (had only bloon hook)
        assert "SessionEnd" not in cleaned["hooks"]


def test_remove_project_local_bloon_hooks_no_hooks():
    """Test cleanup when no bloon hooks present."""
    from bloon.cli.hooks import remove_project_local_bloon_hooks

    with tempfile.TemporaryDirectory() as tmpdir:
        settings_path = Path(tmpdir) / "settings.json"

        # Create settings without bloon hooks
        settings = {
            "model": "opus",
            "hooks": {
                "SessionStart": [
                    {"hooks": [{"type": "command", "command": "other-hook.sh"}]}
                ]
            },
        }
        with open(settings_path, "w") as f:
            json.dump(settings, f)

        # Run cleanup
        result = remove_project_local_bloon_hooks(settings_path)

        assert result["cleaned"] is False
        assert result["hooks_removed"] == 0


def test_remove_project_local_bloon_hooks_missing_file():
    """Test cleanup when settings file doesn't exist."""
    from bloon.cli.hooks import remove_project_local_bloon_hooks

    with tempfile.TemporaryDirectory() as tmpdir:
        settings_path = Path(tmpdir) / "nonexistent.json"

        result = remove_project_local_bloon_hooks(settings_path)

        assert result["cleaned"] is False
        assert result["error"] is None


def test_hook_alignment_update_no_focus():
    """Test alignment update with no focus set (bl-179)."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        bloon_dir = Path(tmpdir) / ".bloon"
        bloon_dir.mkdir()

        runner.env = {
            "BLOON_DB_PATH": str(db_path),
            "HOME": tmpdir,
        }

        # Run alignment update with no focus
        with runner.isolated_filesystem(temp_dir=tmpdir):
            result = runner.invoke(main, ["hook", "alignment-update", "--json"])
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data["ok"] is True
            assert data["alignment"] == "unknown"
            assert data["focus_task_id"] is None


def test_hook_alignment_update_with_focus():
    """Test alignment update with a focused task (bl-179)."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        bloon_dir = Path(tmpdir) / ".bloon"
        bloon_dir.mkdir()

        runner.env = {
            "BLOON_DB_PATH": str(db_path),
            "HOME": tmpdir,
        }

        with runner.isolated_filesystem(temp_dir=tmpdir):
            # Create a task and project
            result = runner.invoke(main, ["add", "Test task", "-p", "test", "--prefix", "te"])
            assert result.exit_code == 0

            # Extract task ID
            import re
            match = re.search(r"(te-\d+)", result.output)
            assert match is not None
            task_id = match.group(1)

            # Focus on the task
            result = runner.invoke(main, ["focus", task_id])
            assert result.exit_code == 0

            # Run alignment update - must pass --task-id explicitly since
            # alignment-update no longer falls back to cwd-based lookup (bl-185)
            result = runner.invoke(main, ["hook", "alignment-update", "--task-id", task_id, "--json"])
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data["ok"] is True
            assert data["focus_task_id"] == task_id
            # Alignment should be "on_track" since we just focused (no time has passed)
            assert data["alignment"] in ("on_track", "unknown")
            assert "signals" in data
