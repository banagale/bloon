"""Shadow creation rechecks ownership under the writer lock in init and sync."""

import json

import pytest
from click.testing import CliRunner

import bloon.cli.cloud as cloud
import bloon.cli.init as init_module
import bloon.external_pm as external_pm
from bloon.cli.main import main
from bloon.config import get_db_path
from bloon.db import get_connection
from bloon.external_pm import ExternalIssue, StaleCheckResult, UnshadowedResult

ISSUE = ExternalIssue(id="TEAM-123", title="Example issue", status="in_progress", priority=1)


@pytest.fixture
def project(tmp_path, monkeypatch):
    """External-tracker project whose unshadowed query replays one snapshot."""
    root = tmp_path / "project"
    root.mkdir()
    config = tmp_path / "config.yaml"
    monkeypatch.setenv("BLOON_DB_PATH", str(tmp_path / "bloon.db"))
    monkeypatch.setenv("BLOON_CONFIG_PATH", str(config))
    monkeypatch.chdir(root)
    (root / "project-config.yaml").write_text(
        "schema_version: 1\nrepo: project\ntask:\n  external:\n    linear:\n      team: TEAM\n"
    )
    config.write_text(f"projects:\n  project:\n    path: {root}\n")
    monkeypatch.setattr(cloud, "auto_sync_before", lambda *_: None)
    monkeypatch.setattr(cloud, "auto_sync_after", lambda *_: None)
    snapshot = UnshadowedResult(issues=[ISSUE])
    for module in (init_module, external_pm):
        monkeypatch.setattr(module, "get_unshadowed_issues", lambda *_: snapshot)
        monkeypatch.setattr(module, "find_stale_shadows", lambda *_, **__: StaleCheckResult())
    result = CliRunner().invoke(main, ["add", "Example task", "-p", "project", "--prefix", "pd"])
    assert result.exit_code == 0, result.output


def _shadows():
    with get_connection(get_db_path()) as conn:
        return conn.execute(
            "SELECT task_id FROM task_refs WHERE ref_type = 'linear' AND ref_value = 'TEAM-123'"
        ).fetchall()


def _init():
    result = CliRunner().invoke(main, ["init", "--json", "--yes", "--no-focus"])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)["sync_result"]["shadows_created"]


def test_replayed_init_snapshot_creates_one_shadow(project):
    assert [item["external_id"] for item in _init()] == ["TEAM-123"]
    assert _init() == []
    assert len(_shadows()) == 1


def test_init_and_sync_share_one_shadow(project):
    assert len(_init()) == 1

    result = CliRunner().invoke(main, ["sync", "-p", "project", "--create", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["created"] == []
    assert len(_shadows()) == 1
