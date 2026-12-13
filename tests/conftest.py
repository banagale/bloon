"""Shared pytest fixtures for the bloon test suite."""

import os

import pytest


@pytest.fixture(autouse=True)
def _isolate_local_state(monkeypatch, tmp_path):
    """Point the database, config and focus cache at per-test temp storage.

    Without this, a test that sets focus or starts a session would write the
    operator's real database and ``$XDG_STATE_HOME/bloon/focus`` cache.
    """
    monkeypatch.setenv("BLOON_DB_PATH", str(tmp_path / "default.db"))
    monkeypatch.setenv("BLOON_CONFIG_PATH", str(tmp_path / "config.yaml"))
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

    The stub sits first on PATH and blocks calls from both the test process
    and child processes. It records each call to ``launchctl-calls.log``
    beside it and exits nonzero.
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
