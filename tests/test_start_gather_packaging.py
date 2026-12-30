"""The wheel ships start-gather and the resources its bundled skills use."""

import json
import os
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
def test_worktree_helpers_run_in_the_target_root(tmp_path, monkeypatch):
    target = tmp_path / "example-repo"
    target.mkdir()
    caller = tmp_path / "other-repo"
    caller.mkdir()
    monkeypatch.chdir(caller)
    runner = CliRunner()
    args = ["start-gather", str(target), "--worktree"]
    runner.env = {
        "BLOON_WORKTREE_CONTEXT_CMD": """jq -n --arg path "$PWD" '{path: $path}'""",
        "BLOON_WORKTREE_STATUS_CMD": "printf '%s\\nall clean' \"$PWD\"",
    }
    result = runner.invoke(main, args)
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["worktree_context"] == {"path": str(target.resolve())}
    assert data["worktree_status"] == f"{target.resolve()}\nall clean"
    assert data["errors"] == []

    runner.env = {
        "BLOON_WORKTREE_CONTEXT_CMD": None,
        "BLOON_WORKTREE_STATUS_CMD": None,
    }
    result = runner.invoke(main, args)
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["worktree_context"] is None
    assert data["worktree_status"] is None
    assert data["errors"] == []


@pytest.mark.skipif(shutil.which("jq") is None, reason="start-gather.sh needs jq")
def test_worktree_helpers_report_plain_text_and_command_failure(tmp_path, monkeypatch):
    target = tmp_path / "example-repo"
    target.mkdir()
    monkeypatch.chdir(tmp_path)
    runner = CliRunner(
        env={"BLOON_WORKTREE_STATUS_CMD": "pwd", "BLOON_WORKTREE_CONTEXT_CMD": "exit 3"}
    )
    result = runner.invoke(main, ["start-gather", str(target), "--worktree"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["worktree_context"] is None
    # The status helper prints plain text and runs in the target root.
    assert data["worktree_status"].strip() == str(target.resolve())
    assert data["errors"] == [{"field": "worktree_context", "message": "exited with status 3"}]


@pytest.mark.skipif(shutil.which("jq") is None, reason="start-gather.sh needs jq")
@pytest.mark.parametrize(
    ("field", "command"),
    [
        ("context", "printf '%s' '{} {}'"),
        ("context", "printf '%s' '[]'"),
        ("context", "printf '%s' 'null'"),
        ("context", "echo invalid"),
        ("status", """printf '%s' '"partial"'; echo 'status failed' >&2; exit 4"""),
    ],
)
def test_worktree_helper_rejects_invalid_output_or_failure(tmp_path, field, command):
    runner = CliRunner(env={f"BLOON_WORKTREE_{field.upper()}_CMD": command})
    result = runner.invoke(main, ["start-gather", str(tmp_path), "--worktree"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    field = f"worktree_{field}"
    assert data[field] is None
    (error,) = data["errors"]
    assert error["field"] == field
    if "exit 4" in command:
        assert error["message"] == "status failed"


def _stub_bloon(tmp_path, monkeypatch, *, projects="[]", status="{}"):
    stub = tmp_path / "bloon"
    stub.write_text(
        """#!/bin/sh
case "$1" in
    project) printf '%s' "$EXAMPLE_PROJECTS" ;;
    status) printf '%s' "$EXAMPLE_STATUS" ;;
    show) printf '%s' '{"id":"pd-1","project":"product"}' ;;
    *) printf '%s' '[]' ;;
esac
"""
    )
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
    monkeypatch.setenv("EXAMPLE_PROJECTS", projects)
    monkeypatch.setenv("EXAMPLE_STATUS", status)


@pytest.mark.skipif(shutil.which("jq") is None, reason="start-gather.sh needs jq")
@pytest.mark.parametrize("projects", ["[{}]", '[{"name":""}]', '[{"name":1}]', "[null]"])
def test_malformed_project_names_prevent_fallback(tmp_path, monkeypatch, projects):
    _stub_bloon(
        tmp_path,
        monkeypatch,
        projects=projects,
        status='{"current_focus":"pd-1","focus_task":{"project":"product"}}',
    )
    result = CliRunner().invoke(
        main, ["start-gather", str(tmp_path), "--bloon", "--project", "example"]
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["project"] == {
        "requested": "example",
        "used": "example",
        "resolution": "unverified",
    }
    assert data["focus"]["task_id"] == "pd-1"
    assert [error["field"] for error in data["errors"]] == ["project"]


@pytest.mark.skipif(shutil.which("jq") is None, reason="start-gather.sh needs jq")
@pytest.mark.parametrize(
    ("status", "project_args", "fields"),
    [
        ("{}", [], ["focus"]),
        ('{"current_focus":null}', [], ["focus"]),
        (
            '{"focus_task":{"project":"product"}}',
            ["--project", "example"],
            ["focus", "project"],
        ),
    ],
)
def test_focus_status_requires_named_fields(tmp_path, monkeypatch, status, project_args, fields):
    _stub_bloon(tmp_path, monkeypatch, status=status)
    result = CliRunner().invoke(main, ["start-gather", str(tmp_path), "--bloon", *project_args])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["focus"] == {"task_id": None, "task_json": None}
    assert [error["field"] for error in data["errors"]] == fields
    if project_args:
        assert data["project"] == {
            "requested": "example",
            "used": "example",
            "resolution": "unverified",
        }


def test_start_gather_requires_repo_root():
    result = CliRunner().invoke(main, ["start-gather"])
    assert result.exit_code != 0


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv is needed to build the wheel")
def test_built_wheel_contains_skill_resources(tmp_path):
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
        names = set(zf.namelist())
        assert {
            "bloon/scripts/start-gather.sh",
            "bloon/hooks/README.md",
            "bloon/skills/execute/agents/audit-agent.md",
            "bloon/skills/execute/agents/design-agent.md",
            "bloon/skills/execute/agents/impl-agent.md",
            "bloon/skills/execute/agents/research-agent.md",
        } <= names
        # The offline skill routes carry the canonical guides into the package.
        guides = {
            "agent-setup.md",
            "agent-setup-projects.md",
            "agent-setup-skills.md",
            "agent-setup-sync.md",
            "ai-integration.md",
            "cloud-sync.md",
            "commands.md",
            "configuration.md",
            "conflict-reconciliation.md",
            "decompose.md",
            "design-spec.md",
            "edit-safety.md",
            "external-pm-integration.md",
            "focus-continuity.md",
            "project-setup.md",
            "reading-surface.md",
            "task-lifecycle.md",
            "tracker-shadows.md",
            "workflows.md",
            "writing-a-good-task.md",
        }
        assert {name for name in names if name.startswith("bloon/docs/")} == {
            f"bloon/docs/{guide}" for guide in guides
        }
        for guide in sorted(guides):
            assert zf.read(f"bloon/docs/{guide}") == (REPO / "docs" / guide).read_bytes()


def test_start_skill_does_not_use_a_repo_relative_script():
    text = (REPO / "skills" / "start" / "SKILL.md").read_text()
    assert "<bloon-repo>/scripts" not in text
    assert "bloon start-gather" in text
