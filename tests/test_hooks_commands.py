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
    """Test hooks install in a fresh directory."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        with runner.isolated_filesystem(temp_dir=tmpdir):
            result = runner.invoke(main, ["hooks", "install"])
            assert result.exit_code == 0
            assert "Installed 11 hook(s)" in result.output

            # Check files were created
            hooks_dir = Path(".claude/hooks")
            assert hooks_dir.exists()
            assert (hooks_dir / "bloon-session-start.sh").exists()
            assert (hooks_dir / "bloon-session-end.sh").exists()
            assert (hooks_dir / "bloon-checkpoint.sh").exists()
            assert (hooks_dir / "bloon-statusline.sh").exists()

            # Check they're executable
            assert os.access(hooks_dir / "bloon-session-start.sh", os.X_OK)

            # Check settings.json was created
            settings = Path(".claude/settings.json")
            assert settings.exists()
            with open(settings) as f:
                config = json.load(f)
            assert "statusLine" in config
            assert "hooks" in config


def test_hooks_install_json():
    """Test hooks install with JSON output."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        with runner.isolated_filesystem(temp_dir=tmpdir):
            result = runner.invoke(main, ["hooks", "install", "--json"])
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert len(data["hooks_installed"]) == 11
            assert len(data["hooks_skipped"]) == 0
            assert data["settings_created"] is True
            assert data["errors"] == []


def test_hooks_install_skip_existing():
    """Test that hooks install skips existing files without --force."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        with runner.isolated_filesystem(temp_dir=tmpdir):
            # First install
            result = runner.invoke(main, ["hooks", "install"])
            assert result.exit_code == 0
            assert "Installed 11 hook(s)" in result.output

            # Second install should skip
            result = runner.invoke(main, ["hooks", "install"])
            assert result.exit_code == 0
            assert "Skipped 11 existing hook(s)" in result.output


def test_hooks_install_force():
    """Test hooks install with --force overwrites existing."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        with runner.isolated_filesystem(temp_dir=tmpdir):
            # First install
            result = runner.invoke(main, ["hooks", "install"])
            assert result.exit_code == 0

            # Force reinstall
            result = runner.invoke(main, ["hooks", "install", "--force"])
            assert result.exit_code == 0
            assert "Installed 11 hook(s)" in result.output
            assert "Skipped" not in result.output


def test_hooks_install_merge_settings():
    """Test that hooks install merges with existing settings.json."""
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
            result = runner.invoke(main, ["hooks", "install"])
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
    """Test hooks status after installation."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        with runner.isolated_filesystem(temp_dir=tmpdir):
            # Install first
            runner.invoke(main, ["hooks", "install"])

            # Check status
            result = runner.invoke(main, ["hooks", "status"])
            assert result.exit_code == 0
            assert "Hooks installed: 11/11" in result.output
            assert "settings.json: configured" in result.output


def test_hooks_status_json():
    """Test hooks status with JSON output."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        with runner.isolated_filesystem(temp_dir=tmpdir):
            # Install first
            runner.invoke(main, ["hooks", "install"])

            # Check status
            result = runner.invoke(main, ["hooks", "status", "--json"])
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert "project" in data
            assert "global" in data
            assert len(data["project"]["installed_hooks"]) == 11
