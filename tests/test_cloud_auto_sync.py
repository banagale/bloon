"""Command-boundary Valt synchronization tests.

These tests explicitly opt a temporary database into automatic sync so the
operator's real cloud configuration and database can never be contacted.
"""

import json
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from bloon.cli import cloud, main
from bloon.cli.common import focus_cache_path, refresh_focus_cache
from bloon.db import (
    create_project,
    create_task_with_next_id,
    delete_task,
    get_connection,
    get_focus,
    get_task,
    init_db,
    set_focus,
)


class FakeEntry:
    def __init__(self, **values: object) -> None:
        self.__dict__.update(values)


class FakeSync:
    def __init__(self) -> None:
        self.remote_entries: list[object] = []
        self.pull_calls = 0
        self.push_calls: list[list[FakeEntry]] = []
        self.fail_push = False
        self.fail_pull = False
        self.next_cursor = 0
        self.pages: list[SimpleNamespace] = []

    def pull(self, **_kwargs: object) -> SimpleNamespace:
        self.pull_calls += 1
        if self.fail_pull:
            raise RuntimeError("pull offline")
        if self.pages:
            return self.pages.pop(0)
        return SimpleNamespace(
            entries=list(self.remote_entries),
            next_cursor=self.next_cursor or len(self.remote_entries),
            has_more=False,
        )

    def push(self, entries: list[FakeEntry]) -> SimpleNamespace:
        self.push_calls.append(entries)
        if self.fail_push:
            raise RuntimeError("server offline")
        return SimpleNamespace(created=len(entries), updated=0, skipped=0, deleted=0)

    def status(self) -> SimpleNamespace:
        return SimpleNamespace(
            entries_by_producer={"bloon": 0},
            total_entries=0,
            highest_change_seq=self.next_cursor,
        )


class FakeClient:
    def __init__(self, sync: FakeSync) -> None:
        self.sync = sync

    def __enter__(self) -> "FakeClient":
        return self

    def __exit__(self, *_args: object) -> bool:
        return False


AutoEnv = tuple[Path, dict[str, str], FakeSync]


def test_remote_tombstone_clears_local_focus_and_cache(auto_env: AutoEnv, tmp_path: Path) -> None:
    db_path, _env, sync = auto_env
    conn = get_connection(db_path)
    task = create_task_with_next_id(conn, "Focused task", "proj")
    root = tmp_path / "worktree"
    root.mkdir()
    set_focus(conn, root, task["id"])
    conn.commit()
    refresh_focus_cache(conn, root)
    assert focus_cache_path(root).exists()

    sync.remote_entries = [FakeEntry(source_id=task["uuid"], is_deleted=True)]
    applied, complete = cloud._automatic_pull_once(conn)
    assert (applied, complete) == (1, True)
    assert get_focus(conn, root) is None
    assert not focus_cache_path(root).exists()
    conn.close()


@pytest.fixture
def auto_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AutoEnv:
    db_path = tmp_path / "bloon.db"
    config_path = tmp_path / "cloud.json"
    config_path.write_text(json.dumps({"server_url": "http://valt.test", "api_key": "secret"}))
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


def _state(db_path: Path, key: str) -> str | None:
    conn = get_connection(db_path)
    cloud._ensure_cloud_tables(conn)
    value = cloud._get_cloud_state(conn, key)
    conn.close()
    return value


def test_unconfigured_client_is_network_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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


def test_pull_happens_before_ordinary_command_output(auto_env: AutoEnv) -> None:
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


def test_fresh_noop_does_not_create_a_client(auto_env: AutoEnv) -> None:
    db_path, env, _sync = auto_env
    conn = get_connection(db_path)
    now = datetime.now()
    cloud._set_cloud_state(conn, "auto_sync_last_pull_at", now.isoformat())
    cloud._set_cloud_state(conn, "push_watermark", (now + timedelta(days=1)).isoformat())
    conn.close()

    calls = 0

    def unexpected_client() -> FakeClient:
        nonlocal calls
        calls += 1
        return FakeClient(FakeSync())

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cloud, "_get_automatic_valt_client", unexpected_client)
        result = CliRunner().invoke(main, ["list", "--global"], env=env)

    assert result.exit_code == 0
    assert calls == 0


def test_offline_push_preserves_local_success_and_retries_later(
    auto_env: AutoEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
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
    assert _state(db_path, "auto_sync_push_retry_count") == "1"

    sync.fail_push = False
    clock[0] += timedelta(seconds=6)
    retried = CliRunner().invoke(main, ["list", "--global"], env=env)

    assert retried.exit_code == 0, retried.output
    assert sync.push_calls
    assert _state(db_path, "auto_sync_push_retry_count") == "0"
    assert _state(db_path, "auto_sync_last_error") == ""


def test_delete_only_change_pushes_a_tombstone(auto_env: AutoEnv) -> None:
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
    assert _state(db_path, "auto_sync_push_retry_count") in (None, "0")
    conn = get_connection(db_path)
    assert conn.execute("SELECT COUNT(*) FROM cloud_deletes").fetchone()[0] == 0
    conn.close()


def test_cloud_commands_are_excluded_from_automatic_hooks(
    auto_env: AutoEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    _db_path, env, _sync = auto_env
    calls = []
    monkeypatch.setattr(cloud, "auto_sync_before", lambda command: calls.append(command))
    monkeypatch.setattr(cloud, "auto_sync_after", lambda command: calls.append(command))

    result = CliRunner().invoke(main, ["cloud", "--help"], env=env)

    assert result.exit_code == 0
    assert calls == []


def test_equal_millisecond_watermark_is_retried(auto_env: AutoEnv) -> None:
    db_path, env, sync = auto_env
    conn = get_connection(db_path)
    task = create_task_with_next_id(conn, "Boundary edit", "proj")
    boundary = "2026-08-03T01:14:21.123"
    conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (boundary, task["id"]))
    conn.commit()
    cloud._set_cloud_state(conn, "push_watermark", boundary)

    assert cloud._has_local_changes(conn, task["id"]) is True
    assert cloud._has_pending_auto_push(conn) is True
    conn.close()

    dry_run = CliRunner().invoke(main, ["cloud", "push", "--dry-run"], env=env)
    assert dry_run.exit_code == 0, dry_run.output
    assert "Boundary edit" in dry_run.output

    conn = get_connection(db_path)
    cloud._automatic_push_once(conn)
    conn.close()
    pushed = [entry for batch in sync.push_calls for entry in batch]
    assert any(json.loads(entry.content)["title"] == "Boundary edit" for entry in pushed)


def test_genuine_unapplicable_pull_does_not_advance_cursor(auto_env: AutoEnv) -> None:
    """[behavioral:preserve] A genuine pull failure (invalid content) still
    blocks automatic push: the cursor does not advance and the pull-retry
    counter increments, so push stays blocked until a later pull completes.
    """
    db_path, env, sync = auto_env
    conn = get_connection(db_path)
    cloud._set_cloud_state(conn, "sync_cursor", "7")
    conn.close()
    sync.next_cursor = 8
    sync.remote_entries = [
        SimpleNamespace(
            source_id="d0f4d83f-e335-45f6-a622-fb24c777bf43",
            content="{not-json",
            is_deleted=False,
        )
    ]

    result = CliRunner().invoke(main, ["list", "--global"], env=env)

    assert result.exit_code == 0, result.output
    assert "automatic Valt sync failed" in result.output
    assert _state(db_path, "sync_cursor") == "7"
    assert _state(db_path, "auto_sync_pull_retry_count") == "1"


def test_display_id_collision_skips_and_unblocks_push(auto_env: AutoEnv) -> None:
    """[behavioral:update] An automatic pull hitting a display-id collision
    skips-and-records the row, completes, advances the cursor, and clears
    auto_sync_push_blocked so pending local rows push on the next command.

    Previously this branch raised, wedging automatic push indefinitely.
    """
    db_path, env, sync = auto_env
    conn = get_connection(db_path)
    cloud._set_cloud_state(conn, "sync_cursor", "7")
    # Push had been wedged by the collision under the old behavior.
    cloud._set_cloud_state(conn, "auto_sync_push_blocked", "true")
    local = create_task_with_next_id(conn, "Local identity", "proj")
    local_id = local["id"]
    local_uuid = conn.execute("SELECT uuid FROM tasks WHERE id = ?", (local_id,)).fetchone()["uuid"]
    conn.close()

    incoming_uuid = "d0f4d83f-e335-45f6-a622-fb24c777bf43"
    payload = {
        "id": local_id,  # same friendly id, different task
        "uuid": incoming_uuid,
        "title": "Conflicting remote identity",
        "project": "proj",
        "updated_at": (datetime.now() + timedelta(seconds=1)).isoformat(),
    }
    sync.next_cursor = 8
    sync.remote_entries = [
        SimpleNamespace(source_id=incoming_uuid, content=json.dumps(payload), is_deleted=False)
    ]

    result = CliRunner().invoke(main, ["list", "--global"], env=env)

    assert result.exit_code == 0, result.output
    # Pull completed: cursor advanced and push is no longer blocked.
    assert _state(db_path, "sync_cursor") == "8"
    assert _state(db_path, "auto_sync_push_blocked") == "false"

    verify = get_connection(db_path)
    try:
        # The collision was recorded for reconcile.
        raw = cloud._get_cloud_state(verify, "id_collisions")
        recorded = json.loads(raw)
        assert any(c["id"] == local_id and c["incoming_uuid"] == incoming_uuid for c in recorded)
        # The local task keeps its identity; the incoming row was NOT inserted.
        row = verify.execute("SELECT uuid FROM tasks WHERE id = ?", (local_id,)).fetchone()
        assert row["uuid"] == local_uuid
        assert (
            verify.execute(
                "SELECT COUNT(*) AS c FROM tasks WHERE uuid = ?", (incoming_uuid,)
            ).fetchone()["c"]
            == 0
        )
    finally:
        verify.close()


def test_local_only_delete_does_not_create_or_retain_cloud_state(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "local.db"
    conn = get_connection(db_path)
    init_db(conn)
    create_project(conn, "proj", "pr")
    task = create_task_with_next_id(conn, "Truly delete me", "proj")

    assert delete_task(conn, task["id"]) is True

    table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cloud_deletes'"
    ).fetchone()
    assert table is None
    conn.close()


def test_cloud_delete_journal_retains_identifiers_not_content(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "cloud.db"
    conn = get_connection(db_path)
    init_db(conn)
    create_project(conn, "proj", "pr")
    task = create_task_with_next_id(conn, "Sensitive deleted body", "proj")
    cloud._ensure_cloud_tables(conn)

    assert delete_task(conn, task["id"]) is True

    journal = conn.execute("SELECT * FROM cloud_deletes").fetchone()
    assert journal["task_uuid"] == task["uuid"]
    assert journal["task_id"] == task["id"]
    assert journal["snapshot"] is None
    conn.close()


def test_delete_tree_is_selected_while_holding_write_lock(tmp_path: Path) -> None:
    db_path = tmp_path / "concurrent.db"
    conn = get_connection(db_path)
    init_db(conn)
    create_project(conn, "proj", "pr")
    parent = create_task_with_next_id(conn, "Parent", "proj")
    child = create_task_with_next_id(conn, "Child", "proj", parent_id=parent["id"])
    cloud._ensure_cloud_tables(conn)
    conn.close()

    selecting_tree = threading.Event()
    release_delete = threading.Event()
    worker_errors: list[Exception] = []

    def delete_in_thread() -> None:
        worker_conn = get_connection(db_path)

        def trace(statement: str) -> None:
            if statement.lstrip().upper().startswith("WITH RECURSIVE"):
                selecting_tree.set()
                release_delete.wait(2)

        worker_conn.set_trace_callback(trace)
        try:
            delete_task(worker_conn, parent["id"])
        except Exception as exc:  # pragma: no cover - assertion reports detail
            worker_errors.append(exc)
        finally:
            worker_conn.close()

    thread = threading.Thread(target=delete_in_thread)
    thread.start()
    assert selecting_tree.wait(2)

    contender = get_connection(db_path)
    contender.execute("PRAGMA busy_timeout = 100")
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        contender.execute("UPDATE tasks SET parent_id = NULL WHERE id = ?", (child["id"],))
        contender.commit()
    contender.close()
    release_delete.set()
    thread.join(2)

    assert not thread.is_alive()
    assert worker_errors == []
    conn = get_connection(db_path)
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
    tombstones = conn.execute("SELECT task_id FROM cloud_deletes").fetchall()
    assert {row["task_id"] for row in tombstones} == {parent["id"], child["id"]}
    conn.close()


def test_pull_success_does_not_reset_push_backoff(auto_env: AutoEnv) -> None:
    db_path, _env, _sync = auto_env
    conn = get_connection(db_path)
    cloud._record_auto_failure(conn, "push", RuntimeError("outbound down"))
    cloud._record_auto_success(conn, "pull")

    assert cloud._get_cloud_state(conn, "auto_sync_push_retry_count") == "1"
    assert cloud._get_cloud_state(conn, "auto_sync_last_failure_phase") == "push"
    assert cloud._get_cloud_state(conn, "auto_sync_last_error") == "outbound down"
    conn.close()


def test_automatic_push_is_limited_to_one_request(auto_env: AutoEnv) -> None:
    db_path, env, sync = auto_env
    conn = get_connection(db_path)
    cloud._set_cloud_state(conn, "auto_sync_last_pull_at", datetime.now().isoformat())
    for index in range(101):
        create_task_with_next_id(conn, f"Backlog {index}", "proj")
    conn.close()

    result = CliRunner().invoke(main, ["list", "--global"], env=env)

    assert result.exit_code == 0
    assert sync.push_calls == []
    assert _state(db_path, "auto_sync_push_retry_count") == "1"
    assert "bloon cloud push" in _state(db_path, "auto_sync_last_error")


def test_status_reports_unsupported_lock_platform(
    auto_env: AutoEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, _env, _sync = auto_env
    monkeypatch.setenv("BLOON_AUTO_SYNC", "1")
    original_find_spec = cloud.importlib.util.find_spec
    monkeypatch.setattr(
        cloud.importlib.util,
        "find_spec",
        lambda name: None if name == "fcntl" else original_find_spec(name),
    )
    conn = get_connection(db_path)

    assert cloud.automatic_sync_status(conn) == (
        False,
        "automatic sync is unsupported on this platform",
    )
    conn.close()


def test_installed_valt_accepts_automatic_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Skips instead of failing when the optional cloud dependency is absent
    # (the common case off the maintainer's machine and in CI).
    valt_client = pytest.importorskip("valt.client")
    PullResponse = valt_client.PullResponse

    config_path = tmp_path / "cloud.json"
    config_path.write_text(json.dumps({"server_url": "http://valt.test", "api_key": "secret"}))
    monkeypatch.setattr(cloud, "CLOUD_CONFIG_PATH", config_path)
    client = cloud._get_automatic_valt_client()
    with client:
        pass
    page = PullResponse(entries=[], next_cursor=7, has_more=True)
    assert page.next_cursor == 7
    assert page.has_more is True


def test_partial_pull_blocks_push_until_remote_tail_is_reconciled(
    auto_env: AutoEnv,
) -> None:
    db_path, env, sync = auto_env
    conn = get_connection(db_path)
    local = create_task_with_next_id(conn, "Stale local title", "proj")
    remote_payload = dict(local)
    remote_payload["title"] = "Newer remote title"
    remote_payload["updated_at"] = (datetime.now() + timedelta(seconds=2)).isoformat()
    conn.close()

    first_page = [
        SimpleNamespace(
            source_id=f"00000000-0000-0000-0000-{index:012d}",
            content="{}",
            is_deleted=True,
        )
        for index in range(100)
    ]
    sync.pages = [
        SimpleNamespace(entries=first_page, next_cursor=100, has_more=True),
        SimpleNamespace(
            entries=[
                SimpleNamespace(
                    source_id=local["uuid"],
                    content=json.dumps(remote_payload),
                    is_deleted=False,
                )
            ],
            next_cursor=101,
            has_more=False,
        ),
    ]

    first = CliRunner().invoke(main, ["list", "--global"], env=env)

    assert first.exit_code == 0, first.output
    assert sync.pull_calls == 1
    assert sync.push_calls == []
    assert _state(db_path, "sync_cursor") == "100"
    assert _state(db_path, "auto_sync_push_blocked") == "true"
    assert _state(db_path, "auto_sync_last_pull_at") is None

    second = CliRunner().invoke(main, ["list", "--global"], env=env)

    assert second.exit_code == 0, second.output
    assert sync.pull_calls == 2
    # The newer remote row replaced the local one; it is not echoed back.
    assert sync.push_calls == []
    assert _state(db_path, "sync_cursor") == "101"
    assert _state(db_path, "auto_sync_push_blocked") == "false"
    conn = get_connection(db_path)
    assert get_task(conn, local["id"])["title"] == "Newer remote title"
    conn.close()


def test_pull_defers_child_link_until_parent_arrives_on_later_page(
    auto_env: AutoEnv,
) -> None:
    db_path, env, sync = auto_env
    now = datetime.now().isoformat()
    parent = {
        "id": "pr-20",
        "uuid": "00000000-0000-0000-0000-000000000020",
        "title": "Remote parent",
        "project": "proj",
        "status": "open",
        "priority": 2,
        "created_at": now,
        "updated_at": now,
    }
    child = {
        "id": "pr-21",
        "uuid": "00000000-0000-0000-0000-000000000021",
        "title": "Remote child",
        "project": "proj",
        "status": "open",
        "priority": 2,
        "parent_id": parent["id"],
        "created_at": now,
        "updated_at": now,
    }
    sync.pages = [
        SimpleNamespace(
            entries=[
                SimpleNamespace(
                    source_id=child["uuid"],
                    content=json.dumps(child),
                    is_deleted=False,
                )
            ],
            next_cursor=1,
            has_more=True,
        ),
        SimpleNamespace(
            entries=[
                SimpleNamespace(
                    source_id=parent["uuid"],
                    content=json.dumps(parent),
                    is_deleted=False,
                )
            ],
            next_cursor=2,
            has_more=False,
        ),
    ]

    first = CliRunner().invoke(main, ["list", "--global"], env=env)

    assert first.exit_code == 0, first.output
    conn = get_connection(db_path)
    assert get_task(conn, child["id"])["parent_id"] is None
    pending = conn.execute(
        "SELECT parent_id FROM cloud_pending_parents WHERE task_uuid = ?",
        (child["uuid"],),
    ).fetchone()
    assert pending["parent_id"] == parent["id"]
    conn.close()

    second = CliRunner().invoke(main, ["list", "--global"], env=env)

    assert second.exit_code == 0, second.output
    conn = get_connection(db_path)
    pulled_child = get_task(conn, child["id"])
    assert pulled_child["parent_id"] == parent["id"]
    assert pulled_child["updated_at"] == child["updated_at"]
    assert conn.execute("SELECT * FROM cloud_pending_parents").fetchall() == []
    conn.close()


def test_failed_pull_blocks_post_command_push_until_pull_recovers(
    auto_env: AutoEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, env, sync = auto_env
    clock = [datetime.now()]
    monkeypatch.setattr(cloud, "_auto_now", lambda: clock[0])
    sync.fail_pull = True

    created = CliRunner().invoke(main, ["add", "Created while pull is down", "-p", "proj"], env=env)

    assert created.exit_code == 0, created.output
    assert sync.push_calls == []
    assert _state(db_path, "auto_sync_push_blocked") == "true"

    sync.fail_pull = False
    clock[0] += timedelta(seconds=6)
    recovered = CliRunner().invoke(main, ["list", "--global"], env=env)

    assert recovered.exit_code == 0, recovered.output
    assert sync.pull_calls == 2
    assert sync.push_calls
    assert _state(db_path, "auto_sync_push_blocked") == "false"


@pytest.mark.parametrize(
    ("offset", "expected"),
    [
        (timedelta(0), "just now"),
        (-timedelta(seconds=1), "1 second ago"),
        (-timedelta(seconds=3), "3 seconds ago"),
        (-timedelta(minutes=2), "2 minutes ago"),
        (-timedelta(hours=1), "1 hour ago"),
        (-timedelta(days=8), "1 week ago"),
        (timedelta(seconds=5), "in 5 seconds"),
        (timedelta(minutes=2), "in 2 minutes"),
    ],
)
def test_format_relative_datetime(offset: timedelta, expected: str) -> None:
    now = datetime(2026, 8, 3, 13, 49, 15)
    value = (now + offset).isoformat()

    assert cloud._format_relative_datetime(value, now) == expected


def test_format_relative_datetime_preserves_sentinels_and_invalid_values() -> None:
    assert cloud._format_relative_datetime("never") == "never"
    assert cloud._format_relative_datetime("none") == "none"
    assert cloud._format_relative_datetime("not-a-time") == "not-a-time"


def test_cloud_status_displays_relative_activity_and_retry_times(
    auto_env: AutoEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, env, sync = auto_env
    now = datetime(2026, 8, 3, 13, 49, 15)
    conn = get_connection(db_path)
    cloud._set_cloud_state(conn, "last_push_at", (now - timedelta(seconds=3)).isoformat())
    cloud._set_cloud_state(conn, "last_pull_at", (now - timedelta(minutes=2)).isoformat())
    cloud._set_cloud_state(
        conn, "auto_sync_last_attempt_at", (now - timedelta(seconds=1)).isoformat()
    )
    cloud._set_cloud_state(
        conn, "auto_sync_last_success_at", (now - timedelta(seconds=3)).isoformat()
    )
    cloud._set_cloud_state(conn, "auto_sync_pull_retry_count", "1")
    cloud._set_cloud_state(
        conn, "auto_sync_pull_next_retry_at", (now + timedelta(seconds=5)).isoformat()
    )
    conn.close()
    monkeypatch.setattr(cloud, "_auto_now", lambda: now)
    monkeypatch.setattr(cloud, "_get_valt_client", lambda: FakeClient(sync))

    result = CliRunner().invoke(main, ["cloud", "status"], env=env)

    assert result.exit_code == 0, result.output
    assert "3 seconds ago" in result.output
    assert "2 minutes ago" in result.output
    assert "1 second ago" in result.output
    assert "in 5 seconds" in result.output
    assert "2026-08-03T13:49" not in result.output


def test_tombstone_invalidates_stored_collision_record(auto_env: AutoEnv) -> None:
    """A remote tombstone supersedes a stored collision snapshot for that uuid,
    even while the task is absent locally, so a deleted task cannot be
    resurrected later by replay/reconcile."""
    db_path, env, sync = auto_env
    conn = get_connection(db_path)
    cloud._set_cloud_state(conn, "sync_cursor", "0")
    incoming_uuid = "00000000-0000-4000-8000-000000000001"
    # Local A owns pr-1; a stored collision snapshot exists for remote B on pr-1.
    local_a = create_task_with_next_id(conn, "Local A", "proj")
    cloud._set_cloud_state(
        conn,
        "id_collisions",
        json.dumps(
            [
                {
                    "id": local_a["id"],
                    "incoming_uuid": incoming_uuid,
                    "local_uuid": "a-uuid",
                    "incoming_title": "Remote B",
                    "incoming_task": {
                        "id": local_a["id"],
                        "uuid": incoming_uuid,
                        "title": "Remote B",
                        "project": "proj",
                    },
                }
            ]
        ),
    )
    conn.close()

    # B is deleted remotely while absent locally.
    sync.next_cursor = 1
    sync.remote_entries = [SimpleNamespace(source_id=incoming_uuid, content="", is_deleted=True)]

    result = CliRunner().invoke(main, ["list", "--global"], env=env)
    assert result.exit_code == 0, result.output

    verify = get_connection(db_path)
    try:
        # The tombstone removed the stored snapshot: nothing left to resurrect.
        assert cloud._load_id_collision_records(verify) == []
        # Local A untouched.
        assert get_task(verify, local_a["id"]) is not None
    finally:
        verify.close()


def _remote_task(n: int, updated_at: str, title: str | None = None) -> SimpleNamespace:
    uuid = f"00000000-0000-4000-8000-{n:012d}"
    payload = {
        "id": f"pr-{1000 + n}",
        "uuid": uuid,
        "title": title or f"Remote task {n}",
        "project": "proj",
        "status": "open",
        "updated_at": updated_at,
    }
    return SimpleNamespace(source_id=uuid, content=json.dumps(payload), is_deleted=False)


def test_large_pulled_batch_does_not_wedge_automatic_push(auto_env: AutoEnv) -> None:
    """[behavioral:new] Rows a pull applies are not local changes.

    A peer's bulk edit (more rows than the automatic push limit) arrives with
    timestamps after this machine's push watermark. Those rows used to count as
    pending, so the next automatic push refused the backlog and stayed wedged.
    """
    db_path, env, sync = auto_env
    later = (datetime.now() + timedelta(seconds=5)).isoformat()
    sync.remote_entries = [_remote_task(n, later) for n in range(1, 151)]
    sync.next_cursor = 150

    result = CliRunner().invoke(main, ["list", "--global"], env=env)
    assert result.exit_code == 0, result.output

    conn = get_connection(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 150
        assert not cloud._has_pending_auto_push(conn)
        assert cloud._get_cloud_state(conn, "auto_sync_last_error") in (None, "")
        assert sync.push_calls == []
    finally:
        conn.close()


def test_local_edit_after_pull_is_still_pushed(auto_env: AutoEnv) -> None:
    """[behavioral:new] A local edit to a pulled row restamps it as pending."""
    db_path, _env, sync = auto_env
    later = (datetime.now() + timedelta(seconds=5)).isoformat()
    sync.remote_entries = [_remote_task(1, later), _remote_task(2, later)]
    sync.next_cursor = 2
    conn = get_connection(db_path)
    try:
        cloud._automatic_pull_once(conn)
        assert not cloud._has_pending_auto_push(conn)
        conn.execute("UPDATE tasks SET title = ? WHERE id = ?", ("Edited here", "pr-1001"))
        conn.commit()
        assert cloud._has_local_changes(conn, "pr-1001")
        assert not cloud._has_local_changes(conn, "pr-1002")
        assert cloud._automatic_push_once(conn) == 1
        pushed = json.loads(sync.push_calls[0][0].content)
        assert pushed["title"] == "Edited here"
        assert not cloud._has_local_changes(conn, "pr-1002")
    finally:
        conn.close()


def test_newer_remote_over_pulled_row_logs_no_false_conflict(auto_env: AutoEnv) -> None:
    """[behavioral:new] Replacing a row this machine only pulled is not a conflict."""
    db_path, _env, sync = auto_env
    first = (datetime.now() + timedelta(seconds=5)).isoformat()
    second = (datetime.now() + timedelta(seconds=10)).isoformat()
    conn = get_connection(db_path)
    try:
        sync.remote_entries = [_remote_task(1, first)]
        sync.next_cursor = 1
        cloud._automatic_pull_once(conn)
        sync.remote_entries = [_remote_task(1, second, title="Renamed on the peer")]
        sync.next_cursor = 2
        cloud._automatic_pull_once(conn)
        assert conn.execute("SELECT title FROM tasks WHERE id = 'pr-1001'").fetchone()[0] == (
            "Renamed on the peer"
        )
        assert conn.execute("SELECT COUNT(*) FROM cloud_conflicts").fetchone()[0] == 0
    finally:
        conn.close()


def test_manual_push_clears_refused_automatic_backlog_state(
    auto_env: AutoEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[behavioral:new] Draining a refused backlog by hand resets automatic push state."""
    db_path, env, sync = auto_env
    monkeypatch.setattr(cloud, "_get_valt_client", lambda: FakeClient(sync))
    conn = get_connection(db_path)
    create_task_with_next_id(conn, "Local work", "proj")
    cloud._record_auto_failure(conn, "push", RuntimeError("automatic backlog is 311 entries"))
    conn.close()

    result = CliRunner().invoke(main, ["cloud", "push"], env={**env, "BLOON_AUTO_SYNC": "0"})
    assert result.exit_code == 0, result.output

    assert _state(db_path, "auto_sync_last_error") == ""
    assert _state(db_path, "auto_sync_push_retry_count") == "0"
    assert _state(db_path, "auto_sync_push_next_retry_at") == ""


def test_done_json_keeps_automatic_collision_diagnostic_out_of_error(auto_env: AutoEnv) -> None:
    db_path, env, sync = auto_env
    with get_connection(db_path) as conn:
        local = create_task_with_next_id(conn, "Local task", "proj")
    sync.remote_entries = [
        FakeEntry(
            source_id="00000000-0000-4000-8000-000000000001",
            is_deleted=False,
            content=json.dumps({"id": local["id"], "title": "Other task", "project": "proj"}),
        )
    ]

    result = CliRunner().invoke(main, ["done", "pr-999", "--json"], env=env)

    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    assert "pr-999" in json.loads(result.stderr)["error"]
    with get_connection(db_path) as conn:
        assert len(cloud._load_id_collision_records(conn)) == 1


def test_invalid_automatic_page_keeps_guard_and_holds_push_until_retry(
    auto_env: AutoEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, env, sync = auto_env
    clock = [datetime.now()]
    monkeypatch.setattr(cloud, "_auto_now", lambda: clock[0])
    with get_connection(db_path) as conn:
        cloud._set_cloud_state(conn, "sync_cursor", "7")
        cloud._set_cloud_state(conn, "auto_sync_push_blocked", "false")
    remote_uuid = "00000000-0000-4000-8000-000000000001"
    remote = {"id": "pr-99", "title": "Remote task", "project": "proj", "status": 7}
    sync.next_cursor = 9
    sync.remote_entries = [
        FakeEntry(source_id=remote_uuid, is_deleted=False, content=json.dumps(remote))
    ]

    created = CliRunner().invoke(main, ["add", "Local task", "-p", "proj", "--json"], env=env)

    assert created.exit_code == 0, created.output
    assert created.stderr == ""
    assert json.loads(created.stdout)["title"] == "Local task"
    assert sync.push_calls == []
    assert _state(db_path, "sync_cursor") == "7"
    assert _state(db_path, "bootstrapped") == "true"
    assert _state(db_path, "auto_sync_push_blocked") == "false"
    assert _state(db_path, "auto_sync_pull_retry_count") == "1"

    remote["status"] = "open"
    sync.remote_entries[0].content = json.dumps(remote)
    clock[0] += timedelta(seconds=6)
    result = CliRunner().invoke(main, ["list", "--global", "--json"], env=env)

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert _state(db_path, "sync_cursor") == "9"
    assert sync.push_calls
