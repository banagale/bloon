"""Regression tests for exact internal task-ID search."""

import json
import tempfile
from pathlib import Path

from click.testing import CliRunner

from bloon.cli import main


def _add_task(
    runner: CliRunner,
    title: str,
    project: str,
    *,
    prefix: str | None = None,
    priority: int | None = None,
    description: str | None = None,
    ref: str | None = None,
) -> str:
    args = ["add", title, "-p", project]
    if prefix:
        args.extend(["--prefix", prefix])
    if priority is not None:
        args.extend(["--priority", str(priority)])
    if description:
        args.extend(["--description", description])
    if ref:
        args.extend(["--ref", ref])
    result = runner.invoke(main, args)
    assert result.exit_code == 0, result.output
    for line in result.output.splitlines():
        if line.startswith("Created "):
            return line.split()[1].rstrip(":")
    raise AssertionError(f"Task ID missing from output: {result.output}")


def _search_json(runner: CliRunner, *args: str) -> list[dict]:
    result = runner.invoke(main, ["search", *args, "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def test_exact_id_search_is_case_insensitive_and_ranked_first() -> None:
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}
        task_id = _add_task(runner, "Canonical task", "product", prefix="pd")
        _add_task(
            runner,
            f"Notes mentioning {task_id}",
            "product",
            priority=0,
        )

        results = _search_json(runner, task_id.upper(), "--global")

        assert [task["id"] for task in results] == [task_id, "pd-2"]


def test_exact_id_search_respects_project_scope_and_global_override() -> None:
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}
        task_id = _add_task(runner, "Product task", "product", prefix="pd")
        _add_task(runner, "Orchestrator task", "orchestrator", prefix="or")

        scoped = _search_json(runner, task_id, "-p", "orchestrator")
        global_results = _search_json(runner, task_id, "--global")

        assert scoped == []
        assert [task["id"] for task in global_results] == [task_id]


def test_nonexistent_valid_id_falls_back_to_text_search() -> None:
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}
        _add_task(runner, "Migration notes for pd-999", "product", prefix="pd")

        results = _search_json(runner, "pd-999", "--global")

        assert [task["title"] for task in results] == ["Migration notes for pd-999"]


def test_ordinary_text_and_external_ref_searches_are_unchanged() -> None:
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}
        title_id = _add_task(runner, "Title needle", "product", prefix="pd")
        description_id = _add_task(
            runner,
            "Description task",
            "product",
            description="Description needle",
        )
        comment_id = _add_task(runner, "Comment task", "product")
        ref_id = _add_task(
            runner,
            "External task",
            "product",
            ref="linear:TEAM-123",
        )
        comment = runner.invoke(main, ["comment", comment_id, "Comment needle"])
        assert comment.exit_code == 0, comment.output

        assert [task["id"] for task in _search_json(runner, "Title needle", "--global")] == [
            title_id
        ]
        assert [task["id"] for task in _search_json(runner, "Description needle", "--global")] == [
            description_id
        ]
        assert [task["id"] for task in _search_json(runner, "Comment needle", "--global")] == [
            comment_id
        ]
        assert [
            task["id"] for task in _search_json(runner, "--ref", "linear:TEAM-123", "--global")
        ] == [ref_id]


def test_search_help_distinguishes_internal_ids_from_external_refs() -> None:
    result = CliRunner().invoke(main, ["search", "--help"])

    assert result.exit_code == 0, result.output
    assert "exact internal task ID" in result.output
    assert "Use --ref for external references" in result.output
