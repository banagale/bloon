"""Tests for :mod:`bloon.view.static_out` and ``bloon view``.

The static artifact is the default surface, so its two promises are tested as
promises rather than as implementation details: the file renders a task with no
server anywhere, and it is readable only by its owner.

Every test uses the mandated isolation (a temp directory plus ``BLOON_DB_PATH``)
and, because artifacts land in the user's state directory by default, an
``XDG_STATE_HOME`` pointing into the same temp tree.
"""

import base64
import os
import re
import sqlite3
import stat
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.view.static_out import (
    StaticViewError,
    artifact_path,
    cleanup_static,
    neighborhood_ids,
    state_dir,
    write_static_page,
)

PROJECT = "viewstatic"
PREFIX = "vs"

#: A real 1x1 PNG. The classifier proves images by their magic bytes, so a
#: fake payload with an image name would be refused, which is the point.
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)

_EXTERNAL_REF = re.compile(r'(?:href|src)="(?:https?:)?//')


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    """Nothing here may touch the real database or the real state directory."""
    monkeypatch.setenv("BLOON_DB_PATH", str(tmp_path / "guard.db"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


@contextmanager
def workspace():
    """The mandated isolation pattern, plus a private state directory."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        state = Path(tmpdir) / "state"
        os.environ["BLOON_DB_PATH"] = str(db_path)
        os.environ["XDG_STATE_HOME"] = str(state)
        runner.env = {"BLOON_DB_PATH": str(db_path), "XDG_STATE_HOME": str(state)}
        yield runner, db_path, Path(tmpdir)


def _extract_task_id(output: str) -> str:
    for line in output.splitlines():
        if "Created" in line:
            return line.split()[1].rstrip(":")
    return output.split()[1].rstrip(":")


def _add(runner: CliRunner, title: str, *args: str) -> str:
    result = runner.invoke(main, ["add", title, "-p", PROJECT, "--prefix", PREFIX, *args])
    assert result.exit_code == 0, result.output
    return _extract_task_id(result.output)


def _run(runner: CliRunner, *args: str) -> None:
    result = runner.invoke(main, list(args))
    assert result.exit_code == 0, result.output


def _attach(runner: CliRunner, task_id: str, path: Path, *args: str) -> None:
    _run(runner, "attachment", "add", task_id, str(path), *args)


def _hash_of(db_path: Path, task_id: str, filename: str) -> str:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT hash FROM task_attachments WHERE task_id = ? AND filename = ?",
        (task_id, filename),
    ).fetchone()
    conn.close()
    assert row is not None, f"{filename} was not attached to {task_id}"
    return row["hash"]


# ---------------------------------------------------------------------------
# The artifact itself
# ---------------------------------------------------------------------------


def test_artifact_is_created_readable_only_by_its_owner():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Private by construction")
        path = write_static_page(task_id, db_path=db_path)

        assert path.exists()
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_rewriting_an_artifact_keeps_it_private():
    """A pre-existing file must not keep a looser mode across a rewrite."""
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Rewritten")
        path = write_static_page(task_id, db_path=db_path)
        os.chmod(path, 0o644)

        again = write_static_page(task_id, db_path=db_path)

        assert again == path, "the filename must stay deterministic per task"
        assert stat.S_IMODE(again.stat().st_mode) == 0o600


def test_artifact_renders_the_task_with_no_server_anywhere():
    with workspace() as (runner, db_path, _):
        task_id = _add(
            runner,
            "Cancellation hangs the pool",
            "--priority",
            "1",
            "--done-when",
            "- The pool stays usable after a cancelled read",
            "--description",
            "The async read path hangs.",
        )
        _run(runner, "comment", task_id, "The pool holds the connection open.")

        html = write_static_page(task_id, db_path=db_path).read_text()

        assert html.startswith("<!DOCTYPE html>")
        assert task_id in html
        assert "Cancellation hangs the pool" in html
        assert PROJECT in html
        assert "The pool stays usable after a cancelled read" in html
        assert "The pool holds the connection open." in html
        # Self-contained: its own styles and script, and nothing off-machine.
        assert "<style>" in html
        assert "<link" not in html
        assert not _EXTERNAL_REF.search(html)


def test_artifact_path_is_deterministic_and_lands_in_the_state_directory():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Stable path")
        path = write_static_page(task_id, db_path=db_path)

        assert path == artifact_path(task_id)
        assert path.parent == state_dir()
        assert path.name == f"{task_id}.html"


def test_state_directory_follows_xdg_state_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    assert state_dir() == tmp_path / "xdg" / "bloon" / "view"

    monkeypatch.delenv("XDG_STATE_HOME")
    assert state_dir() == Path.home() / ".local" / "state" / "bloon" / "view"


def test_an_explicit_output_path_is_honored():
    with workspace() as (runner, db_path, tmpdir):
        task_id = _add(runner, "Written where I said")
        target = tmpdir / "out" / "brief.html"

        path = write_static_page(task_id, target, db_path=db_path)

        assert path == target
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert task_id in path.read_text()


def test_unknown_task_raises_a_readable_error():
    with workspace() as (runner, db_path, _):
        _add(runner, "Something real")
        with pytest.raises(StaticViewError) as excinfo:
            write_static_page("vs-9999", db_path=db_path)
        assert "vs-9999" in str(excinfo.value)


# ---------------------------------------------------------------------------
# Security regression: -o must not re-permission a user directory or follow a
# planted symlink
# ---------------------------------------------------------------------------


def test_output_to_a_user_directory_does_not_chmod_it():
    """``bloon view -o some/dir/`` must not turn 0755 into 0700."""
    with workspace() as (runner, db_path, tmpdir):
        task_id = _add(runner, "Elsewhere")
        out_dir = tmpdir / "shared"
        out_dir.mkdir(mode=0o755)
        os.chmod(out_dir, 0o755)
        before = stat.S_IMODE(out_dir.stat().st_mode)

        write_static_page(task_id, out_dir, db_path=db_path)

        after = stat.S_IMODE(out_dir.stat().st_mode)
        assert after == before == 0o755
        # The artifact file itself is still private.
        artifact = next(out_dir.glob("*.html"))
        assert stat.S_IMODE(artifact.stat().st_mode) == 0o600


def test_output_to_a_files_parent_directory_does_not_chmod_it():
    with workspace() as (runner, db_path, tmpdir):
        task_id = _add(runner, "Nested output")
        out_dir = tmpdir / "reports"
        out_dir.mkdir(mode=0o755)
        os.chmod(out_dir, 0o755)

        write_static_page(task_id, out_dir / "brief.html", db_path=db_path)

        assert stat.S_IMODE(out_dir.stat().st_mode) == 0o755


def test_output_does_not_follow_a_preexisting_symlink():
    """``-o`` at a planted symlink must fail rather than write through it."""
    with workspace() as (runner, db_path, tmpdir):
        task_id = _add(runner, "Do not clobber")
        secret = tmpdir / "secret"
        secret.write_text("SECRET")
        target = tmpdir / "brief.html"
        target.symlink_to(secret)

        with pytest.raises(StaticViewError):
            write_static_page(task_id, target, db_path=db_path)

        assert secret.read_text() == "SECRET"
        assert target.is_symlink()


# ---------------------------------------------------------------------------
# Neighborhood
# ---------------------------------------------------------------------------


def test_neighborhood_is_materialized_and_outsiders_render_inert():
    with workspace() as (runner, db_path, _):
        root = _add(runner, "Umbrella")
        middle = _add(runner, "The task being read", "--parent", root)
        leaf = _add(runner, "A child of the task", "--parent", middle)
        sibling = _add(runner, "A child of the umbrella", "--parent", root)

        path = write_static_page(middle, db_path=db_path)
        directory = path.parent

        # The task, its parent and its children are written; the sibling, which
        # is a neighbor's neighbor, is not.
        assert (directory / f"{middle}.html").exists()
        assert (directory / f"{root}.html").exists()
        assert (directory / f"{leaf}.html").exists()
        assert not (directory / f"{sibling}.html").exists()

        page = path.read_text()
        assert f'href="{root}.html"' in page
        assert f'href="{leaf}.html"' in page

        # On the parent's own page the un-materialized sibling is inert, not a
        # link to a file that was never written.
        parent_page = (directory / f"{root}.html").read_text()
        assert f'href="{middle}.html"' in parent_page
        assert f'href="{sibling}.html"' not in parent_page
        assert _inert_row_for(parent_page, sibling)


def _inert_row_for(html: str, task_id: str) -> bool:
    for match in re.finditer(r'<span class="[^"]*inert">(.*?)</span></li>', html, re.DOTALL):
        if task_id in match.group(1):
            return True
    return False


def test_linked_tasks_are_materialized():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Depends on something")
        blocker = _add(runner, "The blocker")
        _run(runner, "link", blocker, "blocks", task_id)

        path = write_static_page(task_id, db_path=db_path)

        assert (path.parent / f"{blocker}.html").exists()
        assert f'href="{blocker}.html"' in path.read_text()


def test_flat_mode_writes_one_file_and_leaves_navigation_inert():
    with workspace() as (runner, db_path, _):
        root = _add(runner, "Umbrella")
        child = _add(runner, "The task being read", "--parent", root)

        path = write_static_page(child, db_path=db_path, neighborhood=False)

        assert not (path.parent / f"{root}.html").exists()
        page = path.read_text()
        assert f'href="{root}.html"' not in page
        assert root in page, "the parent is still named, just not linked"


def test_neighborhood_is_capped():
    """A pathological fan-out must not turn one read into a hundred writes."""
    with workspace() as (runner, db_path, _):
        from bloon.view.payload import load_task_view

        parent = _add(runner, "Wide umbrella")
        for index in range(6):
            _add(runner, f"Child {index}", "--parent", parent)

        task = load_task_view(parent, db_path)
        assert len(neighborhood_ids(task, limit=3)) == 3
        assert neighborhood_ids(task, limit=3)[0] == parent


# ---------------------------------------------------------------------------
# Attachments
# ---------------------------------------------------------------------------


def test_primary_markdown_attachment_is_rendered_inline():
    with workspace() as (runner, db_path, tmpdir):
        task_id = _add(runner, "Task with a brief")
        brief = tmpdir / "briefing.md"
        brief.write_text("# Technical Briefing\n\nThe pool must not hang.\n")
        _attach(runner, task_id, brief, "--primary")

        html = write_static_page(task_id, db_path=db_path).read_text()

        assert "Technical Briefing" in html
        assert "The pool must not hang." in html
        assert "briefing.md" in html


def test_raster_image_is_embedded_as_a_data_uri():
    with workspace() as (runner, db_path, tmpdir):
        task_id = _add(runner, "Task with a screenshot")
        image = tmpdir / "shot.png"
        image.write_bytes(PNG_BYTES)
        _attach(runner, task_id, image, "--primary")

        html = write_static_page(task_id, db_path=db_path).read_text()

        assert 'src="data:image/png;base64,' in html
        assert not _EXTERNAL_REF.search(html)


def test_html_attachment_is_listed_but_never_embedded():
    with workspace() as (runner, db_path, tmpdir):
        task_id = _add(runner, "Task with a hostile attachment")
        brief = tmpdir / "brief.md"
        brief.write_text("# Real brief\n")
        _attach(runner, task_id, brief, "--primary")
        evil = tmpdir / "evil.html"
        evil.write_text("<script>alert('pwned')</script>")
        _attach(runner, task_id, evil)

        html = write_static_page(task_id, db_path=db_path).read_text()

        assert "evil.html" in html, "it is listed for the record"
        assert "alert('pwned')" not in html
        assert "<script>alert" not in html
        # A static artifact has no attachment route, so there is nothing to
        # click either.
        assert _hash_of(db_path, task_id, "evil.html") not in html


def test_oversized_attachment_is_not_read():
    with workspace() as (runner, db_path, tmpdir):
        from bloon.view import static_out

        task_id = _add(runner, "Task with a large brief")
        brief = tmpdir / "huge.md"
        brief.write_text("# Huge\n\n" + ("x" * 4096))
        _attach(runner, task_id, brief, "--primary")

        original = static_out.MAX_LOAD_BYTES
        static_out.MAX_LOAD_BYTES = 128
        try:
            html = write_static_page(task_id, db_path=db_path).read_text()
        finally:
            static_out.MAX_LOAD_BYTES = original

        assert "huge.md" in html
        assert "xxxxxxxx" not in html


# ---------------------------------------------------------------------------
# Retention
# ---------------------------------------------------------------------------


def test_cleanup_removes_old_artifacts_and_keeps_fresh_ones():
    with workspace() as (runner, db_path, _):
        old_task = _add(runner, "Read a month ago")
        fresh_task = _add(runner, "Read just now")
        old = write_static_page(old_task, db_path=db_path)
        fresh = write_static_page(fresh_task, db_path=db_path)
        long_ago = time.time() - 30 * 86400
        os.utime(old, (long_ago, long_ago))

        removed = cleanup_static(14)

        assert old in removed
        assert not old.exists()
        assert fresh.exists()


def test_cleanup_with_zero_days_removes_everything():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Ephemeral")
        path = write_static_page(task_id, db_path=db_path)

        removed = cleanup_static(0)

        assert removed == [path]
        assert not path.exists()


def test_cleanup_on_a_directory_that_was_never_created():
    assert cleanup_static(14) == []


# ---------------------------------------------------------------------------
# The command
# ---------------------------------------------------------------------------


def test_view_no_open_writes_the_page_and_prints_its_path():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Openable")
        result = runner.invoke(main, ["view", task_id, "--no-open"])

        assert result.exit_code == 0, result.output
        printed = result.output.strip().split()[-1]
        path = Path(printed)
        assert path.exists()
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert task_id in path.read_text()


def test_view_print_url_prints_only_the_path():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Machine readable")
        result = runner.invoke(main, ["view", task_id, "--print-url"])

        assert result.exit_code == 0, result.output
        lines = [line for line in result.output.splitlines() if line.strip()]
        assert len(lines) == 1
        assert Path(lines[0]).exists()


def test_view_link_emits_a_markdown_link_to_a_file_that_exists():
    """Terminals linkify a file: URI. They do not linkify a bare path."""
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Linkable")
        result = runner.invoke(main, ["view", task_id, "--link"])

        assert result.exit_code == 0, result.output
        line = result.output.strip()
        assert line.startswith(f"[{task_id}](file://")
        assert line.endswith(")")
        target = Path(urlparse(line[line.index("(") + 1 : -1]).path)
        assert target.exists()
        assert task_id in target.read_text()


def test_link_served_emits_the_live_url_and_writes_nothing(monkeypatch):
    """`--link --served` is the explicit opt-in to an ephemeral live URL.

    The probe asks for the task, not the index: a server answering on the port
    against a different database serves "/" perfectly well and 404s this task.
    """
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Servable")
        asked = []

        def _probe(host, port, *a, path="/", **kw):
            asked.append(path)
            return True

        monkeypatch.setattr("bloon.view.server.probe_server", _probe)
        wrote = []
        monkeypatch.setattr(
            "bloon.view.static_out.write_static_page",
            lambda *a, **k: wrote.append(a) or Path("/nope"),
        )

        result = runner.invoke(main, ["view", task_id, "--link", "--served", "--port", "8791"])

        assert result.exit_code == 0, result.output
        assert result.output.strip() == f"[{task_id}](http://127.0.0.1:8791/{task_id})"
        assert wrote == []
        assert asked == [f"/{task_id}"]


def test_link_served_fails_when_that_server_does_not_have_the_task(monkeypatch):
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Elsewhere")
        monkeypatch.setattr("bloon.view.server.probe_server", lambda *a, **k: False)

        result = runner.invoke(main, ["view", task_id, "--link", "--served"])

        assert result.exit_code != 0
        assert task_id in result.output
        assert "Traceback" not in result.output


def test_view_of_an_unknown_task_exits_non_zero_without_a_traceback():
    with workspace() as (runner, _, _dir):
        _add(runner, "Something real")
        result = runner.invoke(main, ["view", "vs-9999", "--no-open"])

        assert result.exit_code != 0
        assert "Traceback" not in result.output
        assert not isinstance(result.exception, Exception) or isinstance(
            result.exception, SystemExit
        )
        assert "vs-9999" in result.output


def test_view_of_an_unknown_target_word_explains_the_targets():
    with workspace() as (runner, _, _dir):
        _add(runner, "Something real")
        result = runner.invoke(main, ["view", "yesterday", "--no-open"])

        assert result.exit_code != 0
        assert "Traceback" not in result.output
        assert "latest" in result.output


def test_view_served_says_plainly_when_no_server_is_running():
    with workspace() as (runner, _, _dir):
        task_id = _add(runner, "No server here")
        # Port 1 is privileged and never a bloon server.
        result = runner.invoke(main, ["view", task_id, "--served", "--port", "1"])

        assert result.exit_code != 0
        assert "Traceback" not in result.output
        assert "bloon serve" in result.output


def test_view_cleanup_reports_what_it_removed():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Ephemeral")
        path = write_static_page(task_id, db_path=db_path)

        result = runner.invoke(main, ["view", "--cleanup", "--older-than", "0"])

        assert result.exit_code == 0, result.output
        assert "Removed 1 artifact" in result.output
        assert not path.exists()


def test_view_cleanup_refuses_a_target():
    with workspace() as (runner, _, _dir):
        task_id = _add(runner, "Ephemeral")
        result = runner.invoke(main, ["view", task_id, "--cleanup"])

        assert result.exit_code != 0
        assert "Traceback" not in result.output


def test_the_view_stack_is_not_imported_at_cli_startup():
    """A viewer dependency must never break an unrelated command."""
    import subprocess
    import sys

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import bloon.cli, sys; "
            "print([m for m in sys.modules if m.startswith('bloon.view')])",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "[]"


def test_link_writes_a_durable_artifact_even_while_a_server_is_running(monkeypatch):
    """`bloon serve` is foreground, so it stops when its terminal does.

    A --link URL is written into a reply for someone to click later, and a
    served link outlives nothing. The file is a snapshot that still opens
    tomorrow, and the page says how old it is.
    """
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Durable")
        monkeypatch.setattr("bloon.view.server.probe_server", lambda *a, **k: True)

        result = runner.invoke(main, ["view", task_id, "--link"])

        assert result.exit_code == 0, result.output
        assert result.output.strip().startswith(f"[{task_id}](file://")
        assert artifact_path(task_id).exists()


def test_contradictory_output_flags_are_refused_rather_than_ranked():
    with workspace() as (runner, _db, tmpdir):
        task_id = _add(runner, "Contradictions")
        for args, expected in (
            (["--link", "--print-url"], "--link and --print-url"),
            (["--served", "-o", str(tmpdir / "x.html")], "--output"),
            (["--served", "--flat"], "--flat"),
        ):
            result = runner.invoke(main, ["view", task_id, *args])
            assert result.exit_code != 0, args
            assert expected in result.output, (args, result.output)
            assert "Traceback" not in result.output
