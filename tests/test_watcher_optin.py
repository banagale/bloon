"""The artifact watcher launchd job is opt-in and never replaces another install's job.

launchctl is never run for real: subprocess.run is replaced with a scripted fake,
and the conftest stub shadows the binary as a second guard.
"""

import json
import subprocess

import pytest
from click.testing import CliRunner

from bloon.cli import hooks as hooks_mod
from bloon.cli.main import main

LOADED_ELSEWHERE = (
    "com.bloon.artifact-watcher = {\n"
    "\tstate = waiting\n"
    "\tpath = /elsewhere/Library/LaunchAgents/com.bloon.artifact-watcher.plist\n"
    "\tlast exit code = 0\n"
    "}\n"
)


@pytest.fixture
def launchctl(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(hooks_mod.sys, "platform", "darwin")
    state = {"calls": [], "print": (113, "", "Could not find service\n")}

    def fake_run(args, **kwargs):
        state["calls"].append(list(args))
        if args[0] != "launchctl":
            return subprocess.run(args, **kwargs)
        if args[1] == "print":
            code, out, err = state["print"]
            return subprocess.CompletedProcess(args, code, out, err)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(hooks_mod.subprocess, "run", fake_run)
    state["home"] = home
    state["plist"] = home / "Library" / "LaunchAgents" / hooks_mod.LAUNCHD_PLIST
    return state


def _mutating(calls):
    return [c for c in calls if c[0] == "launchctl" and c[1] in ("bootstrap", "bootout")]


def test_hooks_install_does_not_touch_the_watcher(launchctl):
    result = CliRunner().invoke(main, ["hooks", "install"])
    assert result.exit_code == 0, result.output
    assert not launchctl["plist"].exists()
    assert _mutating(launchctl["calls"]) == []
    assert "bloon daemon install" in " ".join(result.output.split())


def test_hooks_install_force_does_not_touch_the_watcher(launchctl):
    result = CliRunner().invoke(main, ["hooks", "install", "--force", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["daemon_installed"] is False and data["daemon_loaded"] is False
    assert _mutating(launchctl["calls"]) == []


def test_with_watcher_installs_and_loads(launchctl):
    result = CliRunner().invoke(main, ["hooks", "install", "--with-watcher"])
    assert result.exit_code == 0, result.output
    assert launchctl["plist"].exists()
    assert any(c[1] == "bootstrap" for c in launchctl["calls"])


def test_daemon_install_installs_and_loads(launchctl):
    result = CliRunner().invoke(main, ["daemon", "install"])
    assert result.exit_code == 0, result.output
    assert launchctl["plist"].exists()
    assert any(c[1] == "bootstrap" for c in launchctl["calls"])


def test_install_refuses_to_replace_watcher_loaded_from_another_plist(launchctl):
    launchctl["print"] = (0, LOADED_ELSEWHERE, "")
    result = CliRunner().invoke(main, ["daemon", "install"])
    assert result.exit_code != 0
    assert "/elsewhere/" in result.output
    assert "--force" in result.output
    assert not launchctl["plist"].exists()
    assert _mutating(launchctl["calls"]) == []


def test_hooks_install_with_watcher_also_refuses(launchctl):
    launchctl["print"] = (0, LOADED_ELSEWHERE, "")
    result = CliRunner().invoke(main, ["hooks", "install", "--with-watcher", "--json"])
    assert _mutating(launchctl["calls"]) == []
    assert any("already loaded" in e for e in json.loads(result.output)["errors"])


def test_force_replaces_watcher_loaded_elsewhere(launchctl):
    launchctl["print"] = (0, LOADED_ELSEWHERE, "")
    result = CliRunner().invoke(main, ["daemon", "install", "--force"])
    assert result.exit_code == 0, result.output
    assert launchctl["plist"].exists()
    assert [c[1] for c in _mutating(launchctl["calls"])] == ["bootout", "bootstrap"]


def test_same_plist_loaded_is_not_a_conflict(launchctl):
    launchctl["plist"].parent.mkdir(parents=True)
    launchctl["plist"].write_text("<plist/>")
    launchctl["print"] = (0, LOADED_ELSEWHERE.replace("/elsewhere", str(launchctl["home"])), "")
    result = CliRunner().invoke(main, ["daemon", "install"])
    assert result.exit_code == 0, result.output
    assert "already installed" in result.output
    assert _mutating(launchctl["calls"]) == []
