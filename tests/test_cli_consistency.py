"""Tests for move -p, --tag/--tags aliases and the tag display separator."""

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


def _seed(runner):
    r = runner.invoke(
        main, ["add", "Tagged", "-p", "example", "--prefix", "ex", "--tags", "alpha,beta"]
    )
    assert r.exit_code == 0, r.output
    r = runner.invoke(main, ["project", "add", "other", "--prefix", "ot"])
    assert r.exit_code == 0, r.output


def test_move_accepts_project_option():
    runner = _runner()
    _seed(runner)
    result = runner.invoke(main, ["move", "ex-1", "-p", "other"])
    assert result.exit_code == 0, result.output
    assert "ot-1" in result.output


def test_move_positional_still_works_and_conflict_is_rejected():
    runner = _runner()
    _seed(runner)
    clash = runner.invoke(main, ["move", "ex-1", "other", "-p", "example"])
    assert clash.exit_code != 0
    assert "Conflicting" in clash.output
    missing = runner.invoke(main, ["move", "ex-1"])
    assert missing.exit_code != 0
    assert runner.invoke(main, ["move", "ex-1", "other"]).exit_code == 0


def test_list_accepts_tag_and_tags():
    runner = _runner()
    _seed(runner)
    for flag in ("--tag", "--tags"):
        result = runner.invoke(main, ["list", "-p", "example", flag, "alpha", "--json"])
        assert result.exit_code == 0, result.output
        assert [t["title"] for t in json.loads(result.output)] == ["Tagged"]


def test_ready_accepts_tag_and_tags():
    runner = _runner()
    _seed(runner)
    for flag in ("--tag", "--tags"):
        result = runner.invoke(main, ["ready", "-p", "example", flag, "alpha"])
        assert result.exit_code == 0, result.output


def test_tags_use_one_separator_everywhere():
    runner = _runner()
    _seed(runner)
    for argv in (
        ["show", "ex-1"],
        ["list", "-p", "example"],
        ["list", "-p", "example", "--format", "markdown"],
    ):
        result = runner.invoke(main, argv)
        assert result.exit_code == 0, result.output
        assert "alpha, beta" in " ".join(result.output.split()), argv
        assert "alpha,beta" not in result.output, argv
    edit = runner.invoke(main, ["edit", "ex-1", "--add-tag", "gamma"])
    assert "alpha, beta, gamma" in edit.output
