"""Exercise the installed Bloon wheel from a disposable workspace."""

import json
import os
import shlex
import sqlite3
import subprocess
import sys
import sysconfig
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory


def smoke(root: Path) -> None:
    workspace = root / "workspace"
    workspace.mkdir()
    home = root / "home"
    home.mkdir()
    db = root / "test.db"
    exports = root / "session.env"
    bloon = Path(sys.executable).with_name("bloon")
    site_packages = Path(sysconfig.get_path("purelib")).resolve()
    stub_bin = root / "bin"
    stub_bin.mkdir()
    launchctl = stub_bin / "launchctl"
    launchctl.write_text('#!/bin/sh\ntouch "${0%/*}/launchctl-called"\nexit 1\n')
    launchctl.chmod(0o755)
    env = {
        "PATH": os.pathsep.join((str(stub_bin), str(bloon.parent), os.defpath, os.environ["PATH"])),
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(root / "config"),
        "XDG_STATE_HOME": str(root / "state"),
        "XDG_DATA_HOME": str(root / "data"),
        "XDG_CACHE_HOME": str(root / "cache"),
        "BLOON_DB_PATH": str(db),
        "BLOON_CONFIG_PATH": str(root / "config.yaml"),
        "BLOON_LOG_PATH": str(root / "errors.log"),
        "BLOON_AUTO_SYNC": "0",
        "CLAUDE_ENV_FILE": str(exports),
        "CLAUDE_PROJECT_DIR": str(workspace),
    }

    def run(*args, event=None):
        result = subprocess.run(
            args,
            cwd=workspace,
            env=env,
            input=json.dumps(event) if event is not None else "",
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode:
            raise SystemExit(
                f"{shlex.join(map(str, args))} failed ({result.returncode})\n"
                f"{result.stdout}{result.stderr}"
            )
        return result.stdout

    def cli(*args):
        return run(bloon, *args)

    cli("doctor")
    cli("hooks", "list")
    cli("skills", "list")
    cli("hooks", "install", "--project")
    settings = json.loads((workspace / ".claude/settings.json").read_text())

    def hook(name, **event):
        (group,) = settings["hooks"][name]
        (handler,) = group["hooks"]
        command = shlex.split(handler["command"])
        script = Path(command[-1]).resolve()
        assert script.is_file() and script.is_relative_to(site_packages), script
        output = run(*command, event=event)
        return json.loads(output) if output.strip() else None

    cli("project", "add", "product", "--prefix", "pd")
    task_id = json.loads(cli("add", "Wheel smoke task", "-p", "product", "--json"))["id"]
    cli("focus", task_id)
    session_id = "example-session"
    event = {"session_id": session_id, "cwd": str(workspace)}
    started = hook("SessionStart", **event, source="startup")["hookSpecificOutput"]
    assert started["hookEventName"] == "SessionStart", started
    assert task_id in started["additionalContext"], started
    assert f"export BLOON_SESSION_ID={session_id}" in exports.read_text()
    (active,) = json.loads(cli("session", "list", task_id, "--json"))
    assert active["id"] == session_id and active["ended_at"] is None, active

    note = "Verify the installed wheel checkpoint"
    checkpoint = json.loads(
        cli("checkpoint", "--session-id", session_id, "--message", note, "--json")
    )
    assert checkpoint["task_id"] == task_id and checkpoint["session_id"] == session_id

    # Simulate a session old enough for interruption recovery without waiting an hour.
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "UPDATE sessions SET started_at = "
            "strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now', '-2 hours') "
            "WHERE id = ?",
            (session_id,),
        )
    recovery = json.loads(cli("session", "check", "--json"))
    assert recovery["interrupted"], recovery
    (interrupted,) = recovery["sessions"]
    assert interrupted["session_id"] == session_id and interrupted["task_id"] == task_id
    (saved,) = [entry for entry in interrupted["work_log"] if entry["event_type"] == "checkpoint"]
    assert saved["id"] == checkpoint["id"] and saved["note"] == note

    # SessionEnd is silent by design; confirm the end through the CLI instead.
    assert hook("SessionEnd", **event) is None
    (ended,) = json.loads(cli("session", "list", task_id, "--all", "--json"))
    assert ended["id"] == session_id and ended["ended_at"], ended
    assert json.loads(cli("session", "check", "--json")) == {"interrupted": False, "sessions": []}
    assert not (stub_bin / "launchctl-called").exists()


if __name__ == "__main__":
    with TemporaryDirectory(prefix="wheel-smoke-") as directory:
        smoke(Path(directory).resolve())
    print(
        "Installed-wheel smoke passed: hook installation, SessionStart, "
        "checkpoint, recovery, SessionEnd."
    )
