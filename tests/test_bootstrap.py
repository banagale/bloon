"""Tests for bloon bootstrap command."""

import json
import tempfile
from pathlib import Path

from click.testing import CliRunner

from bloon.cli.main import main


def _make_runner():
    """Create a CliRunner with isolated DB."""
    runner = CliRunner()
    tmpdir = tempfile.mkdtemp()
    db_path = Path(tmpdir) / "test.db"
    config_path = Path(tmpdir) / "config.yaml"
    runner.env = {
        "BLOON_DB_PATH": str(db_path),
        "BLOON_CONFIG_PATH": str(config_path),
    }
    return runner, tmpdir


def _setup_project(runner):
    """Register a test project."""
    result = runner.invoke(main, ["add", "Setup task", "-p", "testproj", "--prefix", "tp"])
    assert result.exit_code == 0, result.output
    return result


def test_bootstrap_help():
    runner = CliRunner()
    result = runner.invoke(main, ["bootstrap", "--help"])
    assert result.exit_code == 0
    assert "Seed project task list" in result.output


def test_bootstrap_scan_priority_items():
    runner, tmpdir = _make_runner()
    _setup_project(runner)

    with runner.isolated_filesystem():
        Path("AGENTS.md").write_text(
            "## Current Priority Items\n\n"
            "1. **[HIGH]** Fix the authentication bug\n"
            "2. **[LOW]** Refactor the database layer\n"
            "3. **[MEDIUM]** Add user notifications\n"
        )
        result = runner.invoke(main, ["bootstrap", "--scan", "--json", "-p", "testproj"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["unique"] == 3
        titles = [c["title"] for c in data["candidates"]]
        assert "Fix the authentication bug" in titles
        # Check priority mapping
        for c in data["candidates"]:
            if "authentication" in c["title"]:
                assert c["priority"] == 1  # HIGH
            elif "database" in c["title"]:
                assert c["priority"] == 3  # LOW
            elif "notifications" in c["title"]:
                assert c["priority"] == 2  # MEDIUM


def test_bootstrap_scan_checkboxes():
    runner, tmpdir = _make_runner()
    _setup_project(runner)

    with runner.isolated_filesystem():
        Path("TODO.md").write_text(
            "# Todo List\n\n"
            "- [ ] Write integration tests for API\n"
            "- [x] Deploy to staging\n"
            "- [ ] Update documentation for v2\n"
            "- [ ] Short\n"  # Too short, should be skipped
        )
        result = runner.invoke(main, ["bootstrap", "--scan", "--json", "-p", "testproj"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        titles = [c["title"] for c in data["candidates"]]
        assert "Write integration tests for API" in titles
        assert "Update documentation for v2" in titles
        # Checked items should not appear
        assert "Deploy to staging" not in titles
        # Short items should not appear
        assert "Short" not in titles


def test_bootstrap_scan_goal_sections():
    runner, tmpdir = _make_runner()
    _setup_project(runner)

    with runner.isolated_filesystem():
        Path("README.md").write_text(
            "# My Project\n\n"
            "Some description here.\n\n"
            "## Roadmap\n\n"
            "- Add authentication support\n"
            "- Implement caching layer\n"
            "- Write comprehensive tests\n\n"
            "## Other section\n\n"
            "Not tasks.\n"
        )
        result = runner.invoke(main, ["bootstrap", "--scan", "--json", "-p", "testproj"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        titles = [c["title"] for c in data["candidates"]]
        assert "Add authentication support" in titles
        assert "Implement caching layer" in titles


def test_bootstrap_scan_inbox():
    runner, tmpdir = _make_runner()
    _setup_project(runner)

    with runner.isolated_filesystem():
        Path("inbox").mkdir()
        Path("inbox/fix-login-flow.md").write_text(
            "STATUS: ACTION REQUIRED\n\nThe login flow is broken for SSO users.\n"
        )
        Path("inbox/notes.txt").write_text("Just some notes, no status header.\n")
        result = runner.invoke(main, ["bootstrap", "--scan", "--json", "-p", "testproj"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        titles = [c["title"] for c in data["candidates"]]
        assert "Fix Login Flow" in titles


def test_bootstrap_inbox_one_per_doc():
    """Inbox should emit one candidate per document, not per checkbox."""
    runner, tmpdir = _make_runner()
    _setup_project(runner)

    with runner.isolated_filesystem():
        Path("inbox").mkdir()
        Path("inbox/tree-removal.md").write_text(
            "# Tree Removal Project\n\n"
            "**Status:** ACTION REQUIRED\n"
            "**Priority:** HIGH\n\n"
            "## Checklist\n"
            "- [ ] Get estimates\n"
            "- [ ] Submit permit\n"
            "- [ ] Schedule removal\n"
            "- [x] Decide on vendor\n"
        )
        result = runner.invoke(main, ["bootstrap", "--scan", "--json", "-p", "testproj"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        # Should be ONE candidate (the doc), not 3 (the checkboxes)
        assert data["unique"] == 1
        assert data["candidates"][0]["title"] == "Tree Removal Project"
        assert data["candidates"][0]["priority"] == 1  # HIGH


def test_bootstrap_agents_md_not_over_scanned():
    """AGENTS.md should only yield explicit priority items, not checkboxes."""
    runner, tmpdir = _make_runner()
    _setup_project(runner)

    with runner.isolated_filesystem():
        Path("AGENTS.md").write_text(
            "# My Project\n\n"
            "## Task Management\n\n"
            "- Use bloon for tracking\n"
            "- [ ] This is instructional, not a task\n\n"
            "## Current Priority Items\n\n"
            "1. **[HIGH]** Fix the critical bug\n"
        )
        result = runner.invoke(main, ["bootstrap", "--scan", "--json", "-p", "testproj"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        titles = [c["title"] for c in data["candidates"]]
        # Should get the priority item but NOT the checkbox or bullet
        assert "Fix the critical bug" in titles
        assert "This is instructional, not a task" not in titles
        assert "Use bloon for tracking" not in titles


def test_bootstrap_from_file():
    runner, tmpdir = _make_runner()
    _setup_project(runner)

    candidates = [
        {"title": "Task from file one", "priority": 1, "tags": "backend"},
        {"title": "Task from file two", "priority": 3},
    ]
    candidates_file = Path(tmpdir) / "candidates.json"
    candidates_file.write_text(json.dumps(candidates))

    result = runner.invoke(
        main, ["bootstrap", "--file", str(candidates_file), "--json", "-p", "testproj"]
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["unique"] == 2
    assert data["candidates"][0]["title"] == "Task from file one"


def test_bootstrap_dry_run():
    runner, tmpdir = _make_runner()
    _setup_project(runner)

    with runner.isolated_filesystem():
        Path("TODO.md").write_text("- [ ] Implement feature X for release\n")
        result = runner.invoke(main, ["bootstrap", "--scan", "--dry-run", "-p", "testproj"])
        assert result.exit_code == 0, result.output
        assert "Dry run" in result.output
        assert "1 task(s) would be created" in result.output


def test_bootstrap_dry_run_json():
    runner, tmpdir = _make_runner()
    _setup_project(runner)

    with runner.isolated_filesystem():
        Path("TODO.md").write_text("- [ ] Implement feature X for release\n")
        result = runner.invoke(
            main,
            ["bootstrap", "--scan", "--dry-run", "--json", "-p", "testproj"],
        )
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["unique"] == 1
        assert "candidates" in data


def test_bootstrap_dedup():
    runner, tmpdir = _make_runner()
    _setup_project(runner)

    # The setup task "Setup task" already exists.
    # Create a candidate with matching title.
    candidates = [
        {"title": "Setup task", "priority": 2},
        {"title": "Brand new task here", "priority": 1},
    ]
    candidates_file = Path(tmpdir) / "candidates.json"
    candidates_file.write_text(json.dumps(candidates))

    result = runner.invoke(
        main, ["bootstrap", "--file", str(candidates_file), "--json", "-p", "testproj"]
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["unique"] == 1
    assert data["duplicates"] == 1
    assert data["candidates"][0]["title"] == "Brand new task here"


def test_bootstrap_creates_tasks():
    runner, tmpdir = _make_runner()
    _setup_project(runner)

    candidates = [
        {"title": "Bootstrap created task one", "priority": 1},
        {"title": "Bootstrap created task two", "priority": 2, "tags": "test"},
    ]
    candidates_file = Path(tmpdir) / "candidates.json"
    candidates_file.write_text(json.dumps(candidates))

    result = runner.invoke(
        main,
        ["bootstrap", "--file", str(candidates_file), "--yes", "-p", "testproj"],
    )
    assert result.exit_code == 0, result.output
    assert "Created 2 task(s)" in result.output

    # Verify tasks exist in DB
    result = runner.invoke(main, ["list", "-p", "testproj", "--json"])
    assert result.exit_code == 0, result.output
    tasks = json.loads(result.output)
    titles = [t["title"] for t in tasks]
    assert "Bootstrap created task one" in titles
    assert "Bootstrap created task two" in titles


def test_bootstrap_empty_scan():
    runner, tmpdir = _make_runner()
    _setup_project(runner)

    with runner.isolated_filesystem():
        # No scannable files
        result = runner.invoke(main, ["bootstrap", "--scan", "--json", "-p", "testproj"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["candidates"] == []


def test_bootstrap_idempotent():
    """Running bootstrap twice should skip already-created tasks."""
    runner, tmpdir = _make_runner()
    _setup_project(runner)

    candidates = [{"title": "Idempotent test task", "priority": 2}]
    candidates_file = Path(tmpdir) / "candidates.json"
    candidates_file.write_text(json.dumps(candidates))

    # First run - creates
    result = runner.invoke(
        main,
        ["bootstrap", "--file", str(candidates_file), "--yes", "-p", "testproj"],
    )
    assert result.exit_code == 0, result.output
    assert "Created 1 task(s)" in result.output

    # Second run - skips
    result = runner.invoke(
        main,
        ["bootstrap", "--file", str(candidates_file), "--json", "-p", "testproj"],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["unique"] == 0
    assert data["duplicates"] == 1


def test_bootstrap_symlink_dedup():
    """CLAUDE.md -> AGENTS.md symlink should not cause double scanning."""
    runner, tmpdir = _make_runner()
    _setup_project(runner)

    with runner.isolated_filesystem():
        Path("AGENTS.md").write_text(
            "## Priority Items\n\n1. **[HIGH]** Build the widget system properly\n"
        )
        Path("CLAUDE.md").symlink_to("AGENTS.md")

        result = runner.invoke(main, ["bootstrap", "--scan", "--json", "-p", "testproj"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        # Should only appear once despite two file paths
        matching = [c for c in data["candidates"] if "widget" in c["title"].lower()]
        assert len(matching) == 1


def test_bootstrap_scan_reports_each_todo_once_and_names_files():
    runner, tmpdir = _make_runner()
    _setup_project(runner)
    (Path(tmpdir) / "README.md").write_text(
        "# Example\n## TODO\n- [ ] Add dark mode\n- [ ] Write parser tests\n"
    )
    import os

    old = os.getcwd()
    os.chdir(tmpdir)
    try:
        result = runner.invoke(main, ["bootstrap", "--scan", "--dry-run", "-p", "testproj"])
        as_json = runner.invoke(main, ["bootstrap", "--scan", "--json", "-p", "testproj"])
    finally:
        os.chdir(old)
    assert result.exit_code == 0, result.output
    assert "Scanned: README.md" in result.output
    assert "Skipped" not in result.output
    assert "2 task(s) would be created" in result.output
    data = json.loads(as_json.output)
    assert data["scanned"] == ["README.md"]
    assert data["duplicates"] == 0
    assert len(data["candidates"]) == 2


def test_dedup_ignores_substring_matches_with_short_existing_title():
    from bloon.cli.bootstrap import _deduplicate

    existing = [{"title": "d"}, {"title": "Write docs"}]
    candidates = [
        {"title": "Add dark mode"},
        {"title": "Deploy"},
        {"title": "  write   DOCS "},
        {"title": "Write docs for the parser"},
    ]
    unique, skipped = _deduplicate(candidates, existing)
    assert [c["title"] for c in unique] == [
        "Add dark mode",
        "Deploy",
        "Write docs for the parser",
    ]
    assert [c["title"] for c in skipped] == ["  write   DOCS "]
