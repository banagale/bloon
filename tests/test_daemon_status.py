"""Tests for `bloon daemon status` (bl-616).

launchctl is never run for real: subprocess.run is replaced with a fake that
returns captured `launchctl print` output shapes.
"""

import json
import os
import subprocess

import pytest
from click.testing import CliRunner

import bloon.cli.hooks as hooks_mod
from bloon.cli import main

LABEL = "com.bloon.artifact-watcher"

# Shape of `launchctl print gui/<uid>/<label>` for a periodic LaunchAgent
# between runs. Nested blocks carry their own `state`/`active count` lines.
IDLE_OUTPUT = """gui/501/com.bloon.artifact-watcher = {
\tactive count = 0
\tpath = /tmp/example/Library/LaunchAgents/com.bloon.artifact-watcher.plist
\ttype = LaunchAgent
\tstate = not running

\tprogram = /tmp/example/hooks/bloon-artifact-watch.sh
\targuments = {
\t\t/tmp/example/hooks/bloon-artifact-watch.sh
\t}

\tenvironment = {
\t\tHOME => /tmp/example
\t\tXPC_SERVICE_NAME => com.bloon.artifact-watcher
\t}

\tdomain = gui/501 [100020]
\tminimum runtime = 10
\texit timeout = 5
\truns = 1418
\tlast exit code = 0

\tresource coalition = {
\t\tID = 1345
\t\ttype = resource
\t\tstate = active
\t\tactive count = 1
\t\tname = com.bloon.artifact-watcher
\t}

\tspawn type = daemon (3)
\trun interval = 300 seconds
\tjob state = exited
\tproperties = runatload | inferred program | managed LWCR
}
"""

RUNNING_OUTPUT = IDLE_OUTPUT.replace("\tstate = not running", "\tstate = running").replace(
    "\truns = 1418\n", "\truns = 1419\n\tpid = 4242\n"
)
FAILING_OUTPUT = IDLE_OUTPUT.replace("last exit code = 0", "last exit code = 78: EX_CONFIG")
NEVER_RUN_OUTPUT = IDLE_OUTPUT.replace("last exit code = 0", "last exit code = (never exited)")
NOT_FOUND_STDERR = (
    "Bad request.\n"
    'Could not find service "com.bloon.artifact-watcher" in domain for user gui: 501\n'
)


@pytest.fixture
def fake_launchctl(monkeypatch, tmp_path):
    """Isolate HOME, force darwin, and fake `launchctl print`."""
    home = tmp_path / "home"
    agents = home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    (agents / hooks_mod.LAUNCHD_PLIST).write_text("<plist/>\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(hooks_mod.sys, "platform", "darwin")

    calls: list[list[str]] = []
    response = {"returncode": 0, "stdout": IDLE_OUTPUT, "stderr": ""}

    def fake_run(args, **kwargs):
        calls.append(list(args))
        return subprocess.CompletedProcess(
            args, response["returncode"], response["stdout"], response["stderr"]
        )

    monkeypatch.setattr(hooks_mod.subprocess, "run", fake_run)
    return {"calls": calls, "response": response, "home": home}


def _status_json() -> dict:
    result = CliRunner().invoke(main, ["daemon", "status", "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def test_status_queries_gui_domain(fake_launchctl):
    """bl-616: status names gui/<uid> explicitly instead of `launchctl list`."""
    data = _status_json()
    target = f"gui/{os.getuid()}/{LABEL}"
    assert fake_launchctl["calls"] == [["launchctl", "print", target]]
    assert data["service"] == target
    assert data["loaded"] is True


def test_idle_periodic_job_is_healthy(fake_launchctl):
    """bl-616: a loaded periodic job between runs is idle and healthy."""
    data = _status_json()
    assert data["state"] == "idle"
    assert data["healthy"] is True
    assert data["running"] is False
    assert data["launchd_state"] == "not running"
    assert data["run_interval_seconds"] == 300
    assert data["runs"] == 1418
    assert data["last_exit_code"] == 0
    assert "pid" not in data

    result = CliRunner().invoke(main, ["daemon", "status"])
    assert "loaded and idle between runs" in result.output
    assert "not running" not in result.output
    assert "every 300s, last exit 0, 1418 runs" in result.output


def test_nested_block_state_does_not_leak(fake_launchctl):
    """The coalition's `state = active` must not be read as the job state."""
    fields = hooks_mod.parse_launchctl_print(IDLE_OUTPUT)
    assert fields["state"] == "not running"
    assert fields["active count"] == "0"
    assert "ID" not in fields
    assert "HOME" not in fields


def test_running_job_reports_pid(fake_launchctl):
    fake_launchctl["response"]["stdout"] = RUNNING_OUTPUT
    data = _status_json()
    assert data["state"] == "running"
    assert data["running"] is True
    assert data["healthy"] is True
    assert data["pid"] == 4242

    result = CliRunner().invoke(main, ["daemon", "status"])
    assert "running (PID: 4242)" in result.output


def test_nonzero_last_exit_is_failing(fake_launchctl):
    fake_launchctl["response"]["stdout"] = FAILING_OUTPUT
    data = _status_json()
    assert data["state"] == "failing"
    assert data["healthy"] is False
    assert data["last_exit_code"] == 78

    result = CliRunner().invoke(main, ["daemon", "status"])
    assert "last run failed (last exit 78)" in result.output
    assert "bloon daemon logs -e" in result.output


def test_never_run_job_is_idle(fake_launchctl):
    fake_launchctl["response"]["stdout"] = NEVER_RUN_OUTPUT
    data = _status_json()
    assert data["state"] == "idle"
    assert data["healthy"] is True
    assert data["last_exit_code"] is None
    assert data["last_exit"] == "(never exited)"


def test_service_missing_from_domain_is_not_loaded(fake_launchctl):
    fake_launchctl["response"].update(returncode=113, stdout="", stderr=NOT_FOUND_STDERR)
    data = _status_json()
    assert data["state"] == "not_loaded"
    assert data["loaded"] is False
    assert data["healthy"] is False
    assert data["installed"] is True

    result = CliRunner().invoke(main, ["daemon", "status"])
    domain = f"gui/{os.getuid()}"
    assert f"not loaded in {domain}" in result.output
    assert f"launchctl bootstrap {domain}" in result.output


def test_query_failure_is_unknown_not_stopped(fake_launchctl):
    """A launchctl error other than 'not found' is reported as unknown."""
    fake_launchctl["response"].update(returncode=1, stdout="", stderr="Operation not permitted")
    data = _status_json()
    assert data["state"] == "unknown"
    assert data["loaded"] is False
    assert data["error"] == "Operation not permitted"

    result = CliRunner().invoke(main, ["daemon", "status"])
    assert "Could not query launchd" in result.output


def test_not_installed_and_not_loaded(fake_launchctl):
    (fake_launchctl["home"] / "Library" / "LaunchAgents" / hooks_mod.LAUNCHD_PLIST).unlink()
    fake_launchctl["response"].update(returncode=113, stdout="", stderr=NOT_FOUND_STDERR)
    result = CliRunner().invoke(main, ["daemon", "status"])
    assert "not installed" in result.output
    assert "bloon hooks install --global" in result.output
