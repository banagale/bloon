"""Tests for ``bloon read``.

Every database-touching test uses the mandated isolation: a temp directory plus
``BLOON_DB_PATH`` in the runner env. The autouse fixture is a second guard, so
even a test that forgets the pattern cannot reach the real database.
"""

import sqlite3
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import main

PROJECT = "readproj"
PREFIX = "rd"


@pytest.fixture(autouse=True)
def _never_touch_the_real_database(tmp_path, monkeypatch):
    """Belt and braces: nothing in this module can reach the user's DB."""
    monkeypatch.setenv("BLOON_DB_PATH", str(tmp_path / "guard.db"))


@contextmanager
def workspace():
    """The mandated isolation pattern: a temp dir plus BLOON_DB_PATH."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}
        yield runner, db_path


def _extract_task_id(output: str) -> str:
    for line in output.splitlines():
        if "Created" in line:
            return line.split()[1].rstrip(":")
    return output.split()[1].rstrip(":")


def _add(
    runner: CliRunner, title: str, *args: str, project: str = PROJECT, prefix: str = PREFIX
) -> str:
    result = runner.invoke(main, ["add", title, "-p", project, "--prefix", prefix, *args])
    assert result.exit_code == 0, result.output
    return _extract_task_id(result.output)


def _run(runner: CliRunner, *args: str) -> None:
    result = runner.invoke(main, list(args))
    assert result.exit_code == 0, result.output


def _read(runner: CliRunner, *args: str):
    return runner.invoke(main, ["read", *args])


def _set_focus(directory: Path, db_path: Path, task_id: str) -> None:
    from bloon.cli.common import focus_root
    from bloon.db import get_connection, set_focus

    conn = get_connection(db_path)
    try:
        set_focus(conn, focus_root(directory), task_id)
        conn.commit()
    finally:
        conn.close()


def _write_project_config(directory: Path, project: str = PROJECT) -> None:
    (directory / "project-config.yaml").write_text(f"repo: {project}\n")


# ---------------------------------------------------------------------------
# Reading by ID
# ---------------------------------------------------------------------------


def test_read_renders_identity_state_and_criteria():
    with workspace() as (runner, _):
        task_id = _add(
            runner,
            "Cancellation hangs the pool",
            "--priority",
            "1",
            "--done-when",
            "- The pool stays usable",
        )
        result = _read(runner, task_id, "--no-pager")

        assert result.exit_code == 0, result.output
        assert task_id in result.output
        assert "Cancellation hangs the pool" in result.output
        assert "open" in result.output
        assert "P1" in result.output
        assert PROJECT in result.output
        assert "The pool stays usable" in result.output


def test_read_renders_comments_without_a_browser():
    with workspace() as (runner, _):
        task_id = _add(runner, "A task with history")
        _run(runner, "comment", task_id, "The pool holds the connection open.")
        _run(runner, "comment", task_id, "[Checkpoint] Git commit: abc123")

        result = _read(runner, task_id, "--no-pager")

        assert result.exit_code == 0, result.output
        assert "The pool holds the connection open." in result.output
        assert "Git commit: abc123" in result.output
        assert "checkpoint" in result.output


def test_read_of_a_bare_task_is_coherent():
    with workspace() as (runner, _):
        task_id = _add(runner, "Nothing but a title")
        result = _read(runner, task_id, "--no-pager")

        assert result.exit_code == 0, result.output
        assert "Nothing but a title" in result.output
        assert "No acceptance criteria" in result.output
        assert "No activity recorded" in result.output


def test_read_inlines_the_primary_attachment(tmp_path):
    with workspace() as (runner, _):
        task_id = _add(runner, "Task with a brief")
        brief = tmp_path / "brief.md"
        brief.write_text("# Technical Briefing\n\nThe load-bearing paragraph.\n")
        _run(runner, "attachment", "add", task_id, str(brief), "--primary")

        result = _read(runner, task_id, "--markdown")

        assert result.exit_code == 0, result.output
        assert "## Primary attachment: brief.md" in result.output
        assert "The load-bearing paragraph." in result.output


# ---------------------------------------------------------------------------
# --markdown
# ---------------------------------------------------------------------------


def test_markdown_output_carries_the_whole_task_in_one_document():
    with workspace() as (runner, _):
        task_id = _add(
            runner,
            "Everything at once",
            "--done-when",
            "- One criterion",
            "--description",
            "The description prose.",
        )
        _run(runner, "comment", task_id, "An authored comment.")

        result = _read(runner, task_id, "--markdown")

        assert result.exit_code == 0, result.output
        assert result.output.startswith(f"# {task_id}: Everything at once")
        assert "## Done when" in result.output
        assert "- One criterion" in result.output
        assert "## Description" in result.output
        assert "The description prose." in result.output
        assert "## Activity (1 comment)" in result.output
        assert "An authored comment." in result.output


def test_markdown_output_contains_no_ansi_escape_bytes():
    with workspace() as (runner, _):
        task_id = _add(runner, "Piped and pasted", "--done-when", "- One")
        _run(runner, "comment", task_id, "A comment with **bold** text.")

        result = _read(runner, task_id, "--markdown")

        assert result.exit_code == 0, result.output
        assert "\x1b" not in result.output
        assert "\x1b[" not in result.output
        assert "**bold**" in result.output


# ---------------------------------------------------------------------------
# Targets
# ---------------------------------------------------------------------------


def test_bare_read_defaults_to_the_focus_task(tmp_path, monkeypatch):
    with workspace() as (runner, db_path):
        task_id = _add(runner, "The focused task")
        _set_focus(tmp_path, db_path, task_id)
        monkeypatch.chdir(tmp_path)

        result = _read(runner, "--no-pager")

        assert result.exit_code == 0, result.output
        assert "The focused task" in result.output


def test_focus_target_resolves_the_focused_task(tmp_path, monkeypatch):
    with workspace() as (runner, db_path):
        task_id = _add(runner, "The focused task")
        _set_focus(tmp_path, db_path, task_id)
        monkeypatch.chdir(tmp_path)

        result = _read(runner, "focus", "--markdown")

        assert result.exit_code == 0, result.output
        assert result.output.startswith(f"# {task_id}:")


def test_latest_uses_the_cwd_detected_project(tmp_path, monkeypatch):
    with workspace() as (runner, _):
        _add(runner, "Older task")
        newest = _add(runner, "Newest task")
        _add(runner, "Elsewhere", project="other", prefix="ot")
        _write_project_config(tmp_path)
        monkeypatch.chdir(tmp_path)

        result = _read(runner, "latest", "--markdown")

        assert result.exit_code == 0, result.output
        assert result.output.startswith(f"# {newest}: Newest task")


def test_latest_widens_to_every_project_with_global(tmp_path, monkeypatch):
    with workspace() as (runner, _):
        _add(runner, "In the detected project")
        elsewhere = _add(runner, "In another project", project="other", prefix="ot")
        _write_project_config(tmp_path)
        monkeypatch.chdir(tmp_path)

        result = _read(runner, "latest", "--global", "--markdown")

        assert result.exit_code == 0, result.output
        assert result.output.startswith(f"# {elsewhere}:")


def test_latest_accepts_an_explicit_project(tmp_path, monkeypatch):
    with workspace() as (runner, _):
        _add(runner, "In the detected project")
        elsewhere = _add(runner, "In another project", project="other", prefix="ot")
        monkeypatch.chdir(tmp_path)

        result = _read(runner, "latest", "-p", "other", "--markdown")

        assert result.exit_code == 0, result.output
        assert result.output.startswith(f"# {elsewhere}:")


def test_parent_and_umbrella_resolve_the_immediate_parent(tmp_path, monkeypatch):
    with workspace() as (runner, db_path):
        root = _add(runner, "Root task")
        middle = _add(runner, "Middle task", "--parent", root)
        leaf = _add(runner, "Leaf task", "--parent", middle)
        _set_focus(tmp_path, db_path, leaf)
        monkeypatch.chdir(tmp_path)

        for target in ("parent", "umbrella"):
            result = _read(runner, target, "--markdown")
            assert result.exit_code == 0, result.output
            assert result.output.startswith(f"# {middle}: Middle task")


def test_root_resolves_the_topmost_ancestor(tmp_path, monkeypatch):
    with workspace() as (runner, db_path):
        root = _add(runner, "Root task")
        middle = _add(runner, "Middle task", "--parent", root)
        leaf = _add(runner, "Leaf task", "--parent", middle)
        _set_focus(tmp_path, db_path, leaf)
        monkeypatch.chdir(tmp_path)

        result = _read(runner, "root", "--markdown")

        assert result.exit_code == 0, result.output
        assert result.output.startswith(f"# {root}: Root task")


def test_ancestor_path_and_parent_appear_in_the_document(tmp_path, monkeypatch):
    with workspace() as (runner, _):
        root = _add(runner, "Root task")
        middle = _add(runner, "Middle task", "--parent", root)
        leaf = _add(runner, "Leaf task", "--parent", middle)
        monkeypatch.chdir(tmp_path)

        result = _read(runner, leaf, "--markdown")

        assert result.exit_code == 0, result.output
        assert f"- **Parent:** {middle} (Middle task)" in result.output
        assert f"- **Path:** {root} > {middle}" in result.output


# ---------------------------------------------------------------------------
# Failure modes: readable message, non-zero exit, never a traceback
# ---------------------------------------------------------------------------


def test_unknown_task_exits_non_zero_with_a_readable_message():
    with workspace() as (runner, _):
        _add(runner, "A task that does exist")

        result = _read(runner, "rd-4242", "--markdown")

        assert result.exit_code == 1
        assert result.exception is None or isinstance(result.exception, SystemExit)
        assert "not found" in result.output
        assert "Traceback" not in result.output


def test_unresolvable_target_exits_non_zero_and_names_the_valid_targets():
    with workspace() as (runner, _):
        _add(runner, "A task")

        result = _read(runner, "yesterday", "--markdown")

        assert result.exit_code == 1
        assert "Unknown target" in result.output
        assert "latest" in result.output
        assert "Traceback" not in result.output


def test_read_without_a_focus_task_says_how_to_set_one(tmp_path, monkeypatch):
    with workspace() as (runner, _):
        _add(runner, "A task nobody focused")
        monkeypatch.chdir(tmp_path)

        result = _read(runner, "--markdown")

        assert result.exit_code == 1
        assert "bloon focus" in result.output
        assert "Traceback" not in result.output


def test_latest_without_a_detected_project_says_how_to_widen(tmp_path, monkeypatch):
    with workspace() as (runner, _):
        _add(runner, "A task")
        monkeypatch.chdir(tmp_path)

        result = _read(runner, "latest", "--markdown")

        assert result.exit_code == 1
        assert "--global" in result.output


def test_parent_of_a_top_level_task_is_reported_not_crashed(tmp_path, monkeypatch):
    with workspace() as (runner, db_path):
        task_id = _add(runner, "A top-level task")
        _set_focus(tmp_path, db_path, task_id)
        monkeypatch.chdir(tmp_path)

        result = _read(runner, "parent", "--markdown")

        assert result.exit_code == 1
        assert "no parent" in result.output
        assert "Traceback" not in result.output


def test_missing_database_is_reported_not_crashed(tmp_path):
    runner = CliRunner()
    runner.env = {"BLOON_DB_PATH": str(tmp_path / "nonexistent" / "bloon.db")}

    result = runner.invoke(main, ["read", "rd-1", "--markdown"])

    assert result.exit_code == 1
    assert "Database not found" in result.output
    assert "Traceback" not in result.output


# ---------------------------------------------------------------------------
# Startup cost
# ---------------------------------------------------------------------------


def test_view_stack_is_not_imported_during_cli_startup():
    """The reading stack must never be a tax on unrelated commands."""
    probe = (
        "import bloon.cli, sys; "
        "leaked = [m for m in sys.modules if m.startswith('bloon.view')]; "
        "assert not leaked, leaked; "
        "print('clean')"
    )
    completed = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=False
    )

    assert completed.returncode == 0, completed.stderr
    assert "clean" in completed.stdout


def test_writers_are_not_blocked_while_the_document_is_displayed(monkeypatch):
    """The read transaction must close before output starts.

    A pager sits open for as long as someone is reading. SQLite's rollback
    journal holds a SHARED lock for the life of a read transaction, so
    rendering inside the snapshot would stall every writer for that whole time.
    """
    from bloon.cli import read as read_module

    with workspace() as (runner, db_path):
        task_id = _add(runner, "A task being read")
        wrote = []
        render = read_module._render_rich

        def render_after_probing_for_a_write_lock(console, tv, sections):
            conn = sqlite3.connect(db_path, timeout=0.25)
            try:
                conn.execute("UPDATE tasks SET owner = 'writer' WHERE id = ?", (tv.id,))
                conn.commit()
                wrote.append(True)
            finally:
                conn.close()
            render(console, tv, sections)

        monkeypatch.setattr(read_module, "_render_rich", render_after_probing_for_a_write_lock)
        result = _read(runner, task_id, "--no-pager")

        assert result.exit_code == 0, result.output
        assert wrote == [True]


def test_read_is_registered_on_the_main_group():
    result = CliRunner().invoke(main, ["read", "--help"])

    assert result.exit_code == 0
    assert "--markdown" in result.output
    assert "--no-pager" in result.output


# ---------------------------------------------------------------------------
# Security regression: terminal control sequences and read-only side effects
# ---------------------------------------------------------------------------

# An OSC 52 clipboard-write escape embedded in a comment body, plus a bare ESC.
_OSC52 = "\x1b]52;c;ZXZpbA==\x07"


def test_read_markdown_strips_terminal_escapes_from_comments():
    with workspace() as (runner, _):
        task_id = _add(runner, "A task")
        _run(runner, "comment", task_id, f"harmless{_OSC52}tail")

        result = _read(runner, task_id, "--markdown")
        assert result.exit_code == 0, result.output
        # The ESC that arms the sequence is gone; leftover literal text is inert.
        assert "\x1b" not in result.output
        assert "\x1b]52" not in result.output


def test_read_rich_strips_terminal_escapes_from_comments():
    with workspace() as (runner, _):
        task_id = _add(runner, f"title{_OSC52}here")
        _run(runner, "comment", task_id, f"body{_OSC52}text")

        result = _read(runner, task_id, "--no-pager")
        assert result.exit_code == 0, result.output
        assert "\x1b]52" not in result.output


def test_comment_list_strips_terminal_escapes():
    with workspace() as (runner, _):
        task_id = _add(runner, "A task")
        _run(runner, "comment", task_id, f"visible{_OSC52}rest")

        result = runner.invoke(main, ["comment", task_id, "--list"])
        assert result.exit_code == 0, result.output
        assert "\x1b]52" not in result.output


def test_read_does_not_create_the_files_dir_beside_the_db():
    """A read-only surface must not mkdir ``files/`` next to the database."""
    with workspace() as (runner, db_path):
        task_id = _add(runner, "A task")
        result = _read(runner, task_id, "--markdown")
        assert result.exit_code == 0, result.output
        assert not (db_path.parent / "files").exists()


def test_markdown_omits_claim_unless_asked_and_attachment_lists_match():
    with workspace() as (runner, _db):
        task = _add(runner, "Focused task")
        with tempfile.TemporaryDirectory() as files:
            brief = Path(files) / "brief.md"
            brief.write_text("# Brief\n")
            page = Path(files) / "page.html"
            page.write_text("<p>x</p>")
            _run(runner, "attachment", "add", task, str(brief), "--primary")
            _run(runner, "attachment", "add", task, str(page))
        _run(runner, "focus", task)

        plain = runner.invoke(main, ["read", task, "--markdown"])
        assert plain.exit_code == 0, plain.output
        assert "Claimed" not in plain.output

        opted = runner.invoke(main, ["read", task, "--markdown", "--include-claim"])
        assert opted.exit_code == 0, opted.output
        assert "Claimed machine" in opted.output

        terminal = runner.invoke(main, ["read", task, "--no-pager"])
        assert terminal.exit_code == 0, terminal.output
        assert "page.html" in terminal.output
        assert "page.html" in plain.output


def test_attachment_remove_unlinked_exits_nonzero():
    with workspace() as (runner, _db):
        task = _add(runner, "One")
        other = _add(runner, "Two")
        with tempfile.TemporaryDirectory() as files:
            note = Path(files) / "note.md"
            note.write_text("hello")
            _run(runner, "attachment", "add", task, str(note))
        listing = runner.invoke(main, ["attachment", "list", task, "--json"])
        prefix = __import__("re").search(r"[0-9a-f]{8}", listing.output).group(0)
        result = runner.invoke(main, ["attachment", "remove", other, prefix])
        assert result.exit_code == 1
        assert "not linked" in result.output
