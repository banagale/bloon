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
        assert data["will_delete"] == []

        result = _run(
            runner, work, "decompose", "dm-1", "--per-item", "--refresh", "--execute", "--json"
        )
        assert result.exit_code == 0, result.output
        assert len(json.loads(result.output)["created"]) == 1

        titles = [c["title"] for c in _children(runner, work, "dm-1")]
        assert sorted(titles) == ["Alpha step", "Beta step", "Delta step", "Gamma step"]


def test_refresh_keeps_matching_pending_and_deletes_stale_pending():
    with tempfile.TemporaryDirectory() as tmpdir:
        runner, work = _setup(tmpdir)
        _make_parent(runner, work)
        assert _run(runner, work, "done", "dm-2").exit_code == 0
        # Replace Gamma with Omega; Beta stays pending and matches.
        _run(runner, work, "edit", "dm-1", "--done-when", "- Alpha step\n- Beta step\n- Omega step")

        preview = json.loads(
            _run(runner, work, "decompose", "dm-1", "--per-item", "--refresh", "--json").output
        )
        assert preview["will_delete"] == ["dm-4"]

        result = _run(runner, work, "decompose", "dm-1", "--per-item", "--refresh", "--execute")
        assert result.exit_code == 0, result.output
        titles = sorted(c["title"] for c in _children(runner, work, "dm-1"))
        assert titles == ["Alpha step", "Beta step", "Omega step"]
        # dm-3 (Beta) survived untouched
        assert any(c["id"] == "dm-3" for c in _children(runner, work, "dm-1"))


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
