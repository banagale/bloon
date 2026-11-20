"""Error and --json contract across commands (bl-636).

* Every failure writes to stderr, leaves stdout empty and exits nonzero.
* Under ``--json`` the failure is a single JSON document with an ``error`` key.
* docs/commands.md lists exactly the commands that do not accept ``--json``.
"""

import importlib
import json
import re
import tempfile
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from bloon.cli.main import main

for _mod in (
    "tasks",
    "attachments",
    "projects",
    "focus",
    "queue",
    "sessions",
    "status",
    "summary",
    "maintenance",
    "skills",
    "hooks",
    "bootstrap",
    "cloud",
    "doctor",
    "init",
    "merge_conflicts",
    "read",
    "view",
    "logs",
    "history",
):
    importlib.import_module(f"bloon.cli.{_mod}")


def _leaf_commands():
    found = {}

    def walk(cmd, path):
        if isinstance(cmd, click.Group):
            for name, sub in sorted(cmd.commands.items()):
                walk(sub, [*path, name])
        else:
            found[" ".join(path)] = cmd

    walk(main, [])
    return found


def _supports_json(cmd):
    return any("--json" in getattr(p, "opts", []) for p in cmd.params)


def test_commands_doc_lists_exactly_the_commands_without_json():
    doc = (Path(__file__).resolve().parents[1] / "docs" / "commands.md").read_text()
    match = re.search(r"<!-- no-json:start -->(.*?)<!-- no-json:end -->", doc, re.S)
    assert match, "docs/commands.md must mark the list of commands without --json"
    listed = set(re.findall(r"`([a-z][a-z -]*)`", match.group(1)))
    lacking = {name for name, cmd in _leaf_commands().items() if not _supports_json(cmd)}
    assert listed == lacking


# Batch commands (``done A B``, ``queue add A B``) deliberately print one aggregate
# result document on stdout with a ``failed`` list and exit nonzero, so partial
# successes stay machine-readable. They are covered by their own tests.
ERROR_CASES = [
    ["show", "zz-9"],
    ["done", "zz-9"],
    ["edit", "zz-9", "--title", "x"],
    ["edit", "ex-1", "--status", "bogus"],
    ["link", "ex-1", "bogus", "ex-2"],
    ["link", "ex-1", "blocks", "zz-9"],
    ["move", "ex-1", "nope"],
    ["move", "zz-9", "example"],
    ["attach", "ex-1", "."],
    ["attachment", "export", "deadbeef", "out.bin"],
    ["attachment", "remove", "ex-1", "deadbeef"],
    ["attachment", "show", "deadbeef"],
    ["list", "--sort", "bogus"],
    ["list", "--format", "csv", "--json"],
    ["add", "T", "-p", "example", "--due", "garbage"],
    ["add", "", "-p", "example"],
    ["log", "zz-9"],
    ["checkpoint", "zz-9", "m"],
    ["delete", "zz-9", "--force"],
    ["reopen", "zz-9"],
    ["archive", "zz-9"],
    ["comment", "zz-9", "hi"],
    ["ref", "zz-9"],
    ["focus", "zz-9"],
    ["time", "zz-9"],
    ["history", "zz-9"],
    ["tree", "-p", "example", "--from", "zz-9"],
    ["subtasks", "zz-9"],
    ["context", "zz-9"],
    ["block", "zz-9", "--by", "x"],
    ["unblock", "zz-9", "--from", "x"],
    ["project", "delete", "nope", "--yes"],
    ["project", "set-path", "nope", "/tmp/example"],
    ["done", "ex-1", "--wontfix", "--duplicate-of", "ex-2"],
]


@pytest.fixture
def seeded():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}
        for title in ("One", "Two"):
            r = runner.invoke(main, ["add", title, "-p", "example", "--prefix", "ex"])
            assert r.exit_code == 0, r.output
        yield runner, tmpdir


@pytest.mark.parametrize("argv", ERROR_CASES, ids=lambda a: " ".join(a))
def test_failures_go_to_stderr_with_nonzero_exit(seeded, argv):
    runner, tmpdir = seeded
    result = runner.invoke(main, [a.replace("out.bin", f"{tmpdir}/out.bin") for a in argv])
    assert result.exit_code != 0, (result.stdout, result.stderr)
    assert result.stdout == "", f"error text leaked to stdout: {result.stdout!r}"
    assert result.stderr.strip(), "failure printed nothing to stderr"


@pytest.mark.parametrize("argv", ERROR_CASES, ids=lambda a: " ".join(a))
def test_json_failures_are_one_json_document_on_stderr(seeded, argv):
    runner, tmpdir = seeded
    argv = [a.replace("out.bin", f"{tmpdir}/out.bin") for a in argv]
    cmd = main
    rest = list(argv)
    while isinstance(cmd, click.Group) and rest and rest[0] in cmd.commands:
        cmd = cmd.commands[rest.pop(0)]
    aliased = main.get_command(click.Context(main), argv[0]) if cmd is main else None
    cmd = aliased or cmd
    if isinstance(cmd, click.Group) or not _supports_json(cmd):
        pytest.skip("command does not take --json")
    if "--json" not in argv:
        argv = [*argv, "--json"]
    result = runner.invoke(main, argv)
    assert result.exit_code != 0
    assert result.stdout == ""
    doc = json.loads(result.stderr)
    assert isinstance(doc, dict) and doc.get("error")


def test_usage_error_under_json_is_json(seeded):
    runner, _ = seeded
    result = runner.invoke(main, ["show", "--json"])
    assert result.exit_code == 2
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"]


def test_edit_json_without_changes_is_json(seeded):
    runner, _ = seeded
    result = runner.invoke(main, ["edit", "ex-1", "--json"])
    assert result.exit_code == 0
    doc = json.loads(result.stdout)
    assert doc["id"] == "ex-1"
    assert doc["changes"] == {}
