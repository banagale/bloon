"""bl-618: daemon start/stop and install use explicit gui/<uid> launchctl commands.

launchctl is never run for real: subprocess.run is replaced with a scripted fake.
"""

import os
import subprocess

import pytest
from click.testing import CliRunner

from bloon.cli import hooks as hooks_mod
from bloon.cli.main import main

DOMAIN = f"gui/{os.getuid()}"
TARGET = f"{DOMAIN}/{hooks_mod.WATCHER_LABEL}"
PRINT_OK = "com.bloon.artifact-watcher = {\n\tstate = waiting\n\tlast exit code = 0\n}\n"


@pytest.fixture
def fake_launchctl(monkeypatch, tmp_path):
    """Isolate HOME, force darwin, and script launchctl by subcommand."""
    home = tmp_path / "home"
    agents = home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    plist = agents / hooks_mod.LAUNCHD_PLIST
    plist.write_text("<plist/>\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(hooks_mod.sys, "platform", "darwin")

    calls: list[list[str]] = []
    responses = {
        "bootstrap": (0, "", ""),
        "bootout": (0, "", ""),
        "print": (0, PRINT_OK, ""),
    }

    def fake_run(args, **kwargs):
        calls.append(list(args))
        code, out, err = responses[args[1]]
        return subprocess.CompletedProcess(args, code, out, err)

    monkeypatch.setattr(hooks_mod.subprocess, "run", fake_run)
    return {"calls": calls, "responses": responses, "plist": plist}


def _invoke(*args):
    return CliRunner().invoke(main, ["daemon", *args])


def test_start_bootstraps_gui_domain_and_reports_state(fake_launchctl):
    result = _invoke("start")
    assert result.exit_code == 0, result.output
    assert "started" in result.output
    assert "State: idle" in result.output
    calls = fake_launchctl["calls"]
    assert calls[0] == ["launchctl", "bootstrap", DOMAIN, str(fake_launchctl["plist"])]
    assert calls[1] == ["launchctl", "print", TARGET]
    assert not any(c[1] in ("load", "unload") for c in calls)


def test_start_exit_5_with_loaded_service_is_already_running(fake_launchctl):
    fake_launchctl["responses"]["bootstrap"] = (
        5,
        "",
        "Bootstrap failed: 5: Input/output error\n",
    )
    result = _invoke("start")
    assert "already running" in result.output
    assert "Failed" not in result.output
    assert ["launchctl", "print", TARGET] in fake_launchctl["calls"]


def test_start_exit_5_with_service_absent_is_a_failure(fake_launchctl):
    fake_launchctl["responses"]["bootstrap"] = (
        5,
        "",
        "Bootstrap failed: 5: Input/output error\n",
    )
    fake_launchctl["responses"]["print"] = (113, "", "Could not find service\n")
    result = _invoke("start")
    assert "Failed to start" in result.output


def test_start_requires_installed_plist(fake_launchctl):
    fake_launchctl["plist"].unlink()
    result = _invoke("start")
    assert "not installed" in result.output
    assert fake_launchctl["calls"] == []


def test_stop_boots_out_gui_service(fake_launchctl):
    result = _invoke("stop")
    assert result.exit_code == 0, result.output
    assert "stopped" in result.output
    assert fake_launchctl["calls"] == [["launchctl", "bootout", TARGET]]


@pytest.mark.parametrize(
    "code,err",
    [(3, "Boot-out failed: 3: No such process\n"), (113, "Could not find service\n")],
)
def test_stop_tolerates_not_loaded(fake_launchctl, code, err):
    fake_launchctl["responses"]["bootout"] = (code, "", err)
    result = _invoke("stop")
    assert "was not running" in result.output
    assert "Failed" not in result.output


def test_stop_reports_other_errors(fake_launchctl):
    fake_launchctl["responses"]["bootout"] = (1, "", "Operation not permitted\n")
    result = _invoke("stop")
    assert "Failed to stop" in result.output


def test_install_boots_out_then_bootstraps_gui_domain(fake_launchctl):
    source_dir = hooks_mod.get_hooks_source_dir()
    fake_launchctl["responses"]["bootout"] = (3, "", "No such process\n")
    result = hooks_mod.install_artifact_daemon(source_dir, source_dir, force=True)
    assert result["installed"] and result["loaded"] and result["error"] is None
    assert fake_launchctl["calls"] == [
        ["launchctl", "print", TARGET],
        ["launchctl", "bootout", TARGET],
        ["launchctl", "bootstrap", DOMAIN, str(fake_launchctl["plist"])],
    ]


def test_install_reports_bootstrap_failure(fake_launchctl):
    source_dir = hooks_mod.get_hooks_source_dir()
    fake_launchctl["responses"]["bootstrap"] = (1, "", "Operation not permitted\n")
    result = hooks_mod.install_artifact_daemon(source_dir, source_dir, force=True)
    assert result["installed"] and not result["loaded"]
    assert "Operation not permitted" in result["error"]
