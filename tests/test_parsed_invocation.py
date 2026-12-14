"""JSON mode and sync eligibility come from Click's parse, not raw tokens."""

import importlib.util
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import cloud, main


@pytest.fixture
def sync_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(cloud, "auto_sync_before", lambda *_: calls.append("before"))
    monkeypatch.setattr(cloud, "auto_sync_after", lambda *_: calls.append("after"))
    return calls


@pytest.fixture
def missing_cloud_client(monkeypatch):
    """Configure cloud for HOME and hide the optional client."""
    config = Path.home() / ".config" / "bloon" / "cloud.json"
    config.parent.mkdir(parents=True)
    config.write_text('{"server_url": "https://example.test", "api_key": "example"}')
    find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a: None if name == "valt" else find_spec(name, *a),
    )


@pytest.mark.parametrize(
    "args",
    [
        ["project", "--", "rename", "--json"],
        ["session", "--", "start", "--json"],
    ],
    ids=["project-rename", "session-start"],
)
def test_json_option_after_a_group_separator_is_recognized(sync_calls, args):
    result = CliRunner().invoke(main, args)

    assert result.exit_code == 2
    assert result.stdout == ""
    assert "Missing" in json.loads(result.stderr)["error"]


def test_rename_after_a_group_separator_is_excluded_from_auto_sync(sync_calls):
    result = CliRunner().invoke(main, ["project", "--", "rename", "old", "new", "--json"])

    assert result.exit_code == 1
    assert "not found" in json.loads(result.stderr)["error"]
    assert sync_calls == []


def test_json_as_an_option_value_is_not_json_mode(sync_calls, missing_cloud_client):
    result = CliRunner().invoke(main, ["search", "--ref", "--json"])

    assert result.exit_code == 0, result.output
    assert "No tasks matching ref '--json'" in result.stdout
    assert "'valt' package is not installed" in result.stderr
    assert sync_calls == ["before", "after"]


def test_json_after_a_command_separator_is_not_json_mode(sync_calls, missing_cloud_client):
    result = CliRunner().invoke(main, ["search", "--", "--json"])

    assert result.exit_code == 0, result.output
    assert "'valt' package is not installed" in result.stderr
    assert not result.stderr.lstrip().startswith("{")


@pytest.mark.parametrize("args", [["projects", "--json"], ["ls", "--json"]])
def test_aliases_resolve_to_their_command_options(sync_calls, missing_cloud_client, args):
    result = CliRunner().invoke(main, args)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "'valt' package is not installed" in json.loads(result.stderr)["error"]


@pytest.mark.parametrize(
    "args",
    [["init", "--dry-run", "--json"], ["projects", "--help"], ["cat", "pd-1"]],
    ids=["init-preview", "alias-help", "reading-alias"],
)
def test_excluded_invocations_skip_auto_sync(sync_calls, args):
    CliRunner().invoke(main, args)

    assert sync_calls == []


@pytest.mark.parametrize("args", [["bogus", "--json"], ["project", "bogus", "--json"]])
def test_unknown_commands_keep_the_json_error_shape(sync_calls, args):
    result = CliRunner().invoke(main, args)

    assert result.exit_code == 2
    assert result.stdout == ""
    assert "No such command 'bogus'" in json.loads(result.stderr)["error"]
    assert sync_calls == []


@pytest.mark.parametrize(
    ("args", "option"),
    [
        (["add", "--bad-flag", "--json"], "--bad-flag"),
        (["session", "update", "--unknown", "--json"], "--unknown"),
        (["init", "--typo", "--dry-run", "--json"], "--typo"),
        (["add", "--json", "--bad-flag"], "--bad-flag"),
        (["--typo", "add", "--json"], "--typo"),
        (["session", "--typo", "--", "update", "--json"], "--typo"),
        (["add", "--bad-flag", "--title", "--json", "--json"], "--bad-flag"),
        (["init", "--dry-run=unexpected", "--json"], "--dry-run"),
    ],
)
def test_malformed_options_keep_json_usage_errors_and_skip_sync(sync_calls, args, option):
    result = CliRunner().invoke(main, args)

    assert result.exit_code == 2
    assert result.stdout == ""
    assert option in json.loads(result.stderr)["error"]
    assert sync_calls == []


@pytest.mark.parametrize(
    "args",
    [
        ["add", "--typo", "--title", "--json"],
        ["add", "--typo", "--", "--json"],
        ["session", "--typo", "update", "--", "--json"],
    ],
)
def test_malformed_options_respect_option_values_and_separators(sync_calls, args):
    result = CliRunner().invoke(main, args)

    assert result.exit_code == 2
    assert result.stdout == ""
    assert "No such option '--typo'" in result.stderr
    assert not result.stderr.lstrip().startswith("{")
    assert sync_calls == []
