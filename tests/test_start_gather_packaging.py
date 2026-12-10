"""start-gather.sh ships in the package and /start resolves it from there."""

import json
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.cli.gather import gather_script_path

REPO = Path(__file__).resolve().parents[1]


def test_script_is_inside_the_package():
    path = Path(gather_script_path())
    assert path.is_file()
    assert "bloon" in path.parts and path.name == "start-gather.sh"


@pytest.mark.skipif(shutil.which("jq") is None, reason="start-gather.sh needs jq")
def test_start_gather_command_prints_json(tmp_path):
    runner = CliRunner()
    runner.env = {"BLOON_DB_PATH": str(tmp_path / "test.db")}
    result = runner.invoke(main, ["start-gather", str(tmp_path / "example-repo")])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert {"queue", "focus", "suggestions", "continuation_docs"} <= set(data)


@pytest.mark.skipif(shutil.which("jq") is None, reason="start-gather.sh needs jq")
def test_worktree_helpers_come_from_environment(tmp_path):
    runner = CliRunner()
    args = ["start-gather", str(tmp_path / "example-repo"), "--worktree"]
    runner.env = {
        "BLOON_DB_PATH": str(tmp_path / "test.db"),
        "BLOON_WORKTREE_CONTEXT_CMD": 'printf \'{"name": "example-wt"}\'',
        "BLOON_WORKTREE_STATUS_CMD": "echo all clean",
    }
    data = json.loads(runner.invoke(main, args).output)
    assert data["worktree_context"] == {"name": "example-wt"}
    assert data["worktree_status"].strip() == "all clean"

    runner.env = {
        "BLOON_DB_PATH": str(tmp_path / "test.db"),
        "BLOON_WORKTREE_CONTEXT_CMD": None,
        "BLOON_WORKTREE_STATUS_CMD": None,
    }
    data = json.loads(runner.invoke(main, args).output)
    assert data["worktree_context"] is None
    assert data["worktree_status"] is None


def test_start_gather_requires_repo_root():
    result = CliRunner().invoke(main, ["start-gather"])
    assert result.exit_code != 0


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv is needed to build the wheel")
def test_built_wheel_contains_the_script(tmp_path):
    out = tmp_path / "dist"
    proc = subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(out), str(REPO)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    wheels = list(out.glob("*.whl"))
    assert len(wheels) == 1
    with zipfile.ZipFile(wheels[0]) as zf:
        assert "bloon/scripts/start-gather.sh" in zf.namelist()


def test_start_skill_does_not_use_a_repo_relative_script():
    text = (REPO / "skills" / "start" / "SKILL.md").read_text()
    assert "<bloon-repo>/scripts" not in text
    assert "bloon start-gather" in text
