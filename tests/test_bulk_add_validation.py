"""Tests for bulk-add tag handling and all-or-nothing validation."""

import json
import tempfile
from pathlib import Path

from click.testing import CliRunner

from bloon.cli.main import main


def _runner():
    runner = CliRunner()
    tmpdir = tempfile.mkdtemp()
    runner.env = {
        "BLOON_DB_PATH": str(Path(tmpdir) / "test.db"),
        "BLOON_CONFIG_PATH": str(Path(tmpdir) / "config.yaml"),
    }
    return runner


def _bulk(runner, rows, *extra):
    return runner.invoke(
        main, ["bulk-add", "-p", "example", "--prefix", "ex", *extra], input=json.dumps(rows)
    )


def test_array_and_string_tags_accepted():
    runner = _runner()
    result = _bulk(
        runner,
        [
            {"title": "One", "tags": ["a", "b"], "priority": "high"},
            {"title": "Two", "tags": "c,d"},
        ],
    )
    assert result.exit_code == 0, result.output
    rows = json.loads(runner.invoke(main, ["list", "-p", "example", "--json"]).output)
    by_title = {r["title"]: r for r in rows}
    assert sorted(by_title["One"]["tags"]) == ["a", "b"]
    assert by_title["One"]["priority"] == 1
    assert sorted(by_title["Two"]["tags"]) == ["c", "d"]


def test_bad_row_creates_nothing():
    runner = _runner()
    result = _bulk(
        runner,
        [{"title": "Good"}, {"title": "Bad", "tags": 5}, {"title": "Worse", "priority": "nope"}],
        "--json",
    )
    assert result.exit_code == 1
    out = json.loads(result.output[result.output.index("{") :])
    assert out["total_created"] == 0
    assert [f["index"] for f in out["failed"]] == [1, 2]
    rows = json.loads(runner.invoke(main, ["list", "-p", "example", "--json"]).output)
    assert rows == []


def test_bad_row_text_output_says_nothing_created():
    runner = _runner()
    result = _bulk(runner, [{"title": "Good"}, {"notitle": 1}])
    assert result.exit_code == 1
    assert "no tasks were created" in result.output
    assert "index 1" in result.output


def test_parent_earlier_in_batch_still_works():
    runner = _runner()
    first = _bulk(runner, [{"title": "Seed"}])
    assert first.exit_code == 0, first.output
    result = _bulk(runner, [{"title": "Child", "parent": "ex-1"}])
    assert result.exit_code == 0, result.output


def test_unresolvable_parent_rolls_back_whole_batch():
    runner = _runner()
    result = _bulk(
        runner,
        [{"title": "First"}, {"title": "Orphan", "parent": "ex-99"}],
        "--json",
    )
    assert result.exit_code == 1
    out = json.loads(result.output[result.output.index("{") :])
    assert out["total_created"] == 0
    assert out["failed"][0]["index"] == 1
    rows = json.loads(runner.invoke(main, ["list", "-p", "example", "--json"]).output)
    assert rows == []


def test_in_batch_parent_resolves():
    runner = _runner()
    result = _bulk(runner, [{"title": "Parent"}, {"title": "Child", "parent": "ex-1"}])
    assert result.exit_code == 0, result.output
