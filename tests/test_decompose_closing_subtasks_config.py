"""Tests for configurable closing subtasks in `bloon decompose --execute`.

Covers bl-397: project-config.yaml `task.decompose.closing_subtasks[]`
schema with id/title/enabled. Absent config falls back to the hardcoded
defaults; malformed config falls back with a warning to stderr; empty
list is the opt-out path.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import yaml
from click.testing import CliRunner

from bloon.cli import main
from bloon.config import (
    DEFAULT_CLOSING_SUBTASKS,
    get_closing_subtasks,
)


def _write_project_config(tmpdir: Path, payload: dict) -> Path:
    """Write project-config.yaml to tmpdir and return its path."""
    config_path = tmpdir / "project-config.yaml"
    config_path.write_text(yaml.safe_dump(payload))
    return config_path


def _run_decompose_in(tmpdir: Path, runner: CliRunner, args: list[str]):
    """Invoke the CLI with cwd = tmpdir so config discovery runs there."""
    old_cwd = os.getcwd()
    try:
        os.chdir(tmpdir)
        return runner.invoke(main, args)
    finally:
        os.chdir(old_cwd)


# ─────────────────────────────────────────────────────────────────
# Direct unit tests for get_closing_subtasks()
# ─────────────────────────────────────────────────────────────────


class TestGetClosingSubtasks:
    """Unit tests for config.get_closing_subtasks() resolution."""

    def test_no_config_returns_defaults(self):
        """No project-config.yaml: fall back to hardcoded defaults."""
        with tempfile.TemporaryDirectory() as tmpdir:
            result = get_closing_subtasks(Path(tmpdir))
        titles = [r["title"] for r in result]
        assert titles == [entry["title"] for entry in DEFAULT_CLOSING_SUBTASKS]

    def test_config_without_decompose_key_returns_defaults(self):
        """project-config.yaml present but no task.decompose key → defaults."""
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_project_config(Path(tmpdir), {"repo": "x"})
            result = get_closing_subtasks(Path(tmpdir))
        titles = [r["title"] for r in result]
        assert titles == [entry["title"] for entry in DEFAULT_CLOSING_SUBTASKS]

    def test_both_defaults_enabled(self):
        """Both canonical entries enabled → two subtasks produced in order."""
        payload = {
            "task": {
                "decompose": {
                    "closing_subtasks": [
                        {
                            "id": "review",
                            "title": "Review: external review",
                            "enabled": True,
                        },
                        {
                            "id": "documentation",
                            "title": "Documentation: check docs",
                            "enabled": True,
                        },
                    ]
                }
            }
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_project_config(Path(tmpdir), payload)
            result = get_closing_subtasks(Path(tmpdir))
        assert [r["title"] for r in result] == [
            "Review: external review",
            "Documentation: check docs",
        ]
        assert [r["id"] for r in result] == ["review", "documentation"]

    def test_one_disabled(self):
        """Disabled entries are filtered out; ordering of survivors preserved."""
        payload = {
            "task": {
                "decompose": {
                    "closing_subtasks": [
                        {
                            "id": "review",
                            "title": "Review: R",
                            "enabled": True,
                        },
                        {
                            "id": "documentation",
                            "title": "Documentation: D",
                            "enabled": False,
                        },
                    ]
                }
            }
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_project_config(Path(tmpdir), payload)
            result = get_closing_subtasks(Path(tmpdir))
        assert [r["title"] for r in result] == ["Review: R"]

    def test_all_disabled(self):
        """All entries disabled → zero closing subtasks."""
        payload = {
            "task": {
                "decompose": {
                    "closing_subtasks": [
                        {"id": "review", "title": "R", "enabled": False},
                        {"id": "documentation", "title": "D", "enabled": False},
                    ]
                }
            }
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_project_config(Path(tmpdir), payload)
            result = get_closing_subtasks(Path(tmpdir))
        assert result == []

    def test_empty_list_is_opt_out(self):
        """Empty `closing_subtasks: []` is the opt-out path."""
        payload = {"task": {"decompose": {"closing_subtasks": []}}}
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_project_config(Path(tmpdir), payload)
            result = get_closing_subtasks(Path(tmpdir))
        assert result == []

    def test_custom_third_entry(self):
        """Three enabled entries → three subtasks in config order."""
        payload = {
            "task": {
                "decompose": {
                    "closing_subtasks": [
                        {"id": "review", "title": "Review: R", "enabled": True},
                        {
                            "id": "documentation",
                            "title": "Documentation: D",
                            "enabled": True,
                        },
                        {
                            "id": "qa",
                            "title": "QA: run smoke tests",
                            "enabled": True,
                        },
                    ]
                }
            }
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_project_config(Path(tmpdir), payload)
            result = get_closing_subtasks(Path(tmpdir))
        assert [r["title"] for r in result] == [
            "Review: R",
            "Documentation: D",
            "QA: run smoke tests",
        ]

    def test_malformed_yaml_falls_back_with_warning(self, capsys):
        """Malformed YAML: defaults + warning to stderr mentioning path."""
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "project-config.yaml"
            config_path.write_text("task: {decompose: [unclosed\n")
            result = get_closing_subtasks(Path(tmpdir))
        titles = [r["title"] for r in result]
        assert titles == [entry["title"] for entry in DEFAULT_CLOSING_SUBTASKS]
        err = capsys.readouterr().err
        assert "project-config.yaml" in err
        assert "warning" in err.lower()

    def test_non_string_title_entry_skipped(self, capsys):
        """Entry with non-string title is skipped; others survive."""
        payload = {
            "task": {
                "decompose": {
                    "closing_subtasks": [
                        {"id": "review", "title": "Review: R", "enabled": True},
                        {"id": "broken", "title": 123, "enabled": True},
                        {
                            "id": "documentation",
                            "title": "Documentation: D",
                            "enabled": True,
                        },
                    ]
                }
            }
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_project_config(Path(tmpdir), payload)
            result = get_closing_subtasks(Path(tmpdir))
        assert [r["title"] for r in result] == [
            "Review: R",
            "Documentation: D",
        ]
        err = capsys.readouterr().err
        assert "broken" in err

    def test_enabled_omitted_treated_as_true(self):
        """Entry with `enabled` omitted is treated as enabled."""
        payload = {
            "task": {
                "decompose": {
                    "closing_subtasks": [
                        {"id": "review", "title": "Review: R"},
                    ]
                }
            }
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_project_config(Path(tmpdir), payload)
            result = get_closing_subtasks(Path(tmpdir))
        assert [r["title"] for r in result] == ["Review: R"]

    def test_non_list_closing_subtasks_falls_back_with_warning(self, capsys):
        """Non-list value at the key: fall back to defaults + warning."""
        payload = {"task": {"decompose": {"closing_subtasks": "oops"}}}
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_project_config(Path(tmpdir), payload)
            result = get_closing_subtasks(Path(tmpdir))
        titles = [r["title"] for r in result]
        assert titles == [entry["title"] for entry in DEFAULT_CLOSING_SUBTASKS]
        err = capsys.readouterr().err
        assert "not a list" in err

    def test_non_mapping_entry_skipped(self, capsys):
        """Non-dict list entries are skipped with a warning; survivors used."""
        payload = {
            "task": {
                "decompose": {
                    "closing_subtasks": [
                        "not-a-mapping",
                        {"id": "review", "title": "Review: R", "enabled": True},
                    ]
                }
            }
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_project_config(Path(tmpdir), payload)
            result = get_closing_subtasks(Path(tmpdir))
        assert [r["title"] for r in result] == ["Review: R"]
        err = capsys.readouterr().err
        assert "not a mapping" in err


# ─────────────────────────────────────────────────────────────────
# End-to-end: `bloon decompose --execute` honors config
# ─────────────────────────────────────────────────────────────────


class TestDecomposeUsesClosingConfig:
    """End-to-end tests that run `bloon decompose --execute` with a
    project-config.yaml in cwd and assert on created subtasks."""

    def _prepare(self, tmpdir: Path) -> CliRunner:
        """Create a runner + bloon DB + seed project/parent task."""
        runner = CliRunner()
        db_path = tmpdir / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert (
            runner.invoke(
                main,
                ["project", "add", "proj", "--prefix", "pr"],
                env=runner.env,
            ).exit_code
            == 0
        )
        assert (
            runner.invoke(
                main,
                [
                    "add",
                    "Parent task",
                    "-p",
                    "proj",
                    "--done-when",
                    "- Tests pass\n- Docs updated",
                ],
                env=runner.env,
            ).exit_code
            == 0
        )
        return runner

    def test_empty_list_produces_zero_closing_subtasks(self):
        """closing_subtasks: [] → only the parsed done_when items become subtasks."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            runner = self._prepare(tmpdir)
            _write_project_config(
                tmpdir,
                {"task": {"decompose": {"closing_subtasks": []}}},
            )

            result = _run_decompose_in(
                tmpdir,
                runner,
                ["decompose", "pr-1", "--per-item", "--execute", "--json"],
            )
            assert result.exit_code == 0, result.output
            data = json.loads(result.stdout)
            # Only the 2 done_when items, no closing subtasks.
            assert len(data["created"]) == 2

    def test_custom_third_title_produces_three_closing_subtasks(self):
        """Three enabled entries → 2 done_when items + 3 closing = 5 subtasks."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            runner = self._prepare(tmpdir)
            _write_project_config(
                tmpdir,
                {
                    "task": {
                        "decompose": {
                            "closing_subtasks": [
                                {
                                    "id": "review",
                                    "title": "Review: R",
                                    "enabled": True,
                                },
                                {
                                    "id": "documentation",
                                    "title": "Documentation: D",
                                    "enabled": True,
                                },
                                {
                                    "id": "qa",
                                    "title": "QA: smoke tests",
                                    "enabled": True,
                                },
                            ]
                        }
                    }
                },
            )

            result = _run_decompose_in(
                tmpdir,
                runner,
                ["decompose", "pr-1", "--per-item", "--execute", "--json"],
            )
            assert result.exit_code == 0, result.output
            data = json.loads(result.stdout)
            assert len(data["created"]) == 5  # 2 done_when + 3 closing

            list_result = runner.invoke(
                main,
                [
                    "list",
                    "-p",
                    "proj",
                    "--parent",
                    "pr-1",
                    "--json",
                ],
                env=runner.env,
            )
            assert list_result.exit_code == 0
            children = json.loads(list_result.output)
            titles = {c["title"] for c in children}
            assert "Review: R" in titles
            assert "Documentation: D" in titles
            assert "QA: smoke tests" in titles

    def test_one_disabled_produces_only_enabled(self):
        """One default entry disabled → 2 done_when + 1 closing = 3 subtasks."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            runner = self._prepare(tmpdir)
            _write_project_config(
                tmpdir,
                {
                    "task": {
                        "decompose": {
                            "closing_subtasks": [
                                {
                                    "id": "review",
                                    "title": "Review: R",
                                    "enabled": True,
                                },
                                {
                                    "id": "documentation",
                                    "title": "Documentation: D",
                                    "enabled": False,
                                },
                            ]
                        }
                    }
                },
            )

            result = _run_decompose_in(
                tmpdir,
                runner,
                ["decompose", "pr-1", "--per-item", "--execute", "--json"],
            )
            assert result.exit_code == 0, result.output
            data = json.loads(result.stdout)
            assert len(data["created"]) == 3  # 2 done_when + 1 closing

            list_result = runner.invoke(
                main,
                [
                    "list",
                    "-p",
                    "proj",
                    "--parent",
                    "pr-1",
                    "--json",
                ],
                env=runner.env,
            )
            children = json.loads(list_result.output)
            titles = {c["title"] for c in children}
            assert "Review: R" in titles
            assert "Documentation: D" not in titles

    def test_no_config_falls_back_to_defaults(self):
        """No project-config.yaml in cwd → current hardcoded behavior."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            runner = self._prepare(tmpdir)
            # Deliberately no project-config.yaml written.

            result = _run_decompose_in(
                tmpdir,
                runner,
                ["decompose", "pr-1", "--per-item", "--execute", "--json"],
            )
            assert result.exit_code == 0, result.output
            data = json.loads(result.stdout)
            # 2 done_when items + 2 default closing subtasks.
            assert len(data["created"]) == 4

            list_result = runner.invoke(
                main,
                [
                    "list",
                    "-p",
                    "proj",
                    "--parent",
                    "pr-1",
                    "--json",
                ],
                env=runner.env,
            )
            children = json.loads(list_result.output)
            titles = [c["title"] for c in children]
            assert any(t.startswith("Review:") for t in titles)
            assert any(t.startswith("Documentation:") for t in titles)

    def test_malformed_yaml_falls_back_to_defaults(self):
        """Malformed YAML → falls back to defaults (doesn't crash)."""
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            runner = self._prepare(tmpdir)
            (tmpdir / "project-config.yaml").write_text("task: {decompose: [unclosed\n")

            result = _run_decompose_in(
                tmpdir,
                runner,
                ["decompose", "pr-1", "--per-item", "--execute", "--json"],
            )
            assert result.exit_code == 0, result.output
            data = json.loads(result.stdout)
            # Falls back to defaults: 2 done_when + 2 closing.
            assert len(data["created"]) == 4
