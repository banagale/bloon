"""Project registration and shadow creation failures keep the JSON contract."""

import json

import pytest
from click.testing import CliRunner

from bloon import external_pm
from bloon.cli import main
from bloon.config import get_db_path
from bloon.db import create_project, create_task, get_connection, get_project, init_db


@pytest.fixture
def registered():
    with get_connection(get_db_path()) as conn:
        init_db(conn)
        create_project(conn, "product", "pd")
        create_task(conn, "pd-1", "Existing task", "product")


def _projects():
    with get_connection(get_db_path()) as conn:
        return [row["name"] for row in conn.execute("SELECT name FROM projects ORDER BY name")]


def _task_count():
    with get_connection(get_db_path()) as conn:
        return conn.execute("SELECT count(*) FROM tasks").fetchone()[0]


def _single_json_error(result):
    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    return json.loads(result.stderr)


def test_sync_create_for_an_unregistered_project_is_one_json_error(monkeypatch, registered):
    monkeypatch.setattr(
        external_pm, "get_external_pm_config", lambda _: external_pm.ExternalPMConfig("linear")
    )
    monkeypatch.setattr(
        external_pm,
        "get_unshadowed_issues",
        lambda *_: external_pm.UnshadowedResult(
            issues=[external_pm.ExternalIssue("TEAM-123", "Example issue", "in_progress")]
        ),
    )
    monkeypatch.setattr(
        external_pm, "find_stale_shadows", lambda *_, **__: external_pm.StaleCheckResult()
    )

    result = CliRunner().invoke(main, ["sync", "-p", "missing", "--create", "--json"])

    error = _single_json_error(result)
    assert error["error"] == "project_not_registered"
    assert error["project"] == "missing"
    assert "bloon project add" in error["message"]
    assert _projects() == ["product"]
    assert _task_count() == 1


def test_add_with_a_colliding_prefix_is_one_json_error(registered):
    result = CliRunner().invoke(main, ["add", "Example", "-p", "other", "--prefix", "pd", "--json"])

    error = _single_json_error(result)
    assert "pd" in error["error"]
    assert "--prefix" in error["hint"]
    assert _projects() == ["product"]


def test_add_with_a_colliding_prefix_reports_on_stderr(registered):
    result = CliRunner().invoke(main, ["add", "Example", "-p", "other", "--prefix", "pd"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "pd" in result.stderr
    assert _projects() == ["product"]


@pytest.mark.parametrize(
    "extra",
    [["--parent", "pd-99"], ["--due", "not-a-date"], ["--ref", "linear:"]],
    ids=["missing-parent", "invalid-due", "invalid-ref"],
)
def test_failed_add_leaves_no_new_registration(registered, extra):
    args = ["add", "Example", "-p", "other", "--prefix", "ot", "--json", *extra]

    result = CliRunner().invoke(main, args)

    assert result.exit_code != 0
    assert result.stdout == ""
    assert "error" in json.loads(result.stderr)
    assert _projects() == ["product"]
    assert _task_count() == 1


def test_add_registering_a_project_prints_only_the_json_result(registered):
    result = CliRunner().invoke(main, ["add", "Example", "-p", "other", "--prefix", "ot", "--json"])

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert json.loads(result.stdout)["id"] == "ot-1"
    with get_connection(get_db_path()) as conn:
        assert get_project(conn, "other")["prefix"] == "ot"


def test_add_under_a_parent_elsewhere_prints_only_the_json_result(registered):
    result = CliRunner().invoke(
        main, ["add", "Example", "-p", "other", "--prefix", "ot", "--parent", "pd-1", "--json"]
    )

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    task = json.loads(result.stdout)
    assert task["id"] == "pd-2"
    assert task["project"] == "product"
    # The task went to the parent's project, so nothing else was registered.
    assert _projects() == ["product"]
