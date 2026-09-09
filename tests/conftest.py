"""Shared pytest fixtures for the bloon test suite."""

import pytest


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
