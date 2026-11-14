"""Advisory task claims and host-qualified local focus."""

import json
import os
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.cli.common import focus_cache_path, refresh_focus_cache
from bloon.db import (
    SCHEMA_VERSION,
    clear_focus,
    create_project,
    create_task,
    get_connection,
    get_focus,
    get_task,
    init_db,
    list_focus,
    set_focus,
    update_task,
)
from bloon.identity import CLAIM_FIELDS, detect_session_info, machine_name
from bloon.view.payload import open_readonly

SESSION_ENV = (
    "CLAUDE_SESSION_ID",
    "CODEX_SESSION_ID",
    "CODEX_THREAD_ID",
    "GEMINI_SESSION_ID",
    "CURSOR_SESSION_ID",
    "COPILOT_SESSION_ID",
    "BLOON_SESSION_ID",
    "CLAUDECODE",
)


@pytest.fixture
def claims_db(tmp_path, monkeypatch):
    for key in SESSION_ENV:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("MACHINE_NAME", "host-a")
    monkeypatch.setenv("CODEX_THREAD_ID", "session-a")
    monkeypatch.setenv("BLOON_DB_PATH", str(tmp_path / "tasks.db"))
    monkeypatch.setenv("BLOON_CONFIG_PATH", str(tmp_path / "config.yaml"))
    monkeypatch.chdir(tmp_path)
    conn = get_connection(tmp_path / "tasks.db")
    init_db(conn)
    create_project(conn, "product", "pd")
    create_task(conn, "pd-1", "Example task", "product")
    yield conn
    conn.close()


def claim(task):
    return {key: task[key] for key in CLAIM_FIELDS}


def test_identity_fallback_and_session_detection(monkeypatch):
    for key in SESSION_ENV:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("MACHINE_NAME", raising=False)
    monkeypatch.setattr("bloon.identity.socket.gethostname", lambda: "fallback-host")

    def unavailable(*args, **kwargs):
        raise OSError("ComputerName unavailable")

    monkeypatch.setattr("bloon.identity.subprocess.run", unavailable)
    assert machine_name() == "fallback-host"
    assert detect_session_info() == (None, None)
    monkeypatch.setenv("MACHINE_NAME", "")
    assert machine_name() == "fallback-host"
    monkeypatch.setenv("MACHINE_NAME", "host-b")
    assert machine_name() == "host-b"
    for variable, runtime in (
        ("CLAUDE_SESSION_ID", "claude"),
        ("CODEX_SESSION_ID", "codex"),
        ("CODEX_THREAD_ID", "codex"),
        ("GEMINI_SESSION_ID", "gemini"),
        ("CURSOR_SESSION_ID", "cursor"),
        ("COPILOT_SESSION_ID", "copilot"),
        ("BLOON_SESSION_ID", "claude"),
    ):
        monkeypatch.setenv(variable, "session")
        assert detect_session_info() == ("session", runtime)
        monkeypatch.delenv(variable)


def test_status_transition_claims_and_preserves_provenance(claims_db, monkeypatch):
    conn = claims_db
    update_task(conn, "pd-1", session_id="origin-session", session_source="origin")
    task = update_task(conn, "pd-1", status="in_progress")
    assert task["claimed_machine"] == "host-a"
    assert task["claimed_session"] == "session-a"
    assert task["claimed_agent"] == "codex"
    assert task["claimed_at"].endswith("+00:00")
    monkeypatch.setenv("MACHINE_NAME", "host-b")
    again = update_task(conn, "pd-1", status="in_progress", title="Edited")
    assert claim(again) == claim(task)
    assert again["session_id"] == "origin-session"
    assert again["session_source"] == "origin"
    created = create_task(conn, "pd-2", "Started at creation", "product", status="in_progress")
    assert created["claimed_machine"] == "host-b"


@pytest.mark.parametrize("status", ["done", "open", "archived", "closed"])
def test_leaving_work_clears_claim(claims_db, status):
    update_task(claims_db, "pd-1", status="in_progress")
    result = update_task(claims_db, "pd-1", status=status)
    assert all(result[key] is None for key in CLAIM_FIELDS)


def test_focus_is_idempotent_and_claim_is_transactional(claims_db, tmp_path, monkeypatch):
    conn = claims_db
    first = set_focus(conn, tmp_path, "pd-1")
    conn.commit()
    assert first["status"] == "open"
    assert first["claimed_session"] == "session-a"  # No local sessions row needed.
    again = set_focus(conn, tmp_path, "pd-1")
    conn.commit()
    assert claim(again) == claim(first)
    assert again["updated_at"] == first["updated_at"]
    monkeypatch.setenv("CODEX_THREAD_ID", "session-b")
    set_focus(conn, tmp_path, "pd-1")
    conn.rollback()
    assert claim(get_task(conn, "pd-1")) == claim(first)
    changed = set_focus(conn, tmp_path, "pd-1", session_id="explicit-session")
    conn.commit()
    assert changed["claimed_session"] == "explicit-session"
    assert changed["claimed_at"] > first["claimed_at"]
    clear_focus(conn, tmp_path)
    conn.commit()
    assert claim(get_task(conn, "pd-1")) == claim(changed)


@pytest.mark.parametrize("status", ["done", "closed", "archived"])
def test_focusing_terminal_task_does_not_reclaim(claims_db, tmp_path, status):
    update_task(claims_db, "pd-1", status=status)
    set_focus(claims_db, tmp_path, "pd-1")
    assert all(get_task(claims_db, "pd-1")[key] is None for key in CLAIM_FIELDS)


def test_same_root_on_two_hosts_and_cache_are_independent(claims_db, tmp_path, monkeypatch):
    conn = claims_db
    create_task(conn, "pd-2", "Second", "product")
    set_focus(conn, tmp_path, "pd-1")
    conn.commit()
    refresh_focus_cache(conn, tmp_path)
    first_cache = focus_cache_path(tmp_path)
    monkeypatch.setenv("MACHINE_NAME", "host-b")
    assert get_focus(conn, tmp_path) is None
    assert list_focus(conn) == []
    set_focus(conn, tmp_path, "pd-2")
    conn.commit()
    refresh_focus_cache(conn, tmp_path)
    second_cache = focus_cache_path(tmp_path)
    assert first_cache != second_cache
    assert first_cache.read_text().startswith("pd-1\n")
    assert second_cache.read_text().startswith("pd-2\n")
    assert get_focus(conn, tmp_path)["task_id"] == "pd-2"
    assert [r["task_id"] for r in list_focus(conn)] == ["pd-2"]
    clear_focus(conn, tmp_path)
    conn.commit()
    monkeypatch.setenv("MACHINE_NAME", "host-a")
    assert get_focus(conn, tmp_path)["task_id"] == "pd-1"


def test_legacy_focus_migration_preserves_rows_and_task_timestamps(
    claims_db, tmp_path, monkeypatch
):
    conn = claims_db
    before = get_task(conn, "pd-1")
    conn.execute("DROP TABLE focus")
    conn.execute("""CREATE TABLE focus (
        worktree_root TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
        set_at TEXT NOT NULL, session_id TEXT)""")
    conn.execute(
        "INSERT INTO focus VALUES (?, 'pd-1', '2020-01-01', 'old-session')", (str(tmp_path),)
    )
    for column in CLAIM_FIELDS:
        conn.execute(f"ALTER TABLE tasks DROP COLUMN {column}")
    conn.execute("UPDATE schema_version SET version=21")
    conn.commit()
    with open_readonly(tmp_path / "tasks.db") as ro:
        assert get_focus(ro, tmp_path)["task_id"] == "pd-1"
    init_db(conn)
    init_db(conn)
    assert conn.execute("SELECT version FROM schema_version").fetchone()[0] == SCHEMA_VERSION
    focus = get_focus(conn, tmp_path)
    assert focus["machine"] == "host-a"
    assert focus["session_id"] == "old-session"
    assert focus["set_at"] == "2020-01-01"
    after = get_task(conn, "pd-1")
    assert after["updated_at"] == before["updated_at"]
    assert all(after[key] is None for key in CLAIM_FIELDS)
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    monkeypatch.setenv("MACHINE_NAME", "host-b")
    assert get_focus(conn, tmp_path) is None


def test_cli_lifecycle_and_all_read_surfaces(claims_db, tmp_path):
    runner = CliRunner()

    def run(*args):
        result = runner.invoke(main, list(args))
        assert result.exit_code == 0, (result.output, result.exception)
        return result.output

    run("edit", "pd-1", "--status", "in_progress")
    run("focus", "pd-1")
    before = get_task(claims_db, "pd-1")
    for args in (("show", "pd-1", "--json"), ("list", "--global", "--json")):
        output = json.loads(run(*args))
        assert claim(output[0] if isinstance(output, list) else output) == claim(before)
    status = json.loads(run("status", "--global", "--json"))
    assert claim(status["focus_task"]) == claim(before)
    assert claim(status["claimed_tasks"][0]) == claim(before)
    for args in (
        ("show", "pd-1", "--full"),
        ("list", "--global"),
        ("list", "--global", "--format", "markdown"),
        ("list", "--global", "--format", "csv"),
        ("status", "--global"),
        ("read", "pd-1", "--markdown", "--include-claim"),
        ("read", "pd-1"),
    ):
        assert "host-a" in run(*args), args
    artifact = Path(run("view", "pd-1", "--no-open", "--print-url").strip())
    html = artifact.read_text()
    for value in ("host-a", "session-a", "codex", "Claimed at"):
        assert value in html
    assert get_task(claims_db, "pd-1")["updated_at"] == before["updated_at"]
    run("done", "pd-1", "--no-git")
    assert all(get_task(claims_db, "pd-1")[key] is None for key in CLAIM_FIELDS)
    run("reopen", "pd-1")
    run("focus", "pd-1")
    assert get_task(claims_db, "pd-1")["claimed_machine"] == "host-a"
    run("reopen", "pd-1")
    assert all(get_task(claims_db, "pd-1")[key] is None for key in CLAIM_FIELDS)


def test_hook_status_preserves_claims_and_does_not_take_over(claims_db, tmp_path, monkeypatch):
    set_focus(claims_db, tmp_path, "pd-1")
    claims_db.commit()
    before = get_task(claims_db, "pd-1")
    monkeypatch.setenv("CODEX_THREAD_ID", "session-b")
    result = CliRunner().invoke(
        main,
        [
            "hook",
            "session-start",
            "--session-id",
            "session-b",
            "--cwd",
            str(tmp_path),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    assert claim(json.loads(result.output)["focus"]) == claim(before)
    assert get_task(claims_db, "pd-1")["updated_at"] == before["updated_at"]


@pytest.mark.parametrize("label", [None, "", "Example’s Desktop"])
def test_shell_cache_hostname_fallback_matches_python(tmp_path, monkeypatch, label):
    if label is None:
        monkeypatch.delenv("MACHINE_NAME", raising=False)
    else:
        monkeypatch.setenv("MACHINE_NAME", label)
    lib = Path(__file__).parents[1] / "src/bloon/hooks/bloon-focus-lib.sh"
    result = subprocess.run(
        ["bash", "-c", 'source "$1"; bloon_focus_cache_path "$2"', "bash", str(lib), str(tmp_path)],
        capture_output=True,
        text=True,
        check=True,
        env=os.environ.copy(),
    )
    assert result.stdout.strip() == str(focus_cache_path(tmp_path))


def test_focus_through_alias_claims_canonical_task(claims_db, tmp_path):
    claims_db.execute("INSERT INTO task_aliases (old_id, new_id) VALUES ('pd-9', 'pd-1')")
    claims_db.commit()
    task = set_focus(claims_db, tmp_path, "pd-9")
    claims_db.commit()
    assert task["claimed_machine"] == "host-a"
    assert task["id"] == "pd-1"
    assert get_focus(claims_db, tmp_path)["task_id"] == "pd-1"


def test_prune_cannot_delete_another_hosts_focus(claims_db, tmp_path, monkeypatch):
    absent = tmp_path / "remote-checkout"
    monkeypatch.setenv("MACHINE_NAME", "host-b")
    set_focus(claims_db, absent, "pd-1")
    claims_db.commit()
    monkeypatch.setenv("MACHINE_NAME", "host-a")
    result = CliRunner().invoke(main, ["focus", "--prune", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["pruned"] == []
    monkeypatch.setenv("MACHINE_NAME", "host-b")
    assert get_focus(claims_db, absent)["task_id"] == "pd-1"


def test_prompt_hook_attributes_its_payload_session(claims_db, tmp_path):
    import shutil
    import sys

    if not shutil.which("jq"):
        pytest.skip("prompt hook requires jq")
    hook = Path(__file__).parents[1] / "src/bloon/hooks/bloon-prompt-detect.sh"
    env = {**os.environ, "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}"}
    result = subprocess.run(
        ["bash", str(hook)],
        input=json.dumps(
            {"cwd": str(tmp_path), "prompt": "Work on pd-1", "session_id": "hook-session"}
        ),
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    assert "Focus set" in result.stdout
    task = get_task(claims_db, "pd-1")
    assert task["claimed_machine"] == "host-a"
    assert task["claimed_session"] == "hook-session"
    assert task["claimed_agent"] == "claude"


@pytest.mark.parametrize("caller", ["helper", "command", "prompt", "init", "done"])
def test_incidental_focus_preserves_foreign_claim(claims_db, tmp_path, monkeypatch, caller):
    from bloon.db import queue_add

    conn = claims_db
    if caller == "done":
        set_focus(conn, tmp_path / "peer-checkout", "pd-1")
        conn.commit()
    else:
        update_task(conn, "pd-1", status="in_progress")
    before = get_task(conn, "pd-1")
    monkeypatch.setenv("MACHINE_NAME", "host-b")
    monkeypatch.setenv("CODEX_THREAD_ID", "session-b")
    runner = CliRunner()
    if caller == "helper":
        set_focus(conn, tmp_path, "pd-1")
        conn.commit()
    elif caller == "command":
        result = runner.invoke(main, ["focus", "pd-1", "--no-takeover"])
        assert result.exit_code == 0, result.output
        assert "Took claim" not in result.output
    elif caller == "prompt":
        _run_prompt_hook(tmp_path)
    elif caller == "init":
        (tmp_path / "project-config.yaml").write_text("repo: product\ntask:\n  autofocus: true\n")
        result = runner.invoke(main, ["init", "--json"])
        assert result.exit_code == 0, result.output
        assert json.loads(result.output)["focus"]["task_id"] == "pd-1"
    else:
        create_task(conn, "pd-2", "Umbrella", "product")
        create_task(conn, "pd-3", "Parent", "product", parent_id="pd-2")
        create_task(conn, "pd-4", "Finishing leaf", "product", parent_id="pd-3")
        queue_add(conn, "pd-1")
        set_focus(conn, tmp_path, "pd-4")
        conn.commit()
        result = runner.invoke(main, ["done", "pd-4", "--no-git", "--json"])
        assert result.exit_code == 0, result.output
    assert get_focus(conn, tmp_path)["task_id"] == "pd-1"
    assert get_task(conn, "pd-1") == before


@pytest.mark.parametrize("json_output", [False, True])
def test_explicit_focus_takes_over_and_names_displaced_machine(
    claims_db, tmp_path, monkeypatch, json_output
):
    set_focus(claims_db, tmp_path, "pd-1")
    claims_db.commit()
    monkeypatch.setenv("MACHINE_NAME", "host-b")
    args = ["focus", "pd-1"] + (["--json"] if json_output else [])
    result = CliRunner().invoke(main, args)
    assert result.exit_code == 0, result.output
    assert result.stderr.splitlines() == ["Took claim from host-a"]
    if json_output:
        assert json.loads(result.stdout)["task_id"] == "pd-1"
    assert get_task(claims_db, "pd-1")["claimed_machine"] == "host-b"
    again = CliRunner().invoke(main, args)
    assert again.exit_code == 0, again.output
    assert "Took claim" not in again.output


def _run_prompt_hook(root):
    import shutil
    import sys

    if not shutil.which("jq"):
        pytest.skip("prompt hook requires jq")
    hook = Path(__file__).parents[1] / "src/bloon/hooks/bloon-prompt-detect.sh"
    result = subprocess.run(
        ["bash", str(hook)],
        input=json.dumps(
            {"cwd": str(root), "prompt": "Work on pd-1", "session_id": "hook-session"}
        ),
        text=True,
        capture_output=True,
        env={**os.environ, "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}"},
        check=True,
    )
    assert "Focus set" in result.stdout


def _legacy_focus(conn, root):
    conn.execute("DROP TABLE focus")
    conn.execute("""CREATE TABLE focus (
        worktree_root TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
        set_at TEXT NOT NULL, session_id TEXT)""")
    conn.execute("CREATE INDEX idx_focus_task ON focus(task_id)")
    conn.execute("INSERT INTO focus VALUES (?, 'pd-1', '2020-01-01', 'old-session')", (str(root),))
    for column in CLAIM_FIELDS:
        conn.execute(f"ALTER TABLE tasks DROP COLUMN {column}")
    conn.execute("UPDATE schema_version SET version=21")
    conn.commit()


def test_migration_process_crash_before_copy_is_atomic(claims_db, tmp_path):
    import sys

    _legacy_focus(claims_db, tmp_path)
    script = """
import os
import sys
from pathlib import Path
from bloon.db import get_connection, init_db
conn = get_connection(Path(sys.argv[1]))
def interrupt_before_copy(sql):
    if sql.lstrip().startswith("INSERT INTO focus ("):
        os._exit(73)
conn.set_trace_callback(interrupt_before_copy)
init_db(conn)
"""
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path / "tasks.db")])
    assert result.returncode == 73
    assert claims_db.execute("SELECT version FROM schema_version").fetchone()[0] == 21
    assert get_focus(claims_db, tmp_path)["session_id"] == "old-session"
    assert "claimed_machine" not in {
        row[1] for row in claims_db.execute("PRAGMA table_info(tasks)")
    }
    assert not claims_db.execute("PRAGMA table_info(focus_legacy)").fetchall()
    init_db(claims_db)
    assert get_focus(claims_db, tmp_path)["session_id"] == "old-session"
    assert get_focus(claims_db, tmp_path)["machine"] == "host-a"
    assert claims_db.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("created_new_table", [False, True])
def test_migration_recovers_legacy_table_from_previous_build(
    claims_db, tmp_path, created_new_table
):
    _legacy_focus(claims_db, tmp_path)
    before = get_task(claims_db, "pd-1")["updated_at"]
    claims_db.execute("ALTER TABLE focus RENAME TO focus_legacy")
    if created_new_table:
        claims_db.execute("""CREATE TABLE focus (
            machine TEXT NOT NULL, worktree_root TEXT NOT NULL,
            task_id TEXT NOT NULL REFERENCES tasks(id),
            set_at TEXT NOT NULL, session_id TEXT, PRIMARY KEY(machine, worktree_root))""")
    claims_db.commit()
    init_db(claims_db)
    init_db(claims_db)
    row = get_focus(claims_db, tmp_path)
    assert row["task_id"] == "pd-1"
    assert row["session_id"] == "old-session"
    assert row["set_at"] == "2020-01-01"
    assert not claims_db.execute("PRAGMA table_info(focus_legacy)").fetchall()
    assert claims_db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert get_task(claims_db, "pd-1")["updated_at"] == before


def test_claim_displays_are_compact_and_csv_keeps_id_first(claims_db, tmp_path):
    import csv
    from datetime import datetime

    from bloon.cli.common import console
    from bloon.identity import format_claim, format_claim_time

    task = set_focus(claims_db, tmp_path, "pd-1")
    claims_db.commit()
    assert format_claim(task) == "host-a / codex / just now"
    runner = CliRunner()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(console, "width", 80)
        for args in (["list", "--global"], ["status", "--global"]):
            result = runner.invoke(main, args)
            assert result.exit_code == 0, result.output
            lines = [line for line in result.output.splitlines() if "host-a" in line]
            assert len(lines) == 1
            assert "codex" in lines[0]
            assert "session-a" not in result.output
            assert task["claimed_at"] not in result.output
    stamp = "2020-06-01T12:34:56+04:00"
    expected = datetime.fromisoformat(stamp).astimezone().strftime("%b %d, %Y %H:%M %Z")
    assert format_claim_time(stamp) == expected
    result = runner.invoke(main, ["show", "pd-1"])
    assert result.exit_code == 0, result.output
    assert format_claim_time(task["claimed_at"]) in result.output
    assert task["claimed_at"] not in result.output
    assert "session-a" in result.output
    csv_result = runner.invoke(main, ["list", "--global", "--format", "csv"])
    header = next(csv.reader(csv_result.output.splitlines()))
    assert header[0] == "id"
    assert header[-4:] == list(CLAIM_FIELDS)


def test_macos_computer_name_fallback(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.delenv("MACHINE_NAME", raising=False)
    monkeypatch.setattr("bloon.identity.sys.platform", "darwin")
    monkeypatch.setattr("bloon.identity.socket.gethostname", lambda: "network-host")

    def scutil(args, **kwargs):
        assert args == ["/usr/sbin/scutil", "--get", "ComputerName"]
        return SimpleNamespace(stdout="Example’s Desktop\n")

    monkeypatch.setattr("bloon.identity.subprocess.run", scutil)
    assert machine_name() == "Example’s Desktop"
    monkeypatch.setenv("MACHINE_NAME", "explicit-host")
    assert machine_name() == "explicit-host"
