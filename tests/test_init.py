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
    assert "Set up the current project" in result.output


def test_init_new_project_json(runner, tmp_path, monkeypatch):
    """Test new project detection in JSON mode."""
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(main, ["init", "--json"])
    assert result.exit_code == 0

    data = json.loads(result.output)
    assert data["ok"] is True
    assert data["project_type"] == "new"
    assert data["action"] == "detected"
    assert "settings" in data
    assert "repo" in data["settings"]
    assert "suggested_prefix" in data


def test_init_bloon_only_project(runner, tmp_path, monkeypatch):
    """Test bloon-only project initialization."""
    monkeypatch.chdir(tmp_path)
    # Create project-config.yaml
    config_path = tmp_path / "project-config.yaml"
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


def test_init_no_focus_flag(runner, tmp_path, monkeypatch):
    """Test --no-focus prevents focus setting."""
    monkeypatch.chdir(tmp_path)
    config_path = tmp_path / "project-config.yaml"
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


def test_init_autofocus_disabled_in_config(runner, tmp_path, monkeypatch):
    """Test autofocus: false in config prevents focus."""
    monkeypatch.chdir(tmp_path)
    config_path = tmp_path / "project-config.yaml"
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


def test_init_creates_project_config_yes(runner, tmp_path, monkeypatch):
    """Test new project flow creates config file with --yes."""
    monkeypatch.chdir(tmp_path)
    runner.invoke(
        main,
        ["init", "--yes"],
    )

    # Should create project-config.yaml
    config_path = tmp_path / "project-config.yaml"
    assert config_path.exists()

    # Verify content
    content = config_path.read_text()
    assert "schema_version: 1" in content


def test_init_priority_ordering(runner, tmp_path, monkeypatch):
    """Test focus selection prioritizes correctly."""
    monkeypatch.chdir(tmp_path)
    config_path = tmp_path / "project-config.yaml"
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


def test_init_task_statistics(runner, tmp_path, monkeypatch):
    """Test task statistics are correctly calculated."""
    monkeypatch.chdir(tmp_path)
    config_path = tmp_path / "project-config.yaml"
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


def test_init_no_tasks(runner, tmp_path, monkeypatch):
    """Test init with no tasks in project."""
    monkeypatch.chdir(tmp_path)
    config_path = tmp_path / "project-config.yaml"
    config_path.write_text("""
schema_version: 1
repo: test-project
""")

    result = runner.invoke(main, ["init", "--json"])
    data = json.loads(result.output)

    assert data["ok"] is True
    assert data["open_tasks"]["total"] == 0
    assert data["focus"] is None


def test_init_git_context(runner, tmp_path, monkeypatch):
    """Test git context is included when in git repo."""
    import subprocess

    monkeypatch.chdir(tmp_path)
    # Initialize git repo
    subprocess.run(["git", "init"], capture_output=True)
    subprocess.run(["git", "config", "user.email", "user@example.test"], capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], capture_output=True)

    # Create a file and commit
    (tmp_path / "test.txt").write_text("test")
    subprocess.run(["git", "add", "test.txt"], capture_output=True)
    subprocess.run(["git", "commit", "-m", "Initial"], capture_output=True)

    config_path = tmp_path / "project-config.yaml"
    config_path.write_text("""
schema_version: 1
repo: test-project
""")

    result = runner.invoke(main, ["init", "--json"])
    data = json.loads(result.output)

    assert data["git"] is not None
    assert "branch" in data["git"]
    assert "commit" in data["git"]


def test_init_new_project_detects_directory_name(runner, tmp_path, monkeypatch):
    """Test new project detection uses directory name."""
    monkeypatch.chdir(tmp_path)
    # Create a subdirectory and run from there
    subdir = tmp_path / "my-cool-project"
    subdir.mkdir()

    monkeypatch.chdir(subdir)

    result = runner.invoke(main, ["init", "--json"])
    data = json.loads(result.output)

    assert data["project_type"] == "new"
    assert data["settings"]["repo"] == "my-cool-project"


def test_init_dry_run(runner, tmp_path, monkeypatch):
    """Test --dry-run shows settings without creating anything."""
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(main, ["init", "--dry-run"])
    assert result.exit_code == 0
    assert "Detected settings" in result.output
    assert "repo:" in result.output
    assert "canonical_branch:" in result.output

    # Should NOT create the file
    assert not (tmp_path / "project-config.yaml").exists()


def test_init_dry_run_json(runner, tmp_path, monkeypatch):
    """Test --dry-run --json returns settings as JSON."""
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(main, ["init", "--dry-run", "--json"])
    assert result.exit_code == 0

    data = json.loads(result.output)
    assert data["ok"] is True
    assert data["action"] == "dry_run"
    assert "settings" in data
    assert data["settings"]["schema_version"] == 1
    assert "canonical_branch" in data["settings"]
    assert "sync" not in data["settings"]
    assert "worktrees" in data["settings"]
    assert "suggested_prefix" in data

    # Should NOT create the file
    assert not (tmp_path / "project-config.yaml").exists()


def test_init_comprehensive_config_yes(runner, tmp_path, monkeypatch):
    """Test --yes creates comprehensive config (not minimal)."""
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(main, ["init", "--yes"])
    assert result.exit_code == 0

    config_path = tmp_path / "project-config.yaml"
    assert config_path.exists()

    content = config_path.read_text()
    # Comprehensive config should have all sections
    assert "schema_version: 1" in content
    assert "canonical_branch:" in content
    assert "task:" in content
    for unused in ("sync:", "hooks:", "color_palette:", "landing_branch:"):
        assert unused not in content
    assert "worktrees:" in content
    assert "name: primary" in content


def test_init_detect_settings_git_repo(runner, tmp_path, monkeypatch):
    """Test detection from a git repo picks up branch and remote."""
    import subprocess

    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-b", "main"], capture_output=True)
    subprocess.run(["git", "config", "user.email", "user@example.test"], capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], capture_output=True)

    (tmp_path / "test.txt").write_text("test")
    subprocess.run(["git", "add", "test.txt"], capture_output=True)
    subprocess.run(["git", "commit", "-m", "Initial"], capture_output=True)

    result = runner.invoke(main, ["init", "--dry-run", "--json"])
    data = json.loads(result.output)

    assert data["settings"]["canonical_branch"] == "main"


def test_init_detect_description_from_readme(runner, tmp_path, monkeypatch):
    """Test description detection from README.md."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "README.md").write_text("# My Awesome Project\n\nSome content here.")

    result = runner.invoke(main, ["init", "--dry-run", "--json"])
    data = json.loads(result.output)

    assert data["settings"]["description"] == "My Awesome Project"


class TestAgentsMdDetection:
    """Tests for AGENTS.md Task Management section detection during init."""

    def test_signals_needs_section_when_agents_md_exists(self, runner, tmp_path, monkeypatch):
        """When AGENTS.md exists without Task Management, signal it."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / "AGENTS.md").write_text("# My Project\n\nOverview.\n")

        result = runner.invoke(main, ["init", "--yes"])
        assert result.exit_code == 0
        assert "Task Management" in result.output
        # Should NOT modify the file
        assert (tmp_path / "AGENTS.md").read_text() == "# My Project\n\nOverview.\n"

    def test_suggests_the_start_skill_only_when_it_is_installed(
        self, runner, tmp_path, monkeypatch
    ):
        """A user's own /start is not bloon's, and hooks are never pushed."""
        home = tmp_path / "home"
        mine = home / ".claude" / "skills" / "start"
        mine.mkdir(parents=True)
        (mine / "SKILL.md").write_text("mine")
        monkeypatch.setenv("HOME", str(home))
        for name in ("one", "two"):
            (tmp_path / name).mkdir()

        monkeypatch.chdir(tmp_path / "one")
        output = runner.invoke(main, ["init", "--yes"]).output
        assert "start skill" not in output and "/start" not in output
        assert "ooks" not in output
        assert "It will be on-1." in output

        (mine / "SKILL.md").unlink()
        mine.rmdir()
        assert runner.invoke(main, ["skills", "install", "start"]).exit_code == 0
        monkeypatch.chdir(tmp_path / "two")
        assert "start skill" in runner.invoke(main, ["init", "--yes"]).output

    def test_no_signal_when_no_agents_md(self, runner, tmp_path, monkeypatch):
        """When no AGENTS.md exists, no tip is shown."""
        monkeypatch.chdir(tmp_path)
        result = runner.invoke(main, ["init", "--yes"])
        assert result.exit_code == 0
        assert "Add a Task Management section" not in result.output

    def test_no_signal_when_section_already_exists(self, runner, tmp_path, monkeypatch):
        """When Task Management section exists, no tip is shown."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / "AGENTS.md").write_text("# My Project\n\n## Task Management\n\nAlready here.\n")

        result = runner.invoke(main, ["init", "--yes"])
        assert result.exit_code == 0
        assert "Add a Task Management section" not in result.output

    def test_detects_claude_md_fallback(self, runner, tmp_path, monkeypatch):
        """When only CLAUDE.md exists, still detects need."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / "CLAUDE.md").write_text("# My Project\n")

        result = runner.invoke(main, ["init", "--yes"])
        assert result.exit_code == 0
        assert "Task Management" in result.output
        # Should NOT modify the file
        assert (tmp_path / "CLAUDE.md").read_text() == "# My Project\n"

    def test_case_insensitive_detection(self, runner, tmp_path, monkeypatch):
        """Detection is case-insensitive for existing sections."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / "AGENTS.md").write_text("# My Project\n\n## task management\n\nHere.\n")

        result = runner.invoke(main, ["init", "--yes"])
        assert result.exit_code == 0
        assert "Add a Task Management section" not in result.output

    def test_dry_run_json_reports_agents_md_needs_section(self, runner, tmp_path, monkeypatch):
        """dry-run --json should report agents_md: needs_section."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / "AGENTS.md").write_text("# My Project\n\nOverview.\n")

        result = runner.invoke(main, ["init", "--dry-run", "--json"])
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert data["agents_md"] == "needs_section"

    def test_dry_run_json_reports_agents_md_has_section(self, runner, tmp_path, monkeypatch):
        """dry-run --json should report has_section when section exists."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / "AGENTS.md").write_text("# My Project\n\n## Task Management\n\nDone.\n")

        result = runner.invoke(main, ["init", "--dry-run", "--json"])
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert data["agents_md"] == "has_section"

    def test_dry_run_json_reports_agents_md_no_file(self, runner, tmp_path, monkeypatch):
        """dry-run --json should report no_file when AGENTS.md missing."""
        monkeypatch.chdir(tmp_path)
        result = runner.invoke(main, ["init", "--dry-run", "--json"])
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert data["agents_md"] == "no_file"
