"""Guard the collection and subprocess boundaries against inherited write targets."""

import os
import shutil
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from tests.conftest import pytest_configure as configure_test_environment

GIT_OVERRIDES = {
    "GIT_DIR": "repository",
    "GIT_WORK_TREE": "worktree",
    "GIT_INDEX_FILE": "index",
    "GIT_COMMON_DIR": "common",
    "GIT_OBJECT_DIRECTORY": "objects",
    "GIT_CONFIG_GLOBAL": "global-config",
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "core.hooksPath",
    "GIT_CONFIG_VALUE_0": "hooks",
}


def test_ci_runs_pytest_with_project_bin_on_path():
    workflow_path = Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml"
    workflow = yaml.safe_load(workflow_path.read_text())
    steps = workflow["jobs"]["build-and-test"]["steps"]
    script = next(step["run"] for step in steps if step.get("name") == "Run test suite")
    assert script.index("uv sync --frozen") < script.index('export PATH="$PWD/.venv/bin:$PATH"')
    assert script.index('export PATH="$PWD/.venv/bin:$PATH"') < script.index("python -m pytest")


def test_ci_reports_a_missing_bloon_binary(monkeypatch):
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("PATH", "")

    with ExitStack() as stack, pytest.raises(pytest.UsageError, match="bloon.*PATH"):
        configure_test_environment(SimpleNamespace(add_cleanup=stack.callback))


def test_collection_sanitizes_inherited_write_targets(monkeypatch, tmp_path):
    inherited_exports = tmp_path / "inherited-exports"
    monkeypatch.setenv("CLAUDE_ENV_FILE", str(inherited_exports))
    for key, value in GIT_OVERRIDES.items():
        monkeypatch.setenv(key, value)

    with ExitStack() as stack:
        configure_test_environment(SimpleNamespace(add_cleanup=stack.callback))

        fixture_root = Path(os.environ["BLOON_DB_PATH"]).parent
        exports = Path(os.environ["CLAUDE_ENV_FILE"])
        assert exports.parent == fixture_root
        assert exports != inherited_exports
        assert not (GIT_OVERRIDES.keys() & os.environ.keys())


def test_integration_environment_sanitizes_subprocess_write_targets(
    integration_env, monkeypatch, tmp_path
):
    inherited_exports = tmp_path / "inherited-exports"
    monkeypatch.setenv("CLAUDE_ENV_FILE", str(inherited_exports))
    for key, value in GIT_OVERRIDES.items():
        monkeypatch.setenv(key, value)

    env = integration_env.process_env
    exports = Path(env["CLAUDE_ENV_FILE"])
    assert exports.parent == integration_env.tmp_path
    assert exports != inherited_exports
    assert not (GIT_OVERRIDES.keys() & env.keys())
    assert shutil.which("bloon", path=env["PATH"]) == str(integration_env.bloon)
    assert Path(env["PATH"].split(os.pathsep)[0]) == tmp_path / "launchctl-stub-bin"
