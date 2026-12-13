"""Regression tests for `decompose --refresh` matching and the parent-done hint."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from click.testing import CliRunner

from bloon.cli import main

CRITERIA = "- Alpha step\n- Beta step\n- Gamma step"


def _setup(tmpdir: str) -> tuple[CliRunner, Path]:
    runner = CliRunner()
    runner.env = {
        "BLOON_DB_PATH": str(Path(tmpdir) / "test.db"),
        "BLOON_AUTO_SYNC": "0",
    }
    work = Path(tmpdir) / "work"
    work.mkdir()
    (work / "project-config.yaml").write_text(
        "repo: example\ntask:\n  decompose:\n    closing_subtasks: []\n"
    )
    return runner, work


def _run(runner, work, *args):
    old = os.getcwd()
    try:
        os.chdir(work)
        return runner.invoke(main, list(args))
    finally:
        os.chdir(old)


def _children(runner, work, parent):
    result = _run(runner, work, "subtasks", parent, "--json")
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def _make_parent(runner, work) -> None:
    r = _run(runner, work, "add", "Parent task", "-p", "demo", "--prefix", "dm")
    assert r.exit_code == 0, r.output
    r = _run(runner, work, "edit", "dm-1", "--done-when", CRITERIA)
    assert r.exit_code == 0, r.output
    r = _run(runner, work, "decompose", "dm-1", "--per-item", "--execute")
    assert r.exit_code == 0, r.output


def test_refresh_creates_only_new_items_when_all_children_done():
    with tempfile.TemporaryDirectory() as tmpdir:
        runner, work = _setup(tmpdir)
        _make_parent(runner, work)
        for tid in ("dm-2", "dm-3", "dm-4"):
            assert _run(runner, work, "done", tid).exit_code == 0
        _run(runner, work, "edit", "dm-1", "--done-when", CRITERIA + "\n- Delta step")

        preview = _run(runner, work, "decompose", "dm-1", "--per-item", "--refresh", "--json")
        data = json.loads(preview.output)
        assert [i["new"] for i in data["items"]] == [False, False, False, True]
        assert data["preserved"] == ["dm-2", "dm-3", "dm-4"]
        assert data["will_create"] == ["dm-5"]

        result = _run(
            runner, work, "decompose", "dm-1", "--per-item", "--refresh", "--execute", "--json"
        )
        assert result.exit_code == 0, result.output
        applied = json.loads(result.output)
        assert applied["created"] == data["will_create"]
        assert applied["preserved"] == data["preserved"]

        titles = [c["title"] for c in _children(runner, work, "dm-1")]
        assert sorted(titles) == ["Alpha step", "Beta step", "Delta step", "Gamma step"]


def test_refresh_preserves_existing_subtrees_and_reports_same_ids():
    with tempfile.TemporaryDirectory() as tmpdir:
        runner, work = _setup(tmpdir)
        _make_parent(runner, work)
        for title in ("Manual step", "  BETA   STEP  ", "Archived step", "Closed step"):
            result = _run(runner, work, "add", title, "-p", "demo", "--parent", "dm-1")
            assert result.exit_code == 0, result.output
        for task_id, status in (
            ("dm-2", "done"),
            ("dm-4", "in_progress"),
            ("dm-7", "archived"),
            ("dm-8", "closed"),
        ):
            result = _run(runner, work, "edit", task_id, "--status", status)
            assert result.exit_code == 0, result.output
        result = _run(runner, work, "add", "Nested step", "-p", "demo", "--parent", "dm-4")
        assert result.exit_code == 0, result.output
        result = _run(runner, work, "edit", "dm-1", "--done-when", "- beta   step\n- Omega step")
        assert result.exit_code == 0, result.output

        before = {child["id"]: child for child in _children(runner, work, "dm-1")}
        descendants = _children(runner, work, "dm-4")
        args = ("decompose", "dm-1", "--per-item", "--refresh")
        result = _run(runner, work, *args, "--json")
        assert result.exit_code == 0, result.output
        preview = json.loads(result.output)
        assert preview["items"][0]["existing"] == "dm-3"
        assert set(preview["preserved"]) == set(before)
        assert preview["will_create"] == ["dm-10"]
        assert "will_delete" not in preview
        assert before == {child["id"]: child for child in _children(runner, work, "dm-1")}

        human = _run(runner, work, *args)
        assert human.exit_code == 0, human.output
        assert "Preserved 7 subtask(s)" in human.output
        assert "(dm-10 planned)" in human.output

        result = _run(runner, work, *args, "--execute", "--json")
        assert result.exit_code == 0, result.output
        applied = json.loads(result.output)
        assert applied["preserved"] == preview["preserved"]
        assert applied["created"] == preview["will_create"]
        after = {child["id"]: child for child in _children(runner, work, "dm-1")}
        assert after.pop("dm-10")["title"] == "Omega step"
        assert after == before
        assert _children(runner, work, "dm-4") == descendants

        result = _run(runner, work, *args, "--execute", "--json")
        assert result.exit_code == 0, result.output
        assert json.loads(result.output)["created"] == []


def test_refresh_previews_ids_for_missing_closing_subtasks():
    with tempfile.TemporaryDirectory() as tmpdir:
        runner, work = _setup(tmpdir)
        _make_parent(runner, work)
        (work / "project-config.yaml").write_text("repo: example\n")
        args = ("decompose", "dm-1", "--per-item", "--refresh", "--json")

        result = _run(runner, work, *args)
        assert result.exit_code == 0, result.output
        preview = json.loads(result.output)
        assert preview["preserved"] == ["dm-2", "dm-3", "dm-4"]
        assert preview["will_create"] == ["dm-5", "dm-6"]

        result = _run(runner, work, *args, "--execute")
        assert result.exit_code == 0, result.output
        applied = json.loads(result.output)
        assert applied["preserved"] == preview["preserved"]
        assert applied["created"] == preview["will_create"]
        children = {child["id"]: child["title"] for child in _children(runner, work, "dm-1")}
        assert [children[task_id] for task_id in applied["created"]] == preview["closing_subtasks"]


def test_refresh_does_not_duplicate_closing_titles_without_a_colon():
    with tempfile.TemporaryDirectory() as tmpdir:
        runner, work = _setup(tmpdir)
        (work / "project-config.yaml").write_text(
            "repo: example\ntask:\n  decompose:\n    closing_subtasks:\n"
            "      - id: review\n        title: Review\n"
        )
        _make_parent(runner, work)
        args = ("decompose", "dm-1", "--per-item", "--refresh", "--execute", "--json")

        for _ in range(2):
            result = _run(runner, work, *args)
            assert result.exit_code == 0, result.output
            assert json.loads(result.output)["closing_subtasks"] == []
        (review,) = [c["id"] for c in _children(runner, work, "dm-1") if c["title"] == "Review"]

        # Matching is on the normalized title, so spacing and case do not matter.
        assert _run(runner, work, "edit", review, "--title", "  review ").exit_code == 0
        result = _run(runner, work, *args)
        assert json.loads(result.output)["closing_subtasks"] == []


def test_done_hints_when_last_child_completes():
    with tempfile.TemporaryDirectory() as tmpdir:
        runner, work = _setup(tmpdir)
        _make_parent(runner, work)
        out = _run(runner, work, "done", "dm-2").output
        assert "bloon done dm-1" not in out
        _run(runner, work, "done", "dm-3")
        last = _run(runner, work, "done", "dm-4")
        assert "bloon done dm-1" in last.output


def test_done_json_flags_parent_ready_to_close():
    with tempfile.TemporaryDirectory() as tmpdir:
        runner, work = _setup(tmpdir)
        _make_parent(runner, work)
        _run(runner, work, "done", "dm-2")
        _run(runner, work, "done", "dm-3")
        result = _run(runner, work, "done", "dm-4", "--json")
        assert json.loads(result.output)["parent_ready_to_close"] == "dm-1"


def test_tree_all_includes_done_children():
    with tempfile.TemporaryDirectory() as tmpdir:
        runner, work = _setup(tmpdir)
        _make_parent(runner, work)
        _run(runner, work, "done", "dm-2")
        assert "Alpha step" not in _run(runner, work, "tree", "dm-1").output
        assert "Alpha step" in _run(runner, work, "tree", "dm-1", "--all").output


def _setup_default_closing(tmpdir: str):
    runner = CliRunner()
    runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db"), "BLOON_AUTO_SYNC": "0"}
    work = Path(tmpdir) / "work"
    work.mkdir()
    (work / "project-config.yaml").write_text("repo: example\n")
    return runner, work


def test_preview_lists_closing_subtasks_that_execute_adds():
    with tempfile.TemporaryDirectory() as tmpdir:
        runner, work = _setup_default_closing(tmpdir)
        _run(runner, work, "add", "Parent task", "-p", "demo", "--prefix", "dm")
        _run(runner, work, "edit", "dm-1", "--done-when", CRITERIA)
        preview = json.loads(_run(runner, work, "decompose", "dm-1", "--per-item", "--json").output)
        assert len(preview["closing_subtasks"]) == 2
        assert all("/review-prep" not in t for t in preview["closing_subtasks"])
        human = _run(runner, work, "decompose", "dm-1", "--per-item").output
        assert "Review: code review" in human
        assert "create 5 subtask(s)" in human
        done = json.loads(
            _run(runner, work, "decompose", "dm-1", "--per-item", "--execute", "--json").output
        )
        assert len(done["created"]) == 5


def test_closing_subtasks_opt_out_shows_none_in_preview():
    with tempfile.TemporaryDirectory() as tmpdir:
        runner, work = _setup(tmpdir)  # closing_subtasks: []
        _run(runner, work, "add", "Parent task", "-p", "demo", "--prefix", "dm")
        _run(runner, work, "edit", "dm-1", "--done-when", CRITERIA)
        preview = json.loads(_run(runner, work, "decompose", "dm-1", "--per-item", "--json").output)
        assert preview["closing_subtasks"] == []


def test_legends_for_decompose_and_tree_markers():
    with tempfile.TemporaryDirectory() as tmpdir:
        runner, work = _setup(tmpdir)
        _make_parent(runner, work)
        assert "vague" in _run(runner, work, "decompose", "dm-1", "--per-item").output
        assert "o open" in _run(runner, work, "tree", "dm-1").output
