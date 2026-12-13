"""Shared pytest fixtures for the bloon test suite."""

import os
import shutil
import tempfile
from pathlib import Path

import pytest


def _isolate_environment(monkeypatch, root):
    home = root / ".test-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("BLOON_DB_PATH", str(root / "default.db"))
    monkeypatch.setenv("BLOON_CONFIG_PATH", str(root / "config.yaml"))
    monkeypatch.setenv("BLOON_LOG_PATH", str(root / "errors.log"))
    monkeypatch.setenv("CLAUDE_ENV_FILE", str(root / "claude-env"))
    for name in os.environ.copy():
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    for directory in ("CONFIG", "STATE", "DATA", "CACHE"):
        monkeypatch.setenv(f"XDG_{directory}_HOME", str(root / directory.lower()))
    monkeypatch.setenv("BLOON_AUTO_SYNC", "0")
    monkeypatch.delenv("BLOON_SUPPRESS_CLOUD_WARN", raising=False)

    # Refuse to act in either the test process or its subprocesses.
    fake_bin = root / "launchctl-stub-bin"
    fake_bin.mkdir()
    stub = fake_bin / "launchctl"
    stub.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$*" >> "${0%/*}/launchctl-calls.log"\n'
        'echo "launchctl is blocked in the test suite" >&2\n'
        "exit 1\n"
    )
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake_bin), prepend=os.pathsep)


def pytest_configure(config):
    """Isolate paths before test modules are imported during collection."""
    directory = tempfile.TemporaryDirectory(prefix="test-collection-")
    config.add_cleanup(directory.cleanup)
    monkeypatch = pytest.MonkeyPatch()
    config.add_cleanup(monkeypatch.undo)
    _isolate_environment(monkeypatch, Path(directory.name))
    if os.environ.get("CI") and shutil.which("bloon") is None:
        raise pytest.UsageError("CI requires the project bloon executable on PATH")


@pytest.fixture(autouse=True)
def _isolate_local_state(monkeypatch, tmp_path):
    """Give each test fresh paths, including the cloud path resolved at import."""
    _isolate_environment(monkeypatch, tmp_path)

    from bloon.cli import cloud

    monkeypatch.setattr(cloud, "CLOUD_CONFIG_PATH", Path.home() / ".config/bloon/cloud.json")
