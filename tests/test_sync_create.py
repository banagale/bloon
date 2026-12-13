import json

from click.testing import CliRunner

from bloon import external_pm
from bloon.cli import main
from bloon.config import get_db_path
from bloon.db import create_project, get_connection, get_refs, init_db


def test_sync_create_json_creates_linked_shadow(monkeypatch):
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
    with get_connection(get_db_path()) as conn:
        init_db(conn)
        create_project(conn, "product", "pd")

    preview = CliRunner().invoke(main, ["sync", "-p", "product", "--json"])
    assert preview.exit_code == 0, preview.output
    with get_connection(get_db_path()) as conn:
        assert conn.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0

    result = CliRunner().invoke(main, ["sync", "-p", "product", "--create", "--json"])

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    payload = json.loads(result.stdout)
    assert payload["unshadowed"][0]["id"] == "TEAM-123"
    assert payload["created"] == [{"task_id": "pd-1", "external_id": "TEAM-123"}]
    with get_connection(get_db_path()) as conn:
        task = conn.execute("SELECT id, title FROM tasks").fetchone()
        assert task is not None
        assert task["title"] == "Shadow: Example issue"
        assert [(r["ref_type"], r["ref_value"]) for r in get_refs(conn, task["id"])] == [
            ("linear", "TEAM-123")
        ]

    retry = CliRunner().invoke(main, ["sync", "-p", "product", "--create", "--json"])
    assert retry.exit_code == 0, retry.output
    assert json.loads(retry.stdout)["created"] == []
    with get_connection(get_db_path()) as conn:
        assert conn.execute("SELECT count(*) FROM tasks").fetchone()[0] == 1
