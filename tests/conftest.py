"""Shared pytest fixtures for the bloon test suite."""

import os

import pytest


@pytest.fixture(autouse=True)
def _isolate_session_state(monkeypatch, tmp_path):
    """Redirect the session-state directory into a per-test temp dir.

    ``common.get_session_state_dir()`` otherwise resolves to the operator's real
    ``~/.bloon``. Any test that starts/ends a session, sets focus, or updates
    session state would then write ``~/.bloon/session-state.json`` on the real
    machine. ``BLOON_STATE_DIR`` points that path at throwaway storage so the
    full suite never touches real state.
    """
    monkeypatch.setenv("BLOON_DB_PATH", str(tmp_path / "default.db"))
    monkeypatch.setenv("BLOON_CONFIG_PATH", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("BLOON_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    monkeypatch.setenv("BLOON_AUTO_SYNC", "0")


@pytest.fixture(autouse=True)
def _suppress_cloud_warning(monkeypatch):
    """Silence the cloud-not-installed warning for every test.

    ``main.py`` prints a warning to stderr on any machine that has
    ``~/.config/bloon/cloud.json`` but no ``valt`` installed. Under
    ``CliRunner`` that warning contaminates captured output and breaks
    assertions in hundreds of tests. Suppress it globally for the suite.
    """
    monkeypatch.setenv("BLOON_SUPPRESS_CLOUD_WARN", "1")


@pytest.fixture(autouse=True)
def _block_real_launchctl(monkeypatch, tmp_path):
    """Shadow ``launchctl`` on PATH with a stub that refuses to act.

    ``bloon hooks install`` (global scope) and ``install_artifact_daemon`` run
    ``launchctl unload``/``load`` on darwin. The plist they pass carries the
    real ``com.bloon.artifact-watcher`` label, so even a plist written under a
    temp HOME would unload the operator's live watcher and load a job pointing
    at throwaway paths. The stub sits first on PATH, which covers both
    in-process ``subprocess.run(["launchctl", ...])`` calls and child
    ``bloon`` processes that inherit the environment. It records each call to
    ``launchctl-calls.log`` beside it and exits non-zero.
    """
    fake_bin = tmp_path / "launchctl-stub-bin"
    fake_bin.mkdir()
    stub = fake_bin / "launchctl"
    log = fake_bin / "launchctl-calls.log"
    stub.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> "{log}"\n'
        'echo "launchctl is blocked in the bloon test suite" >&2\n'
        "exit 1\n"
    )
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")
