"""Tests for hooks CLI commands."""

import json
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
            from bloon.cli.hooks import get_hooks_source_dir

            assert (get_hooks_source_dir() / "bloon-focus-lib.sh").is_file()
            assert str(get_hooks_source_dir() / "bloon-session-start.sh") in json.dumps(config)


def test_hooks_install_global_alias(monkeypatch):
    """`bloon hooks install --global` exits 0 and installs globally.

    bl-603: --global is a compatibility alias for the default (global) scope.
    The CLI's own fix hints, AGENTS.md, and the hook scripts all instruct users
    to run `bloon hooks install --global`, so the option must be accepted.
    HOME is isolated to a temp dir and the darwin-only artifact daemon is
    skipped so the test has no machine side effects.
    """
    import bloon.cli.hooks as hooks_mod

    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        home = Path(tmpdir) / "home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("BLOON_DB_PATH", str(Path(tmpdir) / "test.db"))
        # Skip the macOS-only launchd artifact daemon install.
        monkeypatch.setattr(hooks_mod.sys, "platform", "linux")

        result = runner.invoke(main, ["hooks", "install", "--global"])
        assert result.exit_code == 0, result.output

        # Global install targets ~/.claude/settings.json.
        settings = home / ".claude" / "settings.json"
        assert settings.exists()
        with open(settings) as f:
            config = json.load(f)
        assert "hooks" in config


def test_hooks_install_global_project_conflict():
    """`--global` and `--project` together is a usage error (strict semantics)."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        with runner.isolated_filesystem(temp_dir=tmpdir):
            result = runner.invoke(main, ["hooks", "install", "--global", "--project"])
            assert result.exit_code != 0
            assert "mutually exclusive" in result.output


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
                                "command": '"$CLAUDE_PROJECT_DIR"'
                                "/.claude/hooks/bloon-session-start.sh",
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
                                "command": '"$CLAUDE_PROJECT_DIR"'
                                "/.claude/hooks/bloon-session-end.sh",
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
                "SessionStart": [{"hooks": [{"type": "command", "command": "other-hook.sh"}]}]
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
            result = runner.invoke(
                main, ["hook", "alignment-update", "--task-id", task_id, "--json"]
            )
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data["ok"] is True
            assert data["focus_task_id"] == task_id
            # Alignment should be "on_track" since we just focused (no time has passed)
            assert data["alignment"] in ("on_track", "unknown")
            assert "signals" in data


def test_is_bloon_hook_command():
    """Test is_bloon_hook_command with various command formats (BL-208)."""
    from bloon.cli.hooks import is_bloon_hook_command

    # Direct execution paths
    assert is_bloon_hook_command("/path/to/bloon-session-start.sh") is True
    assert is_bloon_hook_command("/path/bloon/hooks/bloon-statusline.sh") is True

    # Bash wrapper format (new BL-208 format)
    assert is_bloon_hook_command("/bin/bash /path/to/bloon-session-start.sh") is True
    assert is_bloon_hook_command("/bin/bash /path/to/bloon-checkpoint.sh") is True
    assert is_bloon_hook_command("bash /path/to/bloon-session-start.sh") is True  # Also works

    # With arguments
    assert is_bloon_hook_command("/bin/bash /path/to/bloon-session-start.sh --json") is True

    # Old project-local format
    cmd = '"$CLAUDE_PROJECT_DIR"/.claude/hooks/bloon-session-start.sh'
    assert is_bloon_hook_command(cmd) is True

    # Non-bloon hooks should NOT match
    assert is_bloon_hook_command("/path/to/other-hook.sh") is False
    assert is_bloon_hook_command("/bin/bash /path/to/other-hook.sh") is False

    # Third-party hooks with "bloon-" substring but different basename
    # should NOT match (false positive protection)
    assert is_bloon_hook_command("/path/to/my-bloon-fork.sh") is False
    assert is_bloon_hook_command("/bin/bash /path/to/bloon-custom.sh") is False

    # Empty/None cases
    assert is_bloon_hook_command("") is False
    assert is_bloon_hook_command(None) is False


def test_merge_settings_deep_copy():
    """Test that merge_settings does not mutate the input dict (BL-208)."""
    from bloon.cli.hooks import merge_settings

    # Create target with nested hooks structure
    target = {
        "model": "opus",
        "hooks": {
            "SessionStart": [
                {"hooks": [{"type": "command", "command": "/bin/bash /old/bloon-session-start.sh"}]}
            ]
        },
    }

    # Store original for comparison
    import copy

    target_copy = copy.deepcopy(target)

    source = {
        "hooks": {
            "SessionStart": [
                {"hooks": [{"type": "command", "command": "/bin/bash /new/bloon-session-start.sh"}]}
            ]
        }
    }

    # Merge should not mutate target
    result = merge_settings(target, source, replace_bloon_hooks=True)

    # Target should be unchanged
    assert target == target_copy

    # Result should have the new hook
    assert result != target
    assert "model" in result
    assert "hooks" in result


def test_generate_settings_bash_format():
    """Test that generated settings use '/bin/bash <scriptpath>' format (BL-208)."""
    from pathlib import Path

    from bloon.cli.hooks import generate_settings_for_source_hooks

    settings = generate_settings_for_source_hooks(Path("/test/bloon/hooks"))

    # Check statusLine uses /bin/bash format (not PATH-dependent 'bash')
    assert settings["statusLine"]["command"].startswith("/bin/bash ")
    assert "/test/bloon/hooks/bloon-statusline.sh" in settings["statusLine"]["command"]

    # Check hooks use /bin/bash format
    session_start_cmd = settings["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    assert session_start_cmd.startswith("/bin/bash ")
    assert "/test/bloon/hooks/bloon-session-start.sh" in session_start_cmd


def test_daemon_plist_uses_source_dir(monkeypatch, tmp_path):
    """Test that artifact daemon plist uses source hooks directory (BL-208 regression test).

    The daemon plist must point to the source hooks directory, not ~/.claude/hooks/.
    This is a critical regression test for the P0 daemon path bug.

    HOME is redirected to a temp dir so the plist lands outside the real
    ~/Library/LaunchAgents, and the conftest launchctl stub keeps the real
    launchd job untouched.
    """
    from bloon.cli.hooks import get_hooks_source_dir, install_artifact_daemon

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    source_dir = get_hooks_source_dir()

    install_artifact_daemon(source_dir, source_dir, force=True)

    plist_path = home / "Library" / "LaunchAgents" / "com.bloon.artifact-watcher.plist"
    assert plist_path.exists()
    content = plist_path.read_text()
    # Verify it does NOT contain .claude/hooks (old broken path)
    assert ".claude/hooks" not in content, "Plist should not reference .claude/hooks"
    # Verify it DOES contain the source hooks directory
    assert str(source_dir) in content, f"Plist should reference source dir: {source_dir}"


def test_launchctl_is_stubbed_in_suite():
    """The conftest stub shadows the real launchctl for every test."""
    import shutil
    import subprocess

    resolved = shutil.which("launchctl")
    assert resolved is not None
    assert "launchctl-stub-bin" in resolved
    result = subprocess.run(["launchctl", "list"], capture_output=True, text=True)
    assert result.returncode == 1
    assert "blocked" in result.stderr
