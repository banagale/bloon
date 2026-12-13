"""SessionEnd extracts the session ID like SessionStart and stays local."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from bloon.cli.hooks import get_hooks_source_dir

HOOK_TIMEOUT = 30


@pytest.fixture
def end_probe(tmp_path):
    """Run the packaged SessionEnd script against a recording ``bloon`` stub."""
    jq = shutil.which("jq")
    if jq is None:
        pytest.skip("jq is required by the SessionEnd shell contract")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "jq").symlink_to(jq)
    calls = tmp_path / "calls.log"
    cli = bin_dir / "bloon"
    cli.write_text(
        """#!/bin/bash
printf '%s\\0' "AUTO_SYNC=$BLOON_AUTO_SYNC" "SUPPRESS=$BLOON_SUPPRESS_CLOUD_WARN" \\
    "$@" END >> "$CALL_LOG"
exit "${STUB_EXIT:-0}"
"""
    )
    cli.chmod(0o755)
    hook = get_hooks_source_dir() / "bloon-session-end.sh"

    def run(stdin: str, **extra: str):
        result = subprocess.run(
            ["/bin/bash", str(hook)],
            env={"PATH": str(bin_dir), "HOME": str(tmp_path), "CALL_LOG": str(calls), **extra},
            cwd=tmp_path,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=HOOK_TIMEOUT,
        )
        assert result.returncode == 0, result
        assert result.stdout == ""
        assert result.stderr == ""
        if not calls.exists():
            return []
        calls_made, call = [], []
        for field in calls.read_text().split("\0")[:-1]:
            if field == "END":
                calls_made.append(call)
                call = []
            else:
                call.append(field)
        return calls_made

    return run


@pytest.mark.parametrize("session_id", ["prior\n", "prior\n\n", "--help", "-x"])
def test_session_id_is_passed_whole_after_the_separator(end_probe, session_id):
    (call,) = end_probe(json.dumps({"session_id": session_id}))
    assert call == [
        "AUTO_SYNC=0",
        "SUPPRESS=1",
        "session",
        "end",
        "--json",
        "--",
        session_id,
    ]


@pytest.mark.parametrize(
    "stdin",
    [
        "{not json",
        "",
        "[]",
        '"text"',
        "{}",
        '{"session_id": ""}',
        '{"session_id": 7}',
        '{"session_id": "a\\u0000b"}',
        '{"session_id": "one"} {"session_id": "two"}',
    ],
)
def test_malformed_events_fail_open_without_a_call(end_probe, stdin):
    assert end_probe(stdin) == []


def test_a_failed_end_still_exits_zero(end_probe):
    assert len(end_probe(json.dumps({"session_id": "prior"}), STUB_EXIT="5")) == 1


@pytest.fixture
def missing_cloud_client(tmp_path):
    """Configure cloud for HOME and hide the optional client from Python."""
    home = Path(tmp_path) / "home"
    cloud_config = home / ".config" / "bloon" / "cloud.json"
    cloud_config.parent.mkdir(parents=True)
    cloud_config.write_text('{"server_url": "https://example.test", "api_key": "example"}')
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "sitecustomize.py").write_text(
        "import importlib.util\n"
        "find_spec = importlib.util.find_spec\n"
        "importlib.util.find_spec = lambda name, *args: "
        "None if name == 'valt' else find_spec(name, *args)\n"
    )
    return {"HOME": str(home), "PYTHONPATH": str(shim)}


def test_lifecycle_hooks_run_with_a_missing_cloud_client(integration_env, missing_cloud_client):
    from bloon.cli.common import focus_root
    from bloon.db import create_project, create_task, get_session, set_focus

    if shutil.which("jq") is None:
        pytest.skip("jq is required by the lifecycle hooks")
    env = integration_env
    env.env.update(missing_cloud_client)
    # The availability check is live for ordinary --json commands here.
    code, _, stderr = env.run_bloon("stats", "--json")
    assert code != 0
    assert "'valt' package is not installed" in stderr

    create_project(env.conn, "example", "ex")
    create_task(env.conn, "ex-1", "Example task", "example")
    set_focus(env.conn, focus_root(env.tmp_path), "ex-1")
    env.conn.commit()
    session_id = "prior\n"

    code, stdout, _ = env.run_hook(
        "bloon-session-start.sh", {"session_id": session_id, "cwd": str(env.tmp_path)}
    )
    assert code == 0
    assert "unavailable" not in stdout
    assert get_session(env.conn, session_id)["task_id"] == "ex-1"

    code, _, _ = env.run_hook("bloon-precompact.sh", {"session_id": session_id})
    assert code == 0
    checkpoints = [row for row in env.get_activity("ex-1") if row["event_type"] == "checkpoint"]
    assert [row["session_id"] for row in checkpoints] == [session_id]

    code, _, _ = env.run_hook("bloon-session-end.sh", {"session_id": session_id})
    assert code == 0
    assert get_session(env.conn, session_id)["ended_at"] is not None
    assert get_session(env.conn, "prior") is None


def test_local_hook_diagnostics_run_with_a_missing_cloud_client(
    integration_env, missing_cloud_client
):
    """SessionStart's settings check and the git checkpoint stay local."""
    from bloon.cli.common import focus_root, refresh_focus_cache
    from bloon.db import create_project, create_task, set_focus

    if shutil.which("jq") is None:
        pytest.skip("jq is required by the lifecycle hooks")
    env = integration_env
    env.env.update(missing_cloud_client)
    root = env.tmp_path

    # A project settings file naming a missing SessionStart script is stale.
    settings = root / ".claude" / "settings.json"
    settings.parent.mkdir()
    missing = root / "missing" / "bloon-session-start.sh"
    settings.write_text(
        json.dumps(
            {
                "hooks": {
                    "SessionStart": [{"hooks": [{"type": "command", "command": f"bash {missing}"}]}]
                }
            }
        )
    )
    code, stdout, _ = env.run_hook(
        "bloon-session-start.sh", {"session_id": "first", "cwd": str(root)}
    )
    assert code == 0
    context = json.loads(stdout)["hookSpecificOutput"]["additionalContext"]
    assert context.startswith("Stale hooks: bloon hooks check.")

    create_project(env.conn, "example", "ex")
    create_task(env.conn, "ex-1", "Example task", "example")
    set_focus(env.conn, focus_root(root), "ex-1")
    env.conn.commit()
    refresh_focus_cache(env.conn, focus_root(root))
    for command in (
        ["git", "init", "-q"],
        [
            "git",
            "-c",
            "user.name=example",
            "-c",
            "user.email=user@example.test",
            "commit",
            "-q",
            "--allow-empty",
            "--no-verify",
            "-m",
            "Example change",
        ],
    ):
        env.run_command(command, check=True)
    result = env.run_command(["/bin/bash", str(env.hooks_dir / "bloon-git-post-commit.sh")])
    assert result.returncode == 0
    notes = [row["note"] for row in env.get_activity("ex-1") if row["event_type"] == "checkpoint"]
    assert len(notes) == 1 and "Example change" in notes[0], notes
