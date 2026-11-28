"""User text in square brackets prints literally, never as Rich markup (bl-660).

Done_when bullets carry verification tags like ``[behavioral:new]``; Rich
parsed them as style tags and dropped them, and a stray ``[/]`` raised a
MarkupError. Storage was always correct, so ``--json`` is the reference.
"""

import json
import tempfile
from pathlib import Path

from click.testing import CliRunner

from bloon.cli.main import main

TITLE = "Fix [behavioral:new] and [bold]x[/bold] and [/] end"
DONE_WHEN = "- [behavioral:new] The app does X\n- [static] Lint passes\n- [manual] [/] looks right"
DESCRIPTION = "Context [bold]x[/bold] then [/] and [behavioral:new]"
COMMENT = "Checked [behavioral:new] with [bold]x[/bold] and [/]"


def _flat(output: str) -> str:
    """Collapse Rich's line wrapping so substrings survive any terminal width."""
    return " ".join(output.split())


def _extract_task_id(output: str) -> str:
    for line in output.splitlines():
        if "Created" in line:
            return line.split()[1].rstrip(":")
    return output.split()[1].rstrip(":")


def _make_task(runner: CliRunner):
    result = runner.invoke(
        main,
        [
            "add",
            TITLE,
            "-p",
            "example",
            "--prefix",
            "ex",
            "--done-when",
            DONE_WHEN,
            "--description",
            DESCRIPTION,
        ],
    )
    assert result.exit_code == 0, result.output
    task_id = _extract_task_id(result.output)
    comment = runner.invoke(main, ["comment", task_id, COMMENT])
    assert comment.exit_code == 0, comment.output
    return task_id, result


def _env(tmpdir: str) -> dict:
    return {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}


def test_add_confirmation_prints_bracketed_title_literally():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = _env(tmpdir)
        _task_id, result = _make_task(runner)
        out = _flat(result.output)
        assert TITLE in out
        # The project label is bracketed too and used to vanish.
        assert "[example]" in out


def test_show_prints_bracketed_user_text_literally():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = _env(tmpdir)
        task_id, _ = _make_task(runner)
        for args in (["show", task_id], ["show", task_id, "--full"]):
            result = runner.invoke(main, args)
            assert result.exit_code == 0, (args, result.output)
            out = _flat(result.output)
            assert TITLE in out
            assert "- [behavioral:new] The app does X" in result.output
            assert "- [static] Lint passes" in result.output
            assert "- [manual] [/] looks right" in result.output
            assert DESCRIPTION in out
            assert COMMENT in out


def test_show_json_unchanged_by_escaping():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = _env(tmpdir)
        task_id, _ = _make_task(runner)
        result = runner.invoke(main, ["show", task_id, "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["title"] == TITLE
        assert data["description"] == DESCRIPTION
        assert "\\[" not in result.output


def test_list_prints_bracketed_title_literally():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = _env(tmpdir)
        # Short enough that the table never wraps the title cell.
        short = "[tag:x] [b]y[/b] [/]"
        added = runner.invoke(main, ["add", short, "-p", "example", "--prefix", "ex"])
        assert added.exit_code == 0, added.output
        result = runner.invoke(main, ["list", "-p", "example"])
        assert result.exit_code == 0, result.output
        assert short in result.output


def test_comment_list_prints_bracketed_body_literally():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = _env(tmpdir)
        task_id, _ = _make_task(runner)
        result = runner.invoke(main, ["comment", task_id, "--list"])
        assert result.exit_code == 0, result.output
        assert COMMENT in _flat(result.output)


def test_done_confirmation_prints_bracketed_title_literally():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = _env(tmpdir)
        task_id, _ = _make_task(runner)
        result = runner.invoke(main, ["done", task_id, "--no-git", "--dry-run"])
        assert result.exit_code == 0, result.output
        assert TITLE in _flat(result.output)
