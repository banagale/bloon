"""Error and --json contract across commands.

* Every failure writes to stderr, leaves stdout empty and exits nonzero.
* Under ``--json`` the failure is a single JSON document with an ``error`` key.
* docs/commands.md lists exactly the commands that do not accept ``--json``.
"""

import importlib
import json
import os
import re
import subprocess
import sys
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


def test_automatic_sync_warning_does_not_precede_json_error(seeded, monkeypatch):
    from bloon.cli import cloud

    def warn(command):
        cloud._warn_auto_failure(RuntimeError("Example network failure"))

    monkeypatch.setattr(cloud, "auto_sync_before", warn)
    runner, _ = seeded
    result = runner.invoke(main, ["show", "zz-9", "--json"])
    assert result.exit_code != 0
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"]


def test_edit_json_without_changes_is_json(seeded):
    runner, _ = seeded
    result = runner.invoke(main, ["edit", "ex-1", "--json"])
    assert result.exit_code == 0
    doc = json.loads(result.stdout)
    assert doc["id"] == "ex-1"
    assert doc["changes"] == {}


@pytest.fixture
def process_cli(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    env = {
        **os.environ,
        "HOME": str(home),
        "BLOON_DB_PATH": str(tmp_path / "test.db"),
        "BLOON_CONFIG_PATH": str(tmp_path / "config.yaml"),
        "BLOON_LOG_PATH": str(tmp_path / "errors.log"),
    }
    executable = Path(sys.executable).with_name("bloon")

    def run(*args, **overrides):
        return subprocess.run(
            [str(executable), *args],
            cwd=tmp_path,
            env=env | overrides,
            capture_output=True,
            text=True,
            timeout=10,
        )

    return run


def _process_error(result):
    assert result.returncode != 0, result
    assert result.stdout == "", result
    doc = json.loads(result.stderr)
    assert doc["error"]
    return doc


@pytest.mark.parametrize("scope", [(), ("-p", "example")], ids=["global", "project"])
def test_stats_empty_json_has_zero_metrics(process_cli, scope):
    result = process_cli("stats", *scope, "--json")
    assert result.returncode == 0, result
    assert result.stderr == ""
    expected = {
        "total": 0,
        "by_status": dict.fromkeys(("open", "in_progress", "done", "archived"), 0),
        "by_priority": dict.fromkeys(("P0", "P1", "P2", "P3"), 0),
        "blocked": 0,
        "overdue": 0,
        "with_session": 0,
        "completion_rate": 0,
    }
    if scope:
        expected["project"] = "example"
    assert json.loads(result.stdout) == expected


@pytest.mark.parametrize(
    ("scope", "error"),
    [((), "no_project"), (("-p", "example"), "no_external_pm")],
)
def test_sync_configuration_failure_is_json_on_stderr(process_cli, scope, error):
    assert _process_error(process_cli("sync", *scope, "--json"))["error"] == error


@pytest.fixture
def external_project(tmp_path):
    (tmp_path / "project-config.yaml").write_text(
        "repo: example\ntask:\n  external:\n    linear:\n      team: TEAM\n"
    )
    (tmp_path / "config.yaml").write_text(f"projects:\n  example:\n    path: {tmp_path}\n")
    return tmp_path


def test_sync_reports_failed_stale_query_on_stderr(process_cli, external_project):
    assert process_cli("add", "Example task", "-p", "example", "--prefix", "ex").returncode == 0
    assert process_cli("ref", "ex-1", "--add", "linear:TEAM-123").returncode == 0
    adapter = external_project / "linearis"
    adapter.write_text('#!/bin/sh\nif [ "$2" = search ]; then echo "[]"; else exit 1; fi\n')
    adapter.chmod(0o755)

    error = _process_error(process_cli("sync", "--json", PATH=str(external_project)))
    assert error["error"] == "external_pm_unavailable"
    assert error["unshadowed"] == []
    assert error["stale_error"]["type"] == "status_fetch_failed"


@pytest.mark.parametrize(
    "settings",
    ["{", '{"statusLine": {"type": "command", "command": "example-status"}}'],
    ids=["invalid_settings", "statusline_conflict"],
)
def test_hook_install_settings_failure_is_json_on_stderr(process_cli, tmp_path, settings):
    config = tmp_path / ".claude" / "settings.json"
    config.parent.mkdir()
    config.write_text(settings)
    _process_error(process_cli("hooks", "install", "--project", "--json"))
    assert config.read_text() == settings


def test_hook_install_git_failure_reports_partial_install(process_cli, tmp_path):
    (tmp_path / ".git").touch()
    error = _process_error(process_cli("hooks", "install", "--project", "--git", "--json"))
    assert error["settings_created"] is True
    assert error["git_hook_installed"] is False
    assert error["error"].startswith("Git hook:")


def test_init_external_query_failure_is_json_on_stderr(process_cli, external_project):
    error = _process_error(
        process_cli("init", "--yes", "--no-focus", "--json", PATH=str(external_project))
    )
    assert error["ok"] is False
    assert error["sync_result"]["errors"] == ["cli_not_found"]


def test_cloud_missing_sdk_produces_one_json_error_before_dispatch(process_cli, tmp_path):
    cloud_config = tmp_path / "home" / ".config" / "bloon" / "cloud.json"
    cloud_config.parent.mkdir(parents=True)
    cloud_config.write_text('{"server_url": "https://example.test", "api_key": "example"}')
    (tmp_path / "sitecustomize.py").write_text(
        "import importlib.util\n"
        "find_spec = importlib.util.find_spec\n"
        "importlib.util.find_spec = lambda name, *args: "
        "None if name == 'valt' else find_spec(name, *args)\n"
    )

    env = {"BLOON_SUPPRESS_CLOUD_WARN": "0", "PYTHONPATH": str(tmp_path)}
    error = _process_error(process_cli("stats", "--json", **env))
    assert "'valt' package is not installed" in error["error"]
    assert not (tmp_path / "test.db").exists()

    human = process_cli("stats", **env)
    assert human.returncode == 0, human
    assert "WARNING" in human.stderr
    assert "No tasks found" in human.stdout


@pytest.mark.parametrize(
    "argv",
    [
        ["read", "ex-1"],
        ["cat", "ex-1"],
        *[
            [command, "ex-1", "--no-open"]
            for command in ("view", "open", "web", "browse", "preview")
        ],
        ["serve", "--port", "0"],
    ],
)
def test_reading_commands_and_aliases_do_not_run_automatic_sync(
    seeded, monkeypatch, tmp_path, argv
):
    from bloon.cli import cloud
    from bloon.view import server

    calls = []
    monkeypatch.setattr(cloud, "auto_sync_before", calls.append)
    monkeypatch.setattr(cloud, "auto_sync_after", calls.append)
    monkeypatch.setenv("TMPDIR", str(tmp_path))

    def stop_server(*args, **kwargs):
        raise OSError("Example server failure")

    monkeypatch.setattr(server, "create_server", stop_server)
    runner, db_dir = seeded
    database = Path(db_dir) / "test.db"
    before = database.read_bytes()
    result = runner.invoke(main, argv)
    if argv[0] == "serve":
        assert result.exit_code != 0
        assert "Example server failure" in result.stderr
    else:
        assert result.exit_code == 0, result.output
    assert calls == []
    assert database.read_bytes() == before
