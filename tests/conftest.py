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
def _hermetic_machine_offset(monkeypatch):
    """Pin the per-machine friendly-ID offset to 0 for every test.

    ``config.get_machine_offset()`` otherwise reads the real
    ``~/.config/bloon/config.yaml``. On a fleet machine (for example the server
    CI runner, which carries ``sync.machine_offset: 1000000``) that would shift
    every allocated test id into a high band and break id assertions. Tests that
    exercise disjoint-band behaviour override this with
    ``monkeypatch.setenv("BLOON_MACHINE_OFFSET", ...)``.
    """
    monkeypatch.setenv("BLOON_MACHINE_OFFSET", "0")
