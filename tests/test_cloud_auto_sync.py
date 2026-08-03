"""Command-boundary Valt synchronization tests.

These tests explicitly opt a temporary database into automatic sync so the
operator's real cloud configuration and database can never be contacted.
"""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from bloon.cli import cloud, main
from bloon.db import create_project, get_connection, get_task, init_db


class FakeEntry:
    def __init__(self, **values):
        self.__dict__.update(values)


class FakeSync:
    def __init__(self):
        self.remote_entries = []
        self.pull_calls = 0
        self.push_calls = []
        self.fail_push = False

    def pull_all(self, **_kwargs):
        self.pull_calls += 1
        return list(self.remote_entries), len(self.remote_entries)

    def push(self, entries):
        self.push_calls.append(entries)
        if self.fail_push:
            raise RuntimeError("server offline")
        return SimpleNamespace(created=len(entries), updated=0, skipped=0, deleted=0)


class FakeClient:
    def __init__(self, sync):
        self.sync = sync

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


@pytest.fixture
def auto_env(tmp_path, monkeypatch):
    db_path = tmp_path / "bloon.db"
    config_path = tmp_path / "cloud.json"
    config_path.write_text(
        json.dumps({"server_url": "http://valt.test", "api_key": "secret"})
    )
    monkeypatch.setattr(cloud, "CLOUD_CONFIG_PATH", config_path)

    conn = get_connection(db_path)
    init_db(conn)
    create_project(conn, "proj", "pr")
    cloud._ensure_cloud_tables(conn)
    cloud._set_cloud_state(conn, "bootstrapped", "true")
    cloud._set_cloud_state(conn, "push_watermark", datetime.now().isoformat())
    conn.close()

    sync = FakeSync()
    monkeypatch.setattr(cloud, "_get_automatic_valt_client", lambda: FakeClient(sync))
    original_require = cloud._require_valt
    monkeypatch.setattr(
        cloud,
        "_require_valt",
        lambda symbol="Valt": FakeEntry if symbol == "Entry" else original_require(symbol),
    )
    env = {"BLOON_DB_PATH": str(db_path), "BLOON_AUTO_SYNC": "1"}
    return db_path, env, sync


def _state(db_path, key):
    conn = get_connection(db_path)
    cloud._ensure_cloud_tables(conn)
    value = cloud._get_cloud_state(conn, key)
    conn.close()
    return value


def test_unconfigured_client_is_network_free(tmp_path, monkeypatch):
    db_path = tmp_path / "isolated.db"
    monkeypatch.setattr(cloud, "CLOUD_CONFIG_PATH", tmp_path / "missing.json")
    monkeypatch.setattr(
        cloud,
        "_get_automatic_valt_client",
        lambda: pytest.fail("unconfigured invocation attempted network access"),
    )

    result = CliRunner().invoke(
        main,
        ["list", "--global"],
        env={"BLOON_DB_PATH": str(db_path), "BLOON_AUTO_SYNC": "1"},
    )

    assert result.exit_code == 0


def test_pull_happens_before_ordinary_command_output(auto_env):
    db_path, env, sync = auto_env
    payload = {
        "id": "pr-7",
        "uuid": "79d32afe-73a8-47ad-bae1-5ab4d8d6c6d0",
        "title": "Arrived from Valt",
        "project": "proj",
        "status": "open",
        "priority": 2,
        "created_at": datetime.now().isoformat(),
        "updated_at": (datetime.now() + timedelta(seconds=1)).isoformat(),
    }
    sync.remote_entries = [
        SimpleNamespace(
            source_id=payload["uuid"],
            content=json.dumps(payload),
            is_deleted=False,
        )
    ]

    result = CliRunner().invoke(main, ["list", "--global"], env=env)

    assert result.exit_code == 0, result.output
    assert "Arrived from Valt" in result.output
    assert sync.pull_calls == 1
    conn = get_connection(db_path)
    assert get_task(conn, "pr-7")["title"] == "Arrived from Valt"
    conn.close()


def test_fresh_noop_does_not_create_a_client(auto_env):
    db_path, env, _sync = auto_env
    conn = get_connection(db_path)
    now = datetime.now()
    cloud._set_cloud_state(conn, "auto_sync_last_pull_at", now.isoformat())
    cloud._set_cloud_state(
        conn, "push_watermark", (now + timedelta(days=1)).isoformat()
    )
    conn.close()

    calls = 0

    def unexpected_client():
        nonlocal calls
        calls += 1
        return FakeClient(FakeSync())

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cloud, "_get_automatic_valt_client", unexpected_client)
        result = CliRunner().invoke(main, ["list", "--global"], env=env)

    assert result.exit_code == 0
    assert calls == 0


def test_offline_push_preserves_local_success_and_retries_later(
    auto_env, monkeypatch
):
    db_path, env, sync = auto_env
    clock = [datetime.now()]
    monkeypatch.setattr(cloud, "_auto_now", lambda: clock[0])
    conn = get_connection(db_path)
    cloud._set_cloud_state(conn, "auto_sync_last_pull_at", clock[0].isoformat())
    conn.close()
    sync.fail_push = True

    created = CliRunner().invoke(main, ["add", "Offline work", "-p", "proj"], env=env)

    assert created.exit_code == 0, created.output
    assert "automatic Valt sync failed" in created.output
    conn = get_connection(db_path)
    task = conn.execute("SELECT * FROM tasks WHERE title = 'Offline work'").fetchone()
    assert task is not None
    conn.close()
    assert _state(db_path, "auto_sync_retry_count") == "1"

    sync.fail_push = False
    clock[0] += timedelta(seconds=6)
    retried = CliRunner().invoke(main, ["list", "--global"], env=env)

    assert retried.exit_code == 0, retried.output
    assert sync.push_calls
    assert _state(db_path, "auto_sync_retry_count") == "0"
    assert _state(db_path, "auto_sync_last_error") == ""


def test_delete_only_change_pushes_a_tombstone(auto_env):
    db_path, env, sync = auto_env
    conn = get_connection(db_path)
    cloud._set_cloud_state(conn, "auto_sync_last_pull_at", datetime.now().isoformat())
    conn.close()
    created = CliRunner().invoke(main, ["add", "Delete me", "-p", "proj"], env=env)
    assert created.exit_code == 0, created.output
    task_id = created.output.split("Created ", 1)[1].split(":", 1)[0]
    sync.push_calls.clear()

    deleted = CliRunner().invoke(main, ["delete", task_id, "--force"], env=env)

    assert deleted.exit_code == 0, deleted.output
    pushed = [entry for batch in sync.push_calls for entry in batch]
    assert len(pushed) == 1
    assert pushed[0].is_deleted is True
    assert _state(db_path, "auto_sync_retry_count") in (None, "0")
    conn = get_connection(db_path)
    assert conn.execute("SELECT COUNT(*) FROM cloud_deletes").fetchone()[0] == 0
    conn.close()


def test_cloud_commands_are_excluded_from_automatic_hooks(auto_env, monkeypatch):
    _db_path, env, _sync = auto_env
    calls = []
    monkeypatch.setattr(cloud, "auto_sync_before", lambda command: calls.append(command))
    monkeypatch.setattr(cloud, "auto_sync_after", lambda command: calls.append(command))

    result = CliRunner().invoke(main, ["cloud", "--help"], env=env)

    assert result.exit_code == 0
    assert calls == []
