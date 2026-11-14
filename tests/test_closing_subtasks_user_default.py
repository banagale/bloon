"""User-level closing_subtasks default in the bloon user config."""

import os
from pathlib import Path

import yaml

from bloon.config import DEFAULT_CLOSING_SUBTASKS, get_closing_subtasks


def _write_user_config(entries) -> None:
    path = Path(os.environ["BLOON_CONFIG_PATH"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"task": {"decompose": {"closing_subtasks": entries}}}))


def test_builtin_default_without_user_config(tmp_path):
    titles = [e["title"] for e in get_closing_subtasks(tmp_path)]
    assert titles == [e["title"] for e in DEFAULT_CLOSING_SUBTASKS if e.get("enabled", True)]


def test_user_config_replaces_builtin_default(tmp_path):
    _write_user_config([{"id": "review", "title": "Review: example reviewer"}])
    assert get_closing_subtasks(tmp_path) == [{"id": "review", "title": "Review: example reviewer"}]


def test_project_config_wins_over_user_config(tmp_path):
    _write_user_config([{"id": "review", "title": "Review: example reviewer"}])
    (tmp_path / "project-config.yaml").write_text(
        yaml.safe_dump(
            {"task": {"decompose": {"closing_subtasks": [{"id": "qa", "title": "QA: example"}]}}}
        )
    )
    assert get_closing_subtasks(tmp_path) == [{"id": "qa", "title": "QA: example"}]


def test_empty_user_list_opts_out(tmp_path):
    _write_user_config([])
    assert get_closing_subtasks(tmp_path) == []


def test_invalid_user_list_falls_back_to_builtin(tmp_path, capsys):
    path = Path(os.environ["BLOON_CONFIG_PATH"])
    path.write_text(yaml.safe_dump({"task": {"decompose": {"closing_subtasks": "nope"}}}))
    titles = [e["title"] for e in get_closing_subtasks(tmp_path)]
    assert titles == [e["title"] for e in DEFAULT_CLOSING_SUBTASKS if e.get("enabled", True)]
    assert "not a list" in capsys.readouterr().err
