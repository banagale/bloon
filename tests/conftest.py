"""Shared pytest fixtures for the bloon test suite."""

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
