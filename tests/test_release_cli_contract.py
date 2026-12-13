"""Regression coverage for CLI previews and help."""

import json

import pytest
from click.testing import CliRunner

from bloon.cli import cloud, main


@pytest.mark.parametrize(
    "args", [["summary"], ["project", "list"], ["project", "--", "list"], ["projects"]]
)
def test_subcommand_help_bypasses_auto_sync(monkeypatch, args):
    calls = []
    monkeypatch.setattr(cloud, "auto_sync_before", lambda *_: calls.append("before"))
    monkeypatch.setattr(cloud, "auto_sync_after", lambda *_: calls.append("after"))

    result = CliRunner().invoke(main, [*args, "--help"])

    assert result.exit_code == 0, result.output
    assert "Usage:" in result.stdout
    assert result.stderr == ""
    assert calls == []


@pytest.mark.parametrize("args", [["search", "--", "--help"], ["list", "--status", "--help"]])
def test_help_token_used_as_a_value_does_not_bypass_auto_sync(monkeypatch, args):
    calls = []
    monkeypatch.setattr(cloud, "auto_sync_before", lambda *_: calls.append("before"))
    monkeypatch.setattr(cloud, "auto_sync_after", lambda *_: calls.append("after"))

    result = CliRunner().invoke(main, args)

    assert "Usage:" not in result.stdout
    assert calls[0:1] == ["before"]


def test_summary_help_describes_linked_sessions():
    result = CliRunner().invoke(main, ["summary", "--help"])

    assert result.exit_code == 0, result.output
    assert "linked session time" in result.stdout
    assert "tangent" not in result.stdout.lower()
    assert "focus history" not in result.stdout.lower()


def test_verify_json_without_attachments(monkeypatch):
    def unexpected_db():
        pytest.fail("verify without an action must not open the database")

    monkeypatch.setattr("bloon.cli.maintenance.get_db", unexpected_db)
    result = CliRunner().invoke(main, ["verify", "--json"])

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    data = json.loads(result.stdout)
    assert data["status"] == "no_action"
    assert "--attachments" in data["hint"]
