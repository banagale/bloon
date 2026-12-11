"""Exercise the read-only workflow settings command against isolated config files."""

import json
import os
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from bloon.cli import main


def _write_config(path: Path, **fields: object) -> None:
    path.write_text(yaml.safe_dump({"task": {"execute": fields}}))


def test_execute_settings_defaults_without_database(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)

    def unexpected_sync(command: str) -> None:
        pytest.fail(f"{command} triggered automatic sync")

    monkeypatch.setattr("bloon.cli.cloud.auto_sync_before", unexpected_sync)
    monkeypatch.setattr("bloon.cli.cloud.auto_sync_after", unexpected_sync)
    runner = CliRunner()

    result = runner.invoke(main, ["execute-settings", "--json"])
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert json.loads(result.stdout) == {
        "design": {"model": "opus", "source": "default"},
        "implementation": {"model": "opus", "source": "default"},
        "review": {"workflow": "built-in", "source": "default", "closing_titles": []},
        "landing": {"workflow": "merge", "source": "default"},
        "large_changeset_threshold_lines": {"value": 1500, "source": "default"},
    }

    result = runner.invoke(main, ["execute-settings"])
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [
        "design: model opus (default)",
        "implementation: model opus (default)",
        "review: built-in (default)",
        "landing: merge (default)",
        "large_changeset_threshold_lines: 1500 (default)",
    ]
    assert not Path(os.environ["BLOON_DB_PATH"]).exists()
    assert not Path(os.environ["BLOON_CONFIG_PATH"]).exists()


def test_execute_settings_resolves_project_and_user_per_workflow(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _write_config(
        Path(os.environ["BLOON_CONFIG_PATH"]),
        design={"workflow": "example-design"},
        implementation={"model": "example-model"},
        review={"workflow": ["/example-prepare", "/example-review"]},
        landing={"workflow": "docs/landing.md"},
    )
    worktree = tmp_path / "worktree"
    nested = worktree / "src"
    nested.mkdir(parents=True)
    project_config = worktree / "project-config.yaml"
    project_config.write_text(
        """task:
  execute:
    implementation:
      workflow: docs/implementation.md
  review:
    large_changeset_threshold_lines: 0
"""
    )
    monkeypatch.chdir(nested)

    result = CliRunner().invoke(main, ["execute-settings", "--json"])
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert json.loads(result.stdout) == {
        "design": {"workflow": "example-design", "source": "user"},
        "implementation": {"workflow": "docs/implementation.md", "source": "project"},
        "review": {
            "workflow": ["/example-prepare", "/example-review"],
            "source": "user",
        },
        "landing": {"workflow": "docs/landing.md", "source": "user"},
        "large_changeset_threshold_lines": {"value": 0, "source": "project"},
    }


def test_execute_settings_project_design_takes_precedence_over_user(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _write_config(Path(os.environ["BLOON_CONFIG_PATH"]), design={"workflow": "example-design"})
    _write_config(tmp_path / "project-config.yaml", design={"model": " example-model "})
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    result = runner.invoke(main, ["execute-settings", "--json"])
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    settings = json.loads(result.stdout)
    assert settings["design"] == {"model": "example-model", "source": "project"}
    assert settings["implementation"] == {"model": "opus", "source": "default"}

    result = runner.invoke(main, ["execute-settings"])
    assert result.exit_code == 0, result.output
    assert "design: model example-model (project)" in result.stdout.splitlines()

    _write_config(tmp_path / "project-config.yaml", design={"workflow": "docs/design.md"})
    result = runner.invoke(main, ["execute-settings"])
    assert result.exit_code == 0, result.output
    assert "design: docs/design.md (project)" in result.stdout.splitlines()


def test_execute_settings_design_inherits_user_when_project_sets_other_fields(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    user_config = tmp_path / "user" / "settings.yaml"
    user_config.parent.mkdir()
    _write_config(user_config, design={"model": "example-model"})
    monkeypatch.setenv("BLOON_CONFIG_PATH", str(user_config))
    _write_config(
        tmp_path / "project-config.yaml",
        implementation={"workflow": "/example-implement"},
        review={"workflow": "/example-review"},
        landing={"workflow": "/example-land"},
    )
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    result = runner.invoke(main, ["execute-settings", "--json"])
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    settings = json.loads(result.stdout)
    assert settings["design"] == {"model": "example-model", "source": "user"}
    for field in ("implementation", "review", "landing"):
        assert settings[field]["source"] == "project"

    result = runner.invoke(main, ["execute-settings"])
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[0] == "design: model example-model (user)"


def test_execute_settings_design_defaults_when_unset_at_both_levels(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _write_config(Path(os.environ["BLOON_CONFIG_PATH"]), implementation={"model": "example-model"})
    _write_config(tmp_path / "project-config.yaml", landing={"workflow": "/example-land"})
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(main, ["execute-settings", "--json"])
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    settings = json.loads(result.stdout)
    assert settings["design"] == {"model": "opus", "source": "default"}
    assert settings["implementation"] == {"model": "example-model", "source": "user"}
    assert settings["landing"] == {"workflow": "/example-land", "source": "project"}


@pytest.mark.parametrize(
    ("field", "value", "default"),
    [
        ("design", {"model": "two words"}, {"model": "opus"}),
        ("design", {"model": " "}, {"model": "opus"}),
        ("design", {"model": 3}, {"model": "opus"}),
        ("design", {"model": "alias", "workflow": "example-design"}, {"model": "opus"}),
        ("design", {"workflow": ["/example-a", "/example-b"]}, {"model": "opus"}),
        ("design", {"skill": "example-design"}, {"model": "opus"}),
        ("design", "example-design", {"model": "opus"}),
        ("design", None, {"model": "opus"}),
        ("implementation", {"model": "two words"}, {"model": "opus"}),
        ("implementation", {"model": "alias", "workflow": "/example"}, {"model": "opus"}),
        ("review", {"workflow": []}, {"workflow": "built-in"}),
        ("review", {"workflow": ["/example", False]}, {"workflow": "built-in"}),
        ("review", {"workflow": ["built-in", "/example"]}, {"workflow": "built-in"}),
        ("landing", {"workflow": " "}, {"workflow": "merge"}),
        ("landing", {"model": "alias"}, {"workflow": "merge"}),
        ("landing", None, {"workflow": "merge"}),
    ],
)
def test_execute_settings_invalid_field_warns_and_uses_default(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    field: str,
    value: object,
    default: dict[str, str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_config(
        Path(os.environ["BLOON_CONFIG_PATH"]),
        design={"workflow": "example-design"},
        implementation={"model": "example-model"},
        review={"workflow": "/example-review"},
        landing={"workflow": "/example-land"},
    )
    _write_config(tmp_path / "project-config.yaml", **{field: value})

    result = CliRunner().invoke(main, ["execute-settings", "--json"])
    assert result.exit_code == 0, result.output
    assert f"invalid task.execute.{field}" in result.stderr
    settings = json.loads(result.stdout)
    assert settings[field].pop("source") == "default"
    settings[field].pop("closing_titles", None)
    assert settings[field] == default
    for other in {"design", "implementation", "review", "landing"} - {field}:
        assert settings[other]["source"] == "user"


@pytest.mark.parametrize("config", ["task: [", "task: {execute: false}"])
def test_execute_settings_malformed_config_warns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, config: str
) -> None:
    monkeypatch.chdir(tmp_path)
    Path(os.environ["BLOON_CONFIG_PATH"]).write_text(config)
    result = CliRunner().invoke(main, ["execute-settings", "--json"])
    assert result.exit_code == 0, result.output
    assert "warning:" in result.stderr
    assert json.loads(result.stdout)["review"]["workflow"] == "built-in"


def test_execute_settings_reports_legacy_review_titles_from_effective_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    title = "Review: /example-prepare then /example-review"
    user_config = Path(os.environ["BLOON_CONFIG_PATH"])
    user_config.write_text(
        yaml.safe_dump(
            {
                "task": {
                    "decompose": {
                        "closing_subtasks": [
                            {"id": "review", "title": title},
                            {"id": "docs", "title": "Documentation: /example-docs"},
                            {"id": "review", "title": "Review: /disabled", "enabled": False},
                        ]
                    }
                }
            }
        )
    )
    runner = CliRunner()
    result = runner.invoke(main, ["execute-settings", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["review"] == {
        "source": "default",
        "workflow": "built-in",
        "closing_titles": [title],
    }

    project_config = tmp_path / "project-config.yaml"
    _write_config(project_config, review={"workflow": "built-in"})
    result = runner.invoke(main, ["execute-settings", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["review"] == {"source": "project", "workflow": "built-in"}

    project_config.write_text("task: {decompose: {closing_subtasks: []}}")
    result = runner.invoke(main, ["execute-settings", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["review"]["closing_titles"] == []
