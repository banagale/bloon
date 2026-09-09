"""Tests for @path file reference support."""

import json
import tempfile
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.cli.common import resolve_file_reference

# =============================================================================
# Unit tests for resolve_file_reference
# =============================================================================


def test_resolve_none():
    assert resolve_file_reference(None) is None


def test_resolve_plain_text():
    assert resolve_file_reference("inline text") == "inline text"


def test_resolve_file():
    with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False) as f:
        f.write("file content here\n")
        f.flush()
        result = resolve_file_reference(f"@{f.name}")
        assert result == "file content here"


def test_resolve_file_strips_whitespace():
    with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False) as f:
        f.write("\n  content with whitespace  \n\n")
        f.flush()
        result = resolve_file_reference(f"@{f.name}")
        assert result == "content with whitespace"


def test_resolve_file_multiline():
    with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False) as f:
        f.write("## Heading\n\n- item 1\n- item 2\n| col | col |\n")
        f.flush()
        result = resolve_file_reference(f"@{f.name}")
        assert "## Heading" in result
        assert "| col | col |" in result


def test_resolve_file_not_found():
    with pytest.raises(click.BadParameter, match="File not found"):
        resolve_file_reference("@/nonexistent/file.md")


def test_resolve_bare_at():
    with pytest.raises(click.BadParameter, match="@ requires a file path"):
        resolve_file_reference("@")


def test_resolve_tilde_expansion():
    """Test that ~ is expanded in file paths."""
    # We can't easily test this without creating a file in home,
    # but we can test that the path is expanded (it won't find the file)
    with pytest.raises(click.BadParameter, match="File not found"):
        resolve_file_reference("@~/nonexistent-bloon-test-file.md")


# =============================================================================
# CLI integration tests
# =============================================================================


def _extract_task_id(output: str) -> str:
    """Extract task ID from CLI output."""
    for line in output.splitlines():
        if "Created" in line:
            parts = line.split()
            return parts[1].rstrip(":")
    return output.split()[1].rstrip(":")


def test_add_desc_from_file():
    """Test bloon add --desc @path."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"

        desc_file = Path(tmpdir) / "desc.md"
        desc_file.write_text("## Description\n\nRich markdown content.\n")

        result = runner.invoke(
            main,
            ["add", "Test task", "-p", "test", "--prefix", "te", "--desc", f"@{desc_file}"],
            env={"BLOON_DB_PATH": str(db_path)},
        )
        assert result.exit_code == 0, result.output

        task_id = _extract_task_id(result.output)
        result = runner.invoke(
            main,
            ["show", task_id, "--json"],
            env={"BLOON_DB_PATH": str(db_path)},
        )
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert "Rich markdown content" in data["description"]


def test_add_done_when_from_file():
    """Test bloon add --done-when @path."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"

        criteria_file = Path(tmpdir) / "criteria.md"
        criteria_file.write_text("- Step 1 done\n- Step 2 done\n")

        result = runner.invoke(
            main,
            [
                "add",
                "Test task",
                "-p",
                "test",
                "--prefix",
                "te",
                "--done-when",
                f"@{criteria_file}",
            ],
            env={"BLOON_DB_PATH": str(db_path)},
        )
        assert result.exit_code == 0, result.output

        task_id = _extract_task_id(result.output)
        result = runner.invoke(
            main,
            ["show", task_id, "--json"],
            env={"BLOON_DB_PATH": str(db_path)},
        )
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert "Step 1 done" in data["done_when"]


def test_add_note_from_file():
    """Test bloon add --note @path."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"

        note_file = Path(tmpdir) / "note.md"
        note_file.write_text("This is a long note from a file.\n")

        result = runner.invoke(
            main,
            ["add", "Test task", "-p", "test", "--prefix", "te", "--note", f"@{note_file}"],
            env={"BLOON_DB_PATH": str(db_path)},
        )
        assert result.exit_code == 0, result.output

        task_id = _extract_task_id(result.output)
        result = runner.invoke(
            main,
            ["comment", task_id, "--list", "--json"],
            env={"BLOON_DB_PATH": str(db_path)},
        )
        assert result.exit_code == 0
        comments = json.loads(result.output)
        assert len(comments) >= 1
        assert "long note from a file" in comments[0]["body"]


def test_add_desc_inline_still_works():
    """Test that inline --desc still works (no regression)."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"

        result = runner.invoke(
            main,
            [
                "add",
                "Test task",
                "-p",
                "test",
                "--prefix",
                "te",
                "--desc",
                "plain inline description",
            ],
            env={"BLOON_DB_PATH": str(db_path)},
        )
        assert result.exit_code == 0, result.output

        task_id = _extract_task_id(result.output)
        result = runner.invoke(
            main,
            ["show", task_id, "--json"],
            env={"BLOON_DB_PATH": str(db_path)},
        )
        data = json.loads(result.output)
        assert data["description"] == "plain inline description"


def test_add_desc_file_not_found():
    """Test that @nonexistent gives a clear error."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"

        result = runner.invoke(
            main,
            [
                "add",
                "Test task",
                "-p",
                "test",
                "--prefix",
                "te",
                "--desc",
                "@/tmp/nonexistent-bloon-test-file.md",
            ],
            env={"BLOON_DB_PATH": str(db_path)},
        )
        assert result.exit_code != 0
        assert "File not found" in result.output


def test_edit_done_when_from_file():
    """Test bloon edit --done-when @path."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(
            main,
            ["add", "Test task", "-p", "test", "--prefix", "te"],
            env=env,
        )
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        criteria_file = Path(tmpdir) / "criteria.md"
        criteria_file.write_text("- All tests pass\n- Docs updated\n")

        result = runner.invoke(
            main,
            ["edit", task_id, "--done-when", f"@{criteria_file}"],
            env=env,
        )
        assert result.exit_code == 0, result.output

        result = runner.invoke(main, ["show", task_id, "--json"], env=env)
        data = json.loads(result.output)
        assert "All tests pass" in data["done_when"]


def test_comment_from_file():
    """Test bloon comment <task> @path."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(
            main,
            ["add", "Test task", "-p", "test", "--prefix", "te"],
            env=env,
        )
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        note_file = Path(tmpdir) / "comment.md"
        note_file.write_text("## Analysis\n\nDetailed findings here.\n")

        result = runner.invoke(
            main,
            ["comment", task_id, f"@{note_file}"],
            env=env,
        )
        assert result.exit_code == 0, result.output

        result = runner.invoke(main, ["comment", task_id, "--list", "--json"], env=env)
        comments = json.loads(result.output)
        assert len(comments) >= 1
        assert "Detailed findings here" in comments[0]["body"]


def test_help_shows_at_path_hint():
    """Test that --help mentions @path usage."""
    runner = CliRunner()
    result = runner.invoke(main, ["add", "--help"])
    assert result.exit_code == 0
    assert "@path" in result.output

    result = runner.invoke(main, ["edit", "--help"])
    assert result.exit_code == 0
    assert "@path" in result.output
