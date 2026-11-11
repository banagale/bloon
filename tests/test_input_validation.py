"""Input validation at the boundary: status, tags, project names, refs (bl-635)."""

import json
import tempfile
from pathlib import Path

from click.testing import CliRunner

from bloon.cli.main import main


def _runner(tmpdir):
    runner = CliRunner()
    runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}
    r = runner.invoke(main, ["add", "Task one", "-p", "example", "--prefix", "ex"])
    assert r.exit_code == 0, r.output
    return runner


def test_list_status_validated():
    with tempfile.TemporaryDirectory() as tmpdir:
        runner = _runner(tmpdir)
        bad = runner.invoke(main, ["list", "-p", "example", "--status", "bogus"])
        assert bad.exit_code == 2
        assert "in_progress" in bad.output
        ok = runner.invoke(main, ["list", "-p", "example", "--status", "OPEN"])
        assert ok.exit_code == 0 and "ex-1" in ok.output


def test_tags_trimmed_deduped_case_insensitively():
    with tempfile.TemporaryDirectory() as tmpdir:
        runner = _runner(tmpdir)
        r = runner.invoke(main, ["add", "Tagged", "-p", "example", "--tags", "a,,b, ,A", "--json"])
        assert r.exit_code == 0, r.output
        assert json.loads(r.output)["tags"] == ["a", "b"]
        r = runner.invoke(main, ["edit", "ex-1", "--add-tag", "X, x,Y"])
        assert r.exit_code == 0, r.output
        shown = json.loads(runner.invoke(main, ["show", "ex-1", "--json"]).output)
        assert shown["tags"] == ["X", "Y"]


def test_bulk_add_normalizes_tags():
    with tempfile.TemporaryDirectory() as tmpdir:
        runner = _runner(tmpdir)
        payload = json.dumps([{"title": "Bulk", "tags": ["a", " ", "A", "b"]}])
        r = runner.invoke(main, ["bulk-add", "-p", "example"], input=payload)
        assert r.exit_code == 0, r.output
        shown = json.loads(runner.invoke(main, ["show", "ex-2", "--json"]).output)
        assert shown["tags"] == ["a", "b"]


def test_project_add_rejects_bad_names():
    with tempfile.TemporaryDirectory() as tmpdir:
        runner = _runner(tmpdir)
        for name in ("", "Bad Name!", " lead", ".dot"):
            r = runner.invoke(main, ["project", "add", name, "--prefix", "zz"])
            assert r.exit_code == 2, (name, r.output)
            assert "pattern" in r.output
        ok = runner.invoke(main, ["project", "add", "my-proj_1.x", "--prefix", "zz"])
        assert ok.exit_code == 0, ok.output
        r = runner.invoke(main, ["add", "T", "-p", "Bad Name!", "--prefix", "bn"])
        assert r.exit_code == 2


def test_ref_rejects_unknown_type_and_empty_value():
    with tempfile.TemporaryDirectory() as tmpdir:
        runner = _runner(tmpdir)
        for ref in ("bogus:xx", "url:", "linear:  "):
            r = runner.invoke(main, ["ref", "ex-1", "--add", ref])
            assert r.exit_code == 2, (ref, r.output)
            r = runner.invoke(main, ["add", "T", "-p", "example", "--ref", ref])
            assert r.exit_code == 2, (ref, r.output)
        ok = runner.invoke(main, ["ref", "ex-1", "--add", "URL:https://example.test/a"])
        assert ok.exit_code == 0, ok.output
        assert "https://example.test/a" in ok.output


def test_ref_add_and_rm_together_is_usage_error():
    with tempfile.TemporaryDirectory() as tmpdir:
        runner = _runner(tmpdir)
        r = runner.invoke(
            main,
            [
                "ref",
                "ex-1",
                "--add",
                "url:https://example.test/a",
                "--rm",
                "url:https://example.test/a",
            ],
        )
        assert r.exit_code == 2
        assert "https://example.test/a" not in runner.invoke(main, ["ref", "ex-1"]).output
