"""`bloon init --dry-run` is a true preview, and JSON alone never authorizes shadows.

Each preview scenario snapshots every file under the test root (project files,
database, global config, focus cache) and records automatic sync and tracker
calls, then checks that nothing changed and nothing was called.
"""

import hashlib
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

import bloon.cli.cloud as cloud
import bloon.cli.init as init_module
import bloon.external_pm as external_pm
from bloon.cli.main import main
from bloon.external_pm import ExternalIssue, StaleCheckResult, UnshadowedResult


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Isolated root holding the project, database, config and focus cache."""
    project = tmp_path / "project"
    project.mkdir()
    db_path = tmp_path / "data" / "bloon.db"
    config_path = tmp_path / "config.yaml"
    monkeypatch.setenv("BLOON_DB_PATH", str(db_path))
    monkeypatch.setenv("BLOON_CONFIG_PATH", str(config_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    monkeypatch.chdir(project)
    return {"root": tmp_path, "project": project, "db": db_path, "config": config_path}


@pytest.fixture
def calls(monkeypatch):
    """Record automatic sync and every tracker entry point init can reach."""
    recorded: list[str] = []

    def recorder(name, result=None):
        def record(*args, **kwargs):
            recorded.append(name)
            return result

        return record

    monkeypatch.setattr(cloud, "auto_sync_before", recorder("auto_sync_before"))
    monkeypatch.setattr(cloud, "auto_sync_after", recorder("auto_sync_after"))
    monkeypatch.setattr(
        init_module,
        "get_unshadowed_issues",
        recorder("get_unshadowed_issues", UnshadowedResult(issues=[])),
    )
    monkeypatch.setattr(
        init_module,
        "find_stale_shadows",
        recorder("find_stale_shadows", StaleCheckResult(stale=[])),
    )
    monkeypatch.setattr(external_pm, "fetch_assigned_issues", recorder("fetch_assigned_issues"))
    monkeypatch.setattr(
        external_pm, "get_external_issue_status", recorder("get_external_issue_status")
    )
    return recorded


def _snapshot(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _invoke(args):
    return CliRunner().invoke(main, args)


def _add_task(title="Example task", project="project"):
    result = _invoke(["add", title, "-p", project, "--prefix", "pd"])
    assert result.exit_code == 0, result.output


def _focus(env):
    from bloon.cli.common import focused_task_id, get_db

    conn = get_db()
    try:
        return focused_task_id(conn, env["project"])
    finally:
        conn.close()


def _write_local_config(env):
    (env["project"] / "project-config.yaml").write_text(
        "schema_version: 1\nrepo: project\ntask:\n  autofocus: true\n"
    )


def _write_external_config(env):
    (env["project"] / "project-config.yaml").write_text(
        "schema_version: 1\n"
        "repo: project\n"
        "task:\n"
        "  autofocus: true\n"
        "  external:\n"
        "    linear:\n"
        "      team: TEAM\n"
    )
    env["config"].write_text(f"projects:\n  project:\n    path: {env['project']}\n")


# ---------------------------------------------------------------------------
# Previews leave everything unchanged
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("json_flag", [[], ["--json"]])
def test_absent_config_preview_creates_no_database(env, calls, json_flag):
    before = _snapshot(env["root"])
    calls.clear()

    result = _invoke(["init", "--dry-run", *json_flag])

    assert result.exit_code == 0, result.output
    assert not env["db"].exists()
    assert not env["db"].parent.exists()
    assert _snapshot(env["root"]) == before
    assert calls == []


def test_absent_config_preview_reads_existing_registration(env, calls):
    _add_task()
    from bloon.cli.common import get_db

    conn = get_db()
    conn.execute("UPDATE projects SET path = ? WHERE name = 'project'", (str(env["project"]),))
    conn.commit()
    conn.close()
    before = _snapshot(env["root"])
    calls.clear()

    result = _invoke(["init", "--dry-run", "--json"])

    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["action"] == "dry_run"
    assert data["settings"]["repo"] == "project"
    assert data["suggested_prefix"] == "pd"
    assert _snapshot(env["root"]) == before
    assert calls == []


@pytest.mark.parametrize("json_flag", [[], ["--json"]])
def test_config_without_repo_previews_without_writes(env, calls, json_flag):
    content = "schema_version: 1\ndescription: no repo here\n"
    _add_task()
    (env["project"] / "project-config.yaml").write_text(content)
    before = _snapshot(env["root"])
    calls.clear()

    result = _invoke(["init", "--dry-run", *json_flag])

    assert result.exit_code == 0, result.output
    if json_flag:
        assert json.loads(result.output)["action"] == "dry_run"
    assert (env["project"] / "project-config.yaml").read_text() == content
    assert _snapshot(env["root"]) == before
    assert calls == []


@pytest.mark.parametrize(
    ("content", "error"),
    [
        ("- project\n", "project-config.yaml must contain a YAML mapping."),
        ("[]\n", "project-config.yaml must contain a YAML mapping."),
        ("repo: [unterminated\n", "Unable to parse project-config.yaml as YAML."),
    ],
    ids=["sequence", "empty-sequence", "unparseable"],
)
def test_malformed_config_preview_reports_json_error_without_writes(env, calls, content, error):
    (env["project"] / "project-config.yaml").write_text(content)
    before = _snapshot(env["root"])

    result = _invoke(["init", "--dry-run", "--json"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert json.loads(result.stderr) == {"ok": False, "error": error}
    assert _snapshot(env["root"]) == before
    assert calls == []


@pytest.mark.parametrize("json_flag", [[], ["--json"]])
def test_local_config_preview_reports_focus_without_setting_it(env, calls, json_flag):
    _write_local_config(env)
    _add_task()
    assert _focus(env) is None
    before = _snapshot(env["root"])
    calls.clear()

    result = _invoke(["init", "--dry-run", *json_flag])

    assert result.exit_code == 0, result.output
    if json_flag:
        data = json.loads(result.output)
        assert data["project_type"] == "bloon_only"
        assert data["action"] == "dry_run"
        assert data["focus"] is None
        assert data["would_set_focus"] is True
        assert data["suggested_focus"]["task_id"] == "pd-1"
        assert data["open_tasks"]["total"] == 1
    else:
        assert "Would set focus to: pd-1" in result.output
    assert _snapshot(env["root"]) == before
    assert _focus(env) is None
    assert calls == []


def test_local_config_preview_without_database(env, calls):
    _write_local_config(env)
    before = _snapshot(env["root"])
    calls.clear()

    result = _invoke(["init", "--dry-run", "--json"])

    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["open_tasks"]["total"] == 0
    assert data["suggested_focus"] is None
    assert not env["db"].exists()
    assert _snapshot(env["root"]) == before
    assert calls == []


@pytest.mark.parametrize("json_flag", [[], ["--json"]])
def test_external_config_preview_sends_no_tracker_request(env, calls, json_flag):
    _write_external_config(env)
    _add_task()
    before = _snapshot(env["root"])
    calls.clear()

    result = _invoke(["init", "--dry-run", *json_flag])

    assert result.exit_code == 0, result.output
    if json_flag:
        data = json.loads(result.output)
        assert data["project_type"] == "external_pm"
        assert data["action"] == "dry_run"
        assert data["pm_type"] == "linear"
        assert data["focus"] is None
        assert data["would_set_focus"] is True
        assert "sync_result" not in data
    else:
        assert "was not queried" in result.output
    assert _snapshot(env["root"]) == before
    assert _focus(env) is None
    assert calls == []


def test_ordinary_init_still_runs_automatic_sync(env, calls):
    """The preview exclusion is specific: a real init keeps its sync hooks."""
    _write_local_config(env)
    _add_task()
    calls.clear()

    result = _invoke(["init", "--json"])

    assert result.exit_code == 0, result.output
    assert calls == ["auto_sync_before", "auto_sync_after"]
    assert _focus(env) == "pd-1"


# ---------------------------------------------------------------------------
# External shadow creation needs explicit authorization
# ---------------------------------------------------------------------------


def test_json_alone_does_not_authorize_external_shadows(env, calls):
    _write_external_config(env)
    _add_task()
    before = _snapshot(env["root"])
    calls.clear()

    result = _invoke(["init", "--json"])

    assert result.exit_code != 0
    assert result.stdout == ""
    error = json.loads(result.stderr)
    assert "--yes" in error["error"]
    assert "get_unshadowed_issues" not in calls
    assert "find_stale_shadows" not in calls
    assert _snapshot(env["root"]) == before
    assert _focus(env) is None


def test_explicit_yes_creates_external_shadows(env, calls, monkeypatch):
    _write_external_config(env)
    _add_task()
    issue = ExternalIssue(id="TEAM-123", title="Example issue", status="in_progress", priority=1)
    monkeypatch.setattr(
        init_module,
        "get_unshadowed_issues",
        lambda conn, config, status_filter: UnshadowedResult(issues=[issue]),
    )

    result = _invoke(["init", "--json", "--yes", "--no-focus"])

    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    created = data["sync_result"]["shadows_created"]
    assert [item["external_id"] for item in created] == ["TEAM-123"]
    shadow = _invoke(["show", created[0]["task_id"], "--json"])
    shown = json.loads(shadow.output)
    assert shown["title"] == "Shadow: Example issue"
    assert {"type": "linear", "value": "TEAM-123"}.items() <= shown["refs"][0].items()
