"""Tests for bloon init command."""

import json
import tempfile
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli.main import main


@pytest.fixture
def runner():
    """Create a CLI runner with isolated database and config."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        config_path = Path(tmpdir) / "config.yaml"
        runner.env = {
            "BLOON_DB_PATH": str(db_path),
            "BLOON_CONFIG_PATH": str(config_path),
        }
        yield runner


def test_init_help(runner):
    """Test help text displays correctly."""
    result = runner.invoke(main, ["init", "--help"])
    assert result.exit_code == 0
    assert "Initialize work alignment" in result.output


def test_init_new_project_json(runner):
    """Test new project detection in JSON mode."""
    with runner.isolated_filesystem():
        result = runner.invoke(main, ["init", "--json"])
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert data["ok"] is True
        assert data["project_type"] == "new"
        assert data["action"] == "detected"
        assert "suggested_repo" in data


def test_init_bloon_only_project(runner):
    """Test bloon-only project initialization."""
    with runner.isolated_filesystem():
        # Create project-config.yaml
        config_path = Path("project-config.yaml")
        config_path.write_text("""
schema_version: 1
repo: test-project
description: Test project
task:
  default_priority: 2
  autofocus: true
""")

        # Create project and task in database
        result = runner.invoke(
            main,
            ["add", "Test task", "-p", "test-project", "--prefix", "tp"],
        )
        assert result.exit_code == 0

        # Run init
        result = runner.invoke(main, ["init", "--json"])
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert data["ok"] is True
        assert data["project_type"] == "bloon_only"
        assert data["project"] == "test-project"
        assert "open_tasks" in data
        assert data["open_tasks"]["total"] >= 1


def test_init_no_focus_flag(runner):
    """Test --no-focus prevents focus setting."""
    with runner.isolated_filesystem():
        config_path = Path("project-config.yaml")
        config_path.write_text("""
schema_version: 1
repo: test-project
""")

        result = runner.invoke(
            main,
            ["add", "Test task", "-p", "test-project", "--prefix", "tp"],
        )

        result = runner.invoke(main, ["init", "--no-focus", "--json"])
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert data["focus"] is None


def test_init_autofocus_disabled_in_config(runner):
    """Test autofocus: false in config prevents focus."""
    with runner.isolated_filesystem():
        config_path = Path("project-config.yaml")
        config_path.write_text("""
schema_version: 1
repo: test-project
task:
  autofocus: false
""")

        result = runner.invoke(
            main,
            ["add", "Test task", "-p", "test-project", "--prefix", "tp"],
        )

        result = runner.invoke(main, ["init", "--json"])
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert data["focus"] is None


def test_init_creates_project_config_yes(runner):
    """Test new project flow creates config file with --yes."""
    with runner.isolated_filesystem():
        result = runner.invoke(
            main,
            ["init", "--yes"],
        )

        # Should create project-config.yaml
        config_path = Path("project-config.yaml")
        assert config_path.exists()

        # Verify content
        content = config_path.read_text()
        assert "schema_version: 1" in content


def test_init_priority_ordering(runner):
    """Test focus selection prioritizes correctly."""
    with runner.isolated_filesystem():
        config_path = Path("project-config.yaml")
        config_path.write_text("""
schema_version: 1
repo: test-project
""")

        # Create P2 task first
        runner.invoke(
            main,
            ["add", "Low priority", "-p", "test-project", "--prefix", "tp", "--priority", "2"],
        )

        # Create P1 task second
        runner.invoke(
            main,
            ["add", "High priority", "-p", "test-project", "--priority", "1"],
        )

        result = runner.invoke(main, ["init", "--json"])
        data = json.loads(result.output)

        # Should focus on P1 task (higher priority)
        assert data["focus"] is not None
        assert "High priority" in data["focus"]["title"]


def test_init_task_statistics(runner):
    """Test task statistics are correctly calculated."""
    with runner.isolated_filesystem():
        config_path = Path("project-config.yaml")
        config_path.write_text("""
schema_version: 1
repo: test-project
""")

        # Create tasks with different priorities
        runner.invoke(
            main,
            ["add", "P1 task", "-p", "test-project", "--prefix", "tp", "--priority", "1"],
        )
        runner.invoke(
            main,
            ["add", "P2 task 1", "-p", "test-project", "--priority", "2"],
        )
        runner.invoke(
            main,
            ["add", "P2 task 2", "-p", "test-project", "--priority", "2"],
        )

        result = runner.invoke(main, ["init", "--json"])
        data = json.loads(result.output)

        assert data["open_tasks"]["p1"] == 1
        assert data["open_tasks"]["p2"] == 2
        assert data["open_tasks"]["total"] == 3


def test_init_no_tasks(runner):
    """Test init with no tasks in project."""
    with runner.isolated_filesystem():
        config_path = Path("project-config.yaml")
        config_path.write_text("""
schema_version: 1
repo: test-project
""")

        result = runner.invoke(main, ["init", "--json"])
        data = json.loads(result.output)

        assert data["ok"] is True
        assert data["open_tasks"]["total"] == 0
        assert data["focus"] is None


def test_init_git_context(runner):
    """Test git context is included when in git repo."""
    import subprocess

    with runner.isolated_filesystem():
        # Initialize git repo
        subprocess.run(["git", "init"], capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@test.com"], capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test"], capture_output=True)

        # Create a file and commit
        Path("test.txt").write_text("test")
        subprocess.run(["git", "add", "test.txt"], capture_output=True)
        subprocess.run(["git", "commit", "-m", "Initial"], capture_output=True)

        config_path = Path("project-config.yaml")
        config_path.write_text("""
schema_version: 1
repo: test-project
""")

        result = runner.invoke(main, ["init", "--json"])
        data = json.loads(result.output)

        assert data["git"] is not None
        assert "branch" in data["git"]
        assert "commit" in data["git"]


def test_init_new_project_detects_directory_name(runner):
    """Test new project detection uses directory name."""
    with runner.isolated_filesystem() as fs:
        # Create a subdirectory and run from there
        subdir = Path("my-cool-project")
        subdir.mkdir()

        import os
        os.chdir(subdir)

        result = runner.invoke(main, ["init", "--json"])
        data = json.loads(result.output)

        assert data["project_type"] == "new"
        assert data["suggested_repo"] == "my-cool-project"
