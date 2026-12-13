"""Regression tests for database focus and the derived hook cache."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import cloud, main
from bloon.cli.common import (
    focus_cache_path,
    focus_root,
    refresh_focus_cache,
    write_focus_cache,
)
from bloon.cli.hooks import get_hooks_source_dir, install_git_hook
from bloon.cli.status import get_tasks_focused_elsewhere, get_worktree_focus_info
from bloon.db import (
    SCHEMA_VERSION,
    clear_focus,
    create_project,
    create_session,
    create_task,
    delete_task,
    get_connection,
    get_focus,
    get_interrupted_sessions,
    init_db,
    list_focus,
    move_task,
    queue_add,
    rename_project,
    renumber_task_atomic,
    set_focus,
    update_task,
    update_task_id,
)
from bloon.view.payload import open_readonly
from bloon.view.resolve import TargetResolutionError, resolve_target


def _db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> sqlite3.Connection:
    monkeypatch.setenv("BLOON_DB_PATH", str(tmp_path / "focus.db"))
    conn = get_connection(tmp_path / "focus.db")
    init_db(conn)
    create_project(conn, "sample", "sa")
    create_task(conn, "sa-1", "First", "sample")
    create_task(conn, "sa-2", "Second", "sample")
    return conn


def _shell_value(lib: Path, function: str, directory: Path, env: dict[str, str]) -> str:
    result = subprocess.run(
        ["bash", "-c", 'source "$1"; "$2" "$3"', "bash", str(lib), function, str(directory)],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return result.stdout.strip()


def test_focus_is_scoped_to_config_root_and_never_writes_repository_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = _db(tmp_path, monkeypatch)
    first = tmp_path / "first"
    second = tmp_path / "second"
    for root in (first, second):
        root.mkdir()
        (root / "project-config.yaml").write_text("project: sample\n")
    nested = first / "product" / "child"
    nested.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(nested.parent)], check=True)

    set_focus(conn, focus_root(nested), "sa-1")
    set_focus(conn, focus_root(second), "sa-2")
    conn.commit()
    assert get_focus(conn, focus_root(first))["task_id"] == "sa-1"
    assert get_focus(conn, focus_root(second))["task_id"] == "sa-2"
    assert focus_root(nested) == first.resolve()
    assert not (first / ".claude" / "current-task").exists()

    monkeypatch.chdir(nested)
    result = CliRunner().invoke(main, ["unfocus", "--json"])
    assert result.exit_code == 0, result.output
    assert get_focus(conn, first.resolve()) is None
    assert get_focus(conn, second.resolve())["task_id"] == "sa-2"
    write_focus_cache(first.resolve(), "sa-1", "Stale cache")
    result = CliRunner().invoke(main, ["unfocus", "--json"])
    assert result.exit_code == 0, result.output
    assert not focus_cache_path(first.resolve()).exists()
    conn.close()


def test_shell_and_python_root_and_cache_path_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib = get_hooks_source_dir() / "bloon-focus-lib.sh"
    root = tmp_path / "worktree"
    child = root / "nested" / "child"
    child.mkdir(parents=True)
    (root / "project-config.yaml").write_text("project: sample\n")
    subprocess.run(["git", "init", "-q", str(root / "nested")], check=True)
    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)
    env = os.environ.copy()

    for directory in (root, child, alias / "nested" / "child", Path(str(child) + "/")):
        expected_root = str(focus_root(directory))
        assert _shell_value(lib, "bloon_focus_root", directory, env) == expected_root
        assert _shell_value(lib, "bloon_focus_cache_path", Path(expected_root), env) == str(
            focus_cache_path(expected_root)
        )

    git_only = tmp_path / "git-only"
    (git_only / "child").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(git_only)], check=True)
    loose = tmp_path / "loose"
    loose.mkdir()
    for directory, expected in ((git_only / "child", git_only), (loose, loose)):
        assert focus_root(directory) == expected.resolve()
        assert _shell_value(lib, "bloon_focus_root", directory, env) == str(expected.resolve())

    if Path("/tmp").resolve() == Path("/private/tmp").resolve():
        with tempfile.TemporaryDirectory(dir="/tmp") as alias_dir:
            physical = Path(alias_dir).resolve()
            (physical / "project-config.yaml").write_text("project: sample\n")
            alias_path = Path("/tmp") / physical.name
            assert focus_root(alias_path) == focus_root(physical)
            assert _shell_value(lib, "bloon_focus_root", alias_path, env) == str(
                focus_root(physical)
            )


def test_cache_permissions_title_and_malformed_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    lib = get_hooks_source_dir() / "bloon-focus-lib.sh"
    write_focus_cache(root, "sa-1", "One\n\x00 Two\t" + "x" * 100)
    path = focus_cache_path(root)
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert len(path.read_text().splitlines()) == 2
    assert len(path.read_text().splitlines()[1]) <= 80
    assert _shell_value(lib, "bloon_focus_read", root, os.environ.copy()) == "sa-1"
    assert (
        _shell_value(lib, "bloon_focus_title", root, os.environ.copy())
        == path.read_text().splitlines()[1]
    )
    path.write_text("sa-1; touch /tmp/invalid\nInjected\n")
    assert _shell_value(lib, "bloon_focus_read", root, os.environ.copy()) == ""


def test_shell_title_strips_control_characters_from_a_hand_edited_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The Python writer sanitizes, but the shell reader must not trust the file:
    # the statusline prints the title with escape interpretation.
    root = tmp_path / "root"
    root.mkdir()
    lib = get_hooks_source_dir() / "bloon-focus-lib.sh"
    write_focus_cache(root, "sa-1", "placeholder")
    focus_cache_path(root).write_text("sa-1\nA\tB\x1b[31mC\x7fD\n")
    assert _shell_value(lib, "bloon_focus_title", root, os.environ.copy()) == "AB[31mCD"


def test_shell_and_python_roots_terminate_at_filesystem_root() -> None:
    lib = get_hooks_source_dir() / "bloon-focus-lib.sh"
    expected = str(focus_root(Path("/")))
    assert _shell_value(lib, "bloon_focus_root", Path("/"), os.environ.copy()) == expected


def test_task_identity_paths_keep_focus_and_foreign_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = _db(tmp_path, monkeypatch)
    root = tmp_path / "worktree"
    root.mkdir()
    set_focus(conn, root, "sa-1")
    conn.commit()
    refresh_focus_cache(conn, root)

    update_task_id(conn, "sa-1", "sa-3")
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert get_focus(conn, root)["task_id"] == "sa-3"
    assert focus_cache_path(root).read_text().startswith("sa-3\n")
    renumber_task_atomic(conn, "sa-3", "sa-4")
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert get_focus(conn, root)["task_id"] == "sa-4"
    assert focus_cache_path(root).read_text().startswith("sa-4\n")
    rename_project(conn, "sample", "renamed", "re")
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    row = get_focus(conn, root)
    assert row["task_id"].startswith("re-")
    assert row["project"] == "renamed"
    assert focus_cache_path(root).read_text().startswith(row["task_id"] + "\n")
    create_project(conn, "destination", "de")
    moved = move_task(conn, row["task_id"], "destination", "de")
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert get_focus(conn, root)["task_id"] == moved[0][1]
    assert get_focus(conn, root)["project"] == "destination"
    assert focus_cache_path(root).read_text().startswith(moved[0][1] + "\n")
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

    assert delete_task(conn, moved[0][1])
    assert get_focus(conn, root) is None
    assert not focus_cache_path(root).exists()
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.close()


def test_done_rolls_back_status_queue_and_focus_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = _db(tmp_path, monkeypatch)
    root = tmp_path / "worktree"
    root.mkdir()
    (root / "project-config.yaml").write_text("project: sample\n")
    monkeypatch.chdir(root)
    set_focus(conn, root, "sa-1")
    conn.commit()
    queue_add(conn, "sa-1")
    conn.close()

    def fail_after_status(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("injected focus failure")

    monkeypatch.setattr("bloon.cli.tasks.clear_focus_for_cwd", fail_after_status)
    result = CliRunner().invoke(
        main, ["done", "sa-1", "--note", "Completion note", "--duplicate-of", "sa-2"]
    )
    assert result.exit_code != 0

    conn = get_connection(tmp_path / "focus.db")
    assert conn.execute("SELECT status FROM tasks WHERE id = 'sa-1'").fetchone()[0] == "open"
    assert conn.execute("SELECT 1 FROM work_queue WHERE task_id = 'sa-1'").fetchone()
    assert get_focus(conn, root)["task_id"] == "sa-1"
    assert conn.execute("SELECT COUNT(*) FROM task_comments").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM task_links").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM task_activity").fetchone()[0] == 0
    conn.close()


def test_read_only_pre_v21_database_has_no_focus(tmp_path: Path) -> None:
    db_path = tmp_path / "old.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY)")
    conn.commit()
    conn.close()

    with open_readonly(db_path) as readonly:
        assert get_focus(readonly, tmp_path) is None
        assert list_focus(readonly) == []
        with pytest.raises(TargetResolutionError, match="No focus task"):
            resolve_target(readonly, "focus")
    with sqlite3.connect(db_path) as check:
        assert check.execute("SELECT name FROM sqlite_master WHERE name='focus'").fetchone() is None


def test_v21_migration_adds_focus_without_importing_repository_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = _db(tmp_path, monkeypatch)
    conn.execute("DROP TABLE focus")
    conn.execute("UPDATE schema_version SET version = 20")
    conn.commit()
    repo = tmp_path / "repo"
    (repo / ".claude").mkdir(parents=True)
    old_file = repo / ".claude" / "current-task"
    old_file.write_text("sa-1")

    init_db(conn)
    assert conn.execute("SELECT version FROM schema_version").fetchone()[0] == SCHEMA_VERSION
    assert list_focus(conn) == []
    assert old_file.read_text() == "sa-1"
    conn.close()


def test_focus_is_absent_from_cloud_entry_and_pending_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = _db(tmp_path, monkeypatch)
    task = dict(conn.execute("SELECT * FROM tasks WHERE id = 'sa-1'").fetchone())
    cloud._set_cloud_state(conn, "push_watermark", "9999-01-01T00:00:00")
    assert not cloud._has_pending_auto_push(conn)
    set_focus(conn, tmp_path, "sa-1")
    conn.commit()
    assert not cloud._has_pending_auto_push(conn)
    entry = cloud._task_to_entry(task, conn)
    assert "focus" not in json.loads(entry["content"])
    assert "focus" not in entry["metadata"]
    clear_focus(conn, tmp_path)
    conn.commit()
    assert not cloud._has_pending_auto_push(conn)
    assert "focus" not in json.loads(cloud._task_to_entry(task, conn)["content"])
    conn.close()


def test_session_start_stored_stale_missing_and_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = _db(tmp_path, monkeypatch)
    root = tmp_path / "worktree"
    root.mkdir()
    set_focus(conn, root, "sa-1")
    conn.commit()
    monkeypatch.chdir(root)
    runner = CliRunner()

    result = runner.invoke(
        main, ["hook", "session-start", "--session-id", "session-a", "--cwd", str(root)]
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["stored_focus"] == "sa-1"
    assert data["task_id"] == "sa-1"
    assert focus_cache_path(root).read_text().startswith("sa-1\n")

    update_task(conn, "sa-1", status="done")
    result = runner.invoke(
        main, ["hook", "session-start", "--session-id", "session-b", "--cwd", str(root)]
    )
    data = json.loads(result.output)
    assert data["stale_focus"] is True
    assert data["task_id"] is None
    # Startup never clears persisted focus; it only declines to link the task.
    assert data["stored_focus"] == "sa-1"
    assert get_focus(conn, root)["task_id"] == "sa-1"
    assert focus_cache_path(root).read_text().startswith("sa-1\n")

    set_focus(conn, root, "sa-2")
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("UPDATE focus SET task_id = 'sa-999' WHERE worktree_root = ?", (str(root),))
    conn.commit()
    conn.execute("PRAGMA foreign_keys = ON")
    result = runner.invoke(
        main, ["hook", "session-start", "--session-id", "session-c", "--cwd", str(root)]
    )
    data = json.loads(result.output)
    assert data["task_id"] is None
    assert data["warnings"][0]["code"] == "AUTO_TASK_NOT_FOUND"
    conn.execute("DELETE FROM focus WHERE worktree_root = ?", (str(root),))
    conn.commit()

    conn.execute("DELETE FROM sessions WHERE id LIKE 'session-%'")
    conn.commit()
    old = datetime.now() - timedelta(hours=2)
    create_session(conn, "interrupted", "sa-2", worktree_root=str(focus_root(root)))
    conn.execute("UPDATE sessions SET started_at = ? WHERE id = 'interrupted'", (old.isoformat(),))
    conn.commit()
    assert any(s["id"] == "interrupted" for s in get_interrupted_sessions(conn))
    result = runner.invoke(
        main, ["hook", "session-start", "--session-id", "session-d", "--cwd", str(root)]
    )
    data = json.loads(result.output)
    # The interrupted session appears only as a suggestion.
    assert data["stored_focus"] is None
    assert data["task_id"] is None, data
    assert data["focus"] is None
    assert [s["session_id"] for s in data["interrupted_sessions"]] == ["interrupted"]
    assert not focus_cache_path(root).exists()
    conn.close()


def test_session_start_requires_a_real_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _db(tmp_path, monkeypatch)
    conn.close()
    runner = CliRunner()
    missing = runner.invoke(main, ["hook", "session-start", "--session-id", "synthetic"])
    nonexistent = runner.invoke(
        main,
        ["hook", "session-start", "--session-id", "synthetic", "--cwd", str(tmp_path / "missing")],
    )
    assert missing.exit_code == 2
    assert nonexistent.exit_code == 2


def test_cross_worktree_listing_ignores_missing_roots_and_prunes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = _db(tmp_path, monkeypatch)
    current = tmp_path / "current"
    other = tmp_path / "other"
    missing = tmp_path / "removed"
    current.mkdir()
    other.mkdir()
    (current / "project-config.yaml").write_text(
        f"repo: sample\nworktrees:\n  - name: secondary\n    path: {other}\n"
    )
    (other / "project-config.yaml").write_text("repo: sample\n")
    set_focus(conn, other, "sa-1")
    set_focus(conn, missing, "sa-2")
    conn.commit()
    monkeypatch.chdir(current)

    assert get_tasks_focused_elsewhere() == {"sa-1"}
    info = get_worktree_focus_info(conn)
    assert info["sa-1"]["worktree_name"] == "secondary"
    assert "sa-2" not in info
    assert info["sa-1"]["time_ago"] == "unknown"
    assert info["sa-1"]["stale"] is False

    suggestions = CliRunner().invoke(main, ["suggest", "--json"])
    assert suggestions.exit_code == 0, suggestions.output
    assert [item["id"] for item in json.loads(suggestions.output)] == ["sa-2"]

    result = CliRunner().invoke(main, ["focus", "--prune", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["pruned"] == [str(missing)]
    assert get_focus(conn, missing) is None
    assert get_focus(conn, other)["task_id"] == "sa-1"
    conn.close()


def test_copied_git_hook_executes_packaged_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.chdir(repo)
    result = install_git_hook(get_hooks_source_dir())
    assert result["installed"]
    wrapper = repo / ".git" / "hooks" / "post-commit"
    assert str(get_hooks_source_dir() / "bloon-git-post-commit.sh") in wrapper.read_text()
    assert wrapper.stat().st_mode & 0o111
    completed = subprocess.run([str(wrapper)], capture_output=True, text=True, check=True)
    assert completed.returncode == 0


def test_malicious_repository_focus_file_is_ignored_by_hooks_and_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if shutil.which("jq") is None:
        pytest.skip("jq is required by the session-start shell hook")
    conn = _db(tmp_path, monkeypatch)
    conn.close()
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    claude = repo / ".claude"
    claude.mkdir()
    marker = tmp_path / "executed"
    payload = f'x"; touch {marker}; echo "'
    old_file = claude / "current-task"
    old_file.write_text(payload)
    home = tmp_path / "home"
    home.mkdir()
    env = os.environ.copy()
    env.update(
        HOME=str(home),
        BLOON_DB_PATH=str(tmp_path / "focus.db"),
        XDG_STATE_HOME=str(tmp_path / "xdg"),
        BLOON_AUTO_SYNC="0",
        PATH=str(Path(sys.executable).parent) + os.pathsep + env["PATH"],
    )
    hook = get_hooks_source_dir() / "bloon-session-start.sh"
    result = subprocess.run(
        ["bash", str(hook)],
        input=json.dumps({"session_id": "synthetic", "cwd": str(repo)}),
        text=True,
        capture_output=True,
        cwd=repo,
        env=env,
        check=True,
    )
    hook_output = json.loads(result.stdout)["hookSpecificOutput"]
    assert hook_output["hookEventName"] == "SessionStart"
    assert (
        "Session synthetic; bloon session list --all --limit -1 --json"
        in hook_output["additionalContext"]
    )
    assert "No focused task." in hook_output["additionalContext"]
    assert not marker.exists()
    assert old_file.read_text() == payload
    assert not (Path(env["XDG_STATE_HOME"]) / "bloon" / "focus").exists()

    result = subprocess.run(
        ["bloon", "status", "--json"],
        text=True,
        capture_output=True,
        cwd=repo,
        env=env,
        check=True,
    )
    assert json.loads(result.stdout)["current_focus"] is None
    assert not marker.exists()
