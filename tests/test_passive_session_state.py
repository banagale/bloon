"""Focus stays per worktree, and status rendering and summaries are passive.

Covers the removal of pulse, drift, focus inference and the global
session-state file: focus, clearing and completion advancement work per root
with no shared state file, summaries carry no tangent lines, and the status
line renders the cached focus without running Bloon.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli.common import focus_cache_path, focus_root
from bloon.cli.hooks import get_hooks_source_dir
from bloon.cli.main import main
from bloon.db import create_project, create_task, get_connection, get_focus, init_db


@pytest.fixture
def two_roots(tmp_path, monkeypatch):
    """Two worktree roots for one project, with an isolated home and state."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    db_path = tmp_path / "bloon.db"
    monkeypatch.setenv("BLOON_DB_PATH", str(db_path))
    conn = get_connection(db_path)
    init_db(conn)
    create_project(conn, "sample", "sa")
    create_task(conn, "sa-1", "Root", "sample")
    create_task(conn, "sa-2", "Child", "sample", parent_id="sa-1")
    create_task(conn, "sa-3", "Grandchild one", "sample", parent_id="sa-2")
    create_task(conn, "sa-4", "Grandchild two", "sample", parent_id="sa-2")
    create_task(conn, "sa-5", "Other child", "sample", parent_id="sa-1")
    create_task(conn, "sa-6", "Other root", "sample")
    conn.commit()
    roots = []
    for name in ("first", "second"):
        root = tmp_path / name
        root.mkdir()
        (root / "project-config.yaml").write_text("project: sample\n")
        roots.append(root.resolve())
    yield conn, roots, home, tmp_path / "xdg-state"
    conn.close()


def _run(monkeypatch, root, *args):
    monkeypatch.chdir(root)
    result = CliRunner().invoke(main, [*args, "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def _focused(conn, root):
    row = get_focus(conn, root)
    return row["task_id"] if row else None


def _cached(root):
    path = focus_cache_path(root)
    return path.read_text().splitlines()[0] if path.exists() else None


def _assert_no_session_state_file(home, state):
    assert not (home / ".bloon").exists()
    assert not list(state.rglob("session-state*"))


def test_focus_clear_and_advancement_stay_per_root(two_roots, monkeypatch):
    conn, (first, second), home, state = two_roots

    _run(monkeypatch, first, "focus", "sa-3")
    _run(monkeypatch, second, "focus", "sa-5")
    assert (_focused(conn, first), _focused(conn, second)) == ("sa-3", "sa-5")
    assert (_cached(first), _cached(second)) == ("sa-3", "sa-5")

    # A task two levels below the root advances focus automatically.
    done = _run(monkeypatch, first, "done", "sa-3")
    assert done["focus_advanced_to"] == "sa-4"
    assert (_focused(conn, first), _cached(first)) == ("sa-4", "sa-4")
    assert (_focused(conn, second), _cached(second)) == ("sa-5", "sa-5")

    # A direct child of the root clears focus. Its sibling sa-2 still has an
    # open child, so the shared selection rule offers no candidate.
    done = _run(monkeypatch, second, "done", "sa-5")
    assert done["focus_cleared"] is True
    assert "candidate" not in done
    assert (_focused(conn, second), _cached(second)) == (None, None)
    assert _focused(conn, first) == "sa-4"

    # A root task clears focus with no candidate.
    _run(monkeypatch, second, "focus", "sa-6")
    done = _run(monkeypatch, second, "done", "sa-6")
    assert done["focus_cleared"] is True
    assert (_focused(conn, second), _cached(second)) == (None, None)

    # Manual clearing touches only the current root.
    _run(monkeypatch, second, "focus", "sa-2")
    assert _run(monkeypatch, first, "unfocus") == {"cleared": "sa-4"}
    assert (_focused(conn, first), _cached(first)) == (None, None)
    assert (_focused(conn, second), _cached(second)) == ("sa-2", "sa-2")

    _assert_no_session_state_file(home, state)


def test_summary_has_no_tangent_lines_and_leaves_old_state_alone(two_roots, monkeypatch):
    conn, (first, _second), home, _state = two_roots
    old_state = home / ".bloon" / "session-state.json"
    old_state.parent.mkdir()
    content = json.dumps({"transitions": [{"from": "sa-3", "to": "sa-6", "duration_seconds": 600}]})
    old_state.write_text(content)

    _run(monkeypatch, first, "focus", "sa-3")
    _run(monkeypatch, first, "focus", "sa-6")
    _run(monkeypatch, first, "focus", "sa-3")
    output = first / "summary.md"
    monkeypatch.chdir(first)
    result = CliRunner().invoke(main, ["summary", "sa-3", "--output", str(output)])
    assert result.exit_code == 0, result.output
    text = output.read_text()
    assert "- Primary: sa-3 - Grandchild one" in text
    assert "Tangent" not in text
    assert old_state.read_text() == content
    assert sorted(p.name for p in old_state.parent.iterdir()) == ["session-state.json"]


@pytest.mark.parametrize(
    "args",
    [
        ["pulse"],
        ["drift"],
        ["focus-history"],
        ["hook", "alignment-update"],
        ["hook", "checkpoint-log"],
    ],
)
def test_removed_commands_are_not_registered(args):
    result = CliRunner().invoke(main, [*args, "--help"])
    assert result.exit_code == 2
    assert "No such command" in result.output


@pytest.mark.parametrize("module", ["bloon.drift", "bloon.focus_inference"])
def test_removed_modules_are_absent(module):
    assert importlib.util.find_spec(module) is None


STATUSLINE_TOOLS = (
    "basename",
    "cat",
    "dirname",
    "git",
    "hostname",
    "jq",
    "mkdir",
    "python3",
    "rm",
    "sha256sum",
    "shasum",
    "tr",
    "uname",
)


@pytest.fixture
def statusline(tmp_path, monkeypatch):
    """Run the packaged status line with recording ``bloon`` and ``mv`` stubs."""
    if shutil.which("jq") is None:
        pytest.skip("jq is required by the status line")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in STATUSLINE_TOOLS:
        found = shutil.which(tool)
        if found:
            (bin_dir / tool).symlink_to(found)
    calls = tmp_path / "calls.log"
    (bin_dir / "bloon").write_text(f'#!/bin/bash\nprintf "bloon %s\\n" "$*" >> "{calls}"\n')
    real_mv = shutil.which("mv")
    (bin_dir / "mv").write_text(
        f'#!/bin/bash\nprintf "mv %s\\n" "$*" >> "{calls}"\nexec "{real_mv}" "$@"\n'
    )
    for stub in ("bloon", "mv"):
        (bin_dir / stub).chmod(0o755)
    state = tmp_path / "xdg-state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    env = {
        "PATH": str(bin_dir),
        "HOME": str(tmp_path / "home"),
        "XDG_STATE_HOME": str(state),
        "MACHINE_NAME": os.environ.get("MACHINE_NAME", "example-machine"),
    }
    monkeypatch.setenv("MACHINE_NAME", env["MACHINE_NAME"])
    sessions = []

    def run(cwd, pct):
        session_id = f"example-{uuid.uuid4()}"
        sessions.append(session_id)
        payload = {
            "session_id": session_id,
            "cwd": str(cwd),
            "model": {"display_name": "Model"},
            "context_window": {"used_percentage": pct},
        }
        result = subprocess.run(
            ["/bin/bash", str(get_hooks_source_dir() / "bloon-statusline.sh")],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            env=env,
            cwd=cwd,
            check=True,
            timeout=10,
        )
        return session_id, result.stdout

    yield run, calls
    for session_id in sessions:
        Path(f"/tmp/claude-context/{session_id}.pct").unlink(missing_ok=True)


def test_statusline_renders_cached_focus_and_writes_sidecar_once(
    two_roots, statusline, monkeypatch
):
    _conn, (first, second), _home, _state = two_roots
    run, calls = statusline
    _run(monkeypatch, first, "focus", "sa-3")
    _run(monkeypatch, second, "focus", "sa-5")
    assert focus_root(first) == first

    for root, task, title in ((first, "sa-3", "Grandchild one"), (second, "sa-5", "Other child")):
        calls.unlink(missing_ok=True)
        session_id, output = run(root, 42.5)
        assert f"[{task}]" in output
        assert title in output
        assert "42%" in output
        sidecar = Path(f"/tmp/claude-context/{session_id}.pct")
        assert sidecar.read_text() == "42.5"
        assert not list(sidecar.parent.glob(f"{session_id}.pct.*"))
        recorded = calls.read_text().splitlines()
        assert not [line for line in recorded if line.startswith("bloon")]
        writes = [line for line in recorded if line.startswith("mv ")]
        assert len(writes) == 1
        assert writes[0].endswith(f"/tmp/claude-context/{session_id}.pct")
