"""Cloud task sync never loses local work or skips edits.

Covers remote parent tombstones over unsynced descendants, all-or-nothing
batch application, the persisted pull requirement after a rejected pull,
structural payload validation, timestamp ordering and push watermarks.
Every client here is an in-process fake; no Valt server is contacted.
"""

import json
import os
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from bloon.cli import cloud, main
from bloon.cli.common import focus_cache_path, read_log_entries, refresh_focus_cache
from bloon.db import (
    add_comment,
    create_project,
    create_task_with_next_id,
    get_connection,
    get_task,
    init_db,
    set_focus,
)

FIRST_UUID = "00000000-0000-4000-8000-000000000011"
SECOND_UUID = "00000000-0000-4000-8000-000000000012"
BAD_UUID = "00000000-0000-4000-8000-000000000013"

LATER = (datetime.now() + timedelta(hours=1)).isoformat()


class FakeEntry:
    def __init__(self, **values: object) -> None:
        self.__dict__.update(values)


def _entry(uuid: str, payload: dict | str | None = None) -> SimpleNamespace:
    if payload is None:
        return SimpleNamespace(source_id=uuid, content="{}", is_deleted=True)
    content = payload if isinstance(payload, str) else json.dumps(payload)
    return SimpleNamespace(source_id=uuid, content=content, is_deleted=False)


class FakeSync:
    """One fake serving both the manual and the automatic client shapes."""

    def __init__(self) -> None:
        self.entries: list[SimpleNamespace] = []
        self.next_cursor = 9
        self.pushed: list[list[FakeEntry]] = []

    def pull_all(self, **_kwargs: object) -> tuple[list[SimpleNamespace], int]:
        return list(self.entries), self.next_cursor

    def pull(self, **kwargs: object) -> SimpleNamespace:
        if kwargs.get("kinds") == [cloud.KIND]:
            return SimpleNamespace(
                entries=list(self.entries), next_cursor=self.next_cursor, has_more=False
            )
        return SimpleNamespace(entries=[], next_cursor=0, has_more=False)

    def push(self, entries: list[FakeEntry]) -> SimpleNamespace:
        self.pushed.append(entries)
        return SimpleNamespace(created=len(entries), updated=0, skipped=0, deleted=0)


class FakeClient:
    def __init__(self, sync: FakeSync) -> None:
        self.sync = sync

    def __enter__(self) -> "FakeClient":
        return self

    def __exit__(self, *_args: object) -> bool:
        return False


Peer = tuple[Path, FakeSync]


@pytest.fixture
def peer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Peer:
    """A bootstrapped peer with a clear push guard and a configured cloud."""
    db_path = tmp_path / "peer.db"
    config_path = tmp_path / "cloud.json"
    config_path.write_text(json.dumps({"server_url": "http://valt.test", "api_key": "secret"}))
    monkeypatch.setattr(cloud, "CLOUD_CONFIG_PATH", config_path)
    conn = get_connection(db_path)
    init_db(conn)
    create_project(conn, "project", "pd")
    create_project(conn, "other", "ot")
    cloud._ensure_cloud_tables(conn)
    cloud._set_cloud_state(conn, "sync_cursor", "7")
    cloud._set_cloud_state(conn, "bootstrapped", "true")
    cloud._set_cloud_state(conn, "auto_sync_push_blocked", "false")
    cloud._set_cloud_state(conn, "push_watermark", "2000-01-01T00:00:00.000")
    conn.close()
    sync = FakeSync()
    monkeypatch.setattr(cloud, "_get_valt_client", lambda: FakeClient(sync))
    monkeypatch.setattr(cloud, "_get_automatic_valt_client", lambda: FakeClient(sync))
    original_require = cloud._require_valt
    monkeypatch.setattr(
        cloud,
        "_require_valt",
        lambda symbol="Valt": FakeEntry if symbol == "Entry" else original_require(symbol),
    )
    monkeypatch.setenv("BLOON_DB_PATH", str(db_path))
    monkeypatch.setenv("BLOON_AUTO_SYNC", "0")
    return db_path, sync


def _mark_all_pushed(conn) -> None:
    """Make every existing row read as already pushed; later edits are pending."""
    conn.execute("UPDATE tasks SET updated_at = '2001-01-01T00:00:00.000'")
    conn.commit()
    cloud._mark_pushed(conn, "2002-01-01T00:00:00.000")


def _pull(conn, mode: str) -> None:
    if mode == "automatic":
        cloud._automatic_pull_once(conn)
    else:
        cloud._pull(conn, full=False)


def _state(conn, key: str) -> str | None:
    return cloud._get_cloud_state(conn, key)


def _pending_ids(conn) -> set[str]:
    watermark = cloud._get_cloud_state(conn, "push_watermark")
    rows = conn.execute(f"SELECT id FROM tasks WHERE {cloud._LOCALLY_CHANGED}", (watermark,))
    return {row["id"] for row in rows}


def _pushed_titles(sync: FakeSync) -> list[str]:
    return [
        json.loads(entry.content)["title"]
        for batch in sync.pushed
        for entry in batch
        if not entry.is_deleted
    ]


# ---------------------------------------------------------------------------
# 1. A remote parent tombstone keeps descendants that have no tombstone
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["manual", "automatic"])
def test_parent_tombstone_detaches_unsynced_child(peer: Peer, mode: str) -> None:
    db_path, sync = peer
    conn = get_connection(db_path)
    parent = create_task_with_next_id(conn, "Parent", "project")
    child = create_task_with_next_id(conn, "Local child", "project", parent_id=parent["id"])
    add_comment(conn, child["id"], "Unsent note")
    _mark_all_pushed(conn)
    sync.entries = [_entry(parent["uuid"])]

    _pull(conn, mode)

    assert get_task(conn, parent["id"]) is None
    kept = get_task(conn, child["id"])
    assert kept is not None and kept["parent_id"] is None
    bodies = [r["body"] for r in conn.execute("SELECT body FROM task_comments")]
    assert bodies == ["Unsent note"]
    # The detachment is a local edit, so peers learn the child's new root.
    assert _pending_ids(conn) == {child["id"]}
    assert _state(conn, "sync_cursor") == "9"
    conn.close()


@pytest.mark.parametrize("mode", ["manual", "automatic"])
def test_parent_tombstone_deletes_tombstoned_descendants_only(peer: Peer, mode: str) -> None:
    db_path, sync = peer
    conn = get_connection(db_path)
    parent = create_task_with_next_id(conn, "Parent", "project")
    known = create_task_with_next_id(conn, "Known child", "project", parent_id=parent["id"])
    grandchild = create_task_with_next_id(conn, "Grandchild", "project", parent_id=known["id"])
    local = create_task_with_next_id(conn, "Local child", "project", parent_id=parent["id"])
    _mark_all_pushed(conn)
    sync.entries = [_entry(parent["uuid"]), _entry(known["uuid"])]

    _pull(conn, mode)

    remaining = {
        row["id"]: row["parent_id"] for row in conn.execute("SELECT id, parent_id FROM tasks")
    }
    assert remaining == {grandchild["id"]: None, local["id"]: None}
    assert _pending_ids(conn) == {grandchild["id"], local["id"]}
    conn.close()


# ---------------------------------------------------------------------------
# 2. Explicit null timestamps are rejected; failed application is all-or-nothing
# ---------------------------------------------------------------------------


def test_decoder_rejects_explicit_null_updated_at() -> None:
    payload = {"id": "pd-30", "title": "Remote", "project": "project", "updated_at": None}
    with pytest.raises(cloud.InvalidRemoteTaskError, match="updated_at"):
        cloud._decode_remote_tasks([_entry(FIRST_UUID, payload)])
    del payload["updated_at"]
    assert cloud._decode_remote_tasks([_entry(FIRST_UUID, payload)]) == [payload]


@pytest.mark.parametrize("mode", ["manual", "automatic"])
def test_null_updated_at_batch_leaves_no_partial_application(peer: Peer, mode: str) -> None:
    db_path, sync = peer
    conn = get_connection(db_path)
    doomed = create_task_with_next_id(conn, "Deleted remotely", "project")
    kept = create_task_with_next_id(conn, "Original title", "project")
    _mark_all_pushed(conn)
    sync.entries = [
        _entry(doomed["uuid"]),
        _entry(
            kept["uuid"],
            {"id": kept["id"], "title": "Replaced", "project": "project", "updated_at": None},
        ),
    ]

    if mode == "automatic":
        with pytest.raises(cloud.InvalidRemoteTaskError):
            cloud._automatic_pull_once(conn)
    else:
        with pytest.raises(Exception, match="updated_at"):
            cloud._pull(conn, full=False)

    assert get_task(conn, doomed["id"]) is not None
    assert get_task(conn, kept["id"])["title"] == "Original title"
    assert _state(conn, "sync_cursor") == "7"
    conn.close()


@pytest.mark.parametrize("mode", ["manual", "automatic"])
def test_failed_application_rolls_back_whole_batch(
    peer: Peer, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, sync = peer
    conn = get_connection(db_path)
    doomed = create_task_with_next_id(conn, "Deleted remotely", "project")
    kept = create_task_with_next_id(conn, "Original title", "project")
    _mark_all_pushed(conn)
    sync.entries = [
        _entry(doomed["uuid"]),
        _entry(FIRST_UUID, {"id": "pd-40", "title": "Inserted", "project": "project"}),
        _entry(
            kept["uuid"],
            {"id": kept["id"], "title": "Replaced", "project": "project", "updated_at": LATER},
        ),
    ]
    calls = 0
    original = cloud._record_remote_applied

    def fail_on_update(conn, task_uuid, parent_uuid=None):
        nonlocal calls
        calls += 1
        if task_uuid == kept["uuid"]:
            raise RuntimeError("injected application failure")
        original(conn, task_uuid, parent_uuid)

    monkeypatch.setattr(cloud, "_record_remote_applied", fail_on_update)
    conn.close()

    if mode == "automatic":
        monkeypatch.setenv("BLOON_AUTO_SYNC", "1")
        cloud._run_automatic_sync("pull")
    else:
        with pytest.raises(RuntimeError, match="injected"):
            cloud._pull(get_connection(db_path), full=False)

    conn = get_connection(db_path)
    assert calls >= 2
    titles = sorted(row["title"] for row in conn.execute("SELECT title FROM tasks"))
    assert titles == ["Deleted remotely", "Original title"]
    assert _state(conn, "sync_cursor") == "7"
    assert conn.execute("SELECT COUNT(*) FROM cloud_conflicts").fetchone()[0] == 0
    if mode == "automatic":
        assert "injected" in (_state(conn, "auto_sync_last_error") or "")
        assert _state(conn, "auto_sync_push_blocked") == "true"
    conn.close()


# ---------------------------------------------------------------------------
# 3. A rejected pull requires a successful pull before any push
# ---------------------------------------------------------------------------


def _reject_newer_remote(conn, sync: FakeSync) -> dict:
    task = create_task_with_next_id(conn, "Old local title", "project")
    _mark_all_pushed(conn)
    sync.entries = [
        _entry(
            task["uuid"],
            {"id": task["id"], "title": "Newer remote", "project": "project", "updated_at": LATER},
        ),
        _entry(BAD_UUID, "{not-json"),
    ]
    return task


@pytest.mark.parametrize("args", [[], ["--all"], ["--all", "-p", "project"]])
def test_rejected_manual_pull_blocks_manual_push(peer: Peer, args: list[str]) -> None:
    db_path, sync = peer
    conn = get_connection(db_path)
    _reject_newer_remote(conn, sync)
    conn.close()

    pulled = CliRunner().invoke(main, ["cloud", "pull"])
    assert pulled.exit_code == 1, pulled.output
    pushed = CliRunner().invoke(main, ["cloud", "push", *args])

    assert pushed.exit_code == 1, pushed.output
    assert "rejected remote task content" in " ".join(pushed.stderr.split())
    assert sync.pushed == []
    conn = get_connection(db_path)
    # The existing guard and bootstrap values are untouched by the rejection.
    assert _state(conn, "auto_sync_push_blocked") == "false"
    assert _state(conn, "bootstrapped") == "true"
    assert _state(conn, "pull_required") == "true"
    conn.close()


def test_rejected_automatic_pull_blocks_both_pushes(
    peer: Peer, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, sync = peer
    conn = get_connection(db_path)
    task = _reject_newer_remote(conn, sync)
    conn.execute("UPDATE tasks SET title = 'Edited locally' WHERE id = ?", (task["id"],))
    conn.commit()
    conn.close()
    monkeypatch.setenv("BLOON_AUTO_SYNC", "1")

    cloud._run_automatic_sync("pull")
    conn = get_connection(db_path)
    # Even once the retry backoff is cleared, the requirement still holds.
    cloud._record_auto_success(conn, "pull")
    conn.close()
    cloud._run_automatic_sync("push")
    manual = CliRunner().invoke(main, ["cloud", "push", "--all"])

    assert manual.exit_code == 1, manual.output
    assert sync.pushed == []


def test_successful_pull_clears_pull_requirement(peer: Peer) -> None:
    db_path, sync = peer
    conn = get_connection(db_path)
    task = _reject_newer_remote(conn, sync)
    conn.close()
    assert CliRunner().invoke(main, ["cloud", "pull"]).exit_code == 1

    sync.entries = sync.entries[:1]
    pulled = CliRunner().invoke(main, ["cloud", "pull"])
    assert pulled.exit_code == 0, pulled.output
    pushed = CliRunner().invoke(main, ["cloud", "push", "--all"])

    assert pushed.exit_code == 0, pushed.output
    assert _pushed_titles(sync) == ["Newer remote"]
    conn = get_connection(db_path)
    assert get_task(conn, task["id"])["title"] == "Newer remote"
    assert _state(conn, "pull_required") != "true"
    conn.close()


# ---------------------------------------------------------------------------
# 6. Structural validation: parent identity, cycles, sequence range, lists
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("extra", "match"),
    [
        ({"parent_uuid": FIRST_UUID}, "own"),
        ({"parent_id": "pd-30"}, "own"),
        ({"id": f"pd-{2**63 - 1}"}, "sequence"),
        ({"parent_id": f"pd-{10**30}"}, "sequence"),
        ({"blocked_by": ["first,second"]}, "blocked_by"),
        ({"tags": ["one,two"]}, "tags"),
        ({"tags": [""]}, "tags"),
    ],
)
def test_decoder_rejects_structurally_unsafe_fields(extra: dict, match: str) -> None:
    payload = {"id": "pd-30", "title": "Remote", "project": "project", **extra}
    with pytest.raises(cloud.InvalidRemoteTaskError, match=match):
        cloud._decode_remote_tasks([_entry(FIRST_UUID, payload)])


def test_decoder_accepts_sequence_at_the_allocator_bound() -> None:
    from bloon.db import MAX_TASK_SEQUENCE

    payload = {"id": f"pd-{MAX_TASK_SEQUENCE}", "title": "Remote", "project": "project"}
    assert cloud._decode_remote_tasks([_entry(FIRST_UUID, payload)]) == [payload]


def test_allocator_still_works_after_highest_accepted_sequence(peer: Peer) -> None:
    from bloon.db import MAX_TASK_SEQUENCE

    db_path, sync = peer
    conn = get_connection(db_path)
    sync.entries = [
        _entry(
            FIRST_UUID, {"id": f"pd-{MAX_TASK_SEQUENCE}", "title": "Remote", "project": "project"}
        )
    ]
    cloud._pull(conn, full=False)
    created = create_task_with_next_id(conn, "Next local", "project")
    assert created["id"] == f"pd-{MAX_TASK_SEQUENCE + 1}"
    conn.close()


@pytest.mark.parametrize("mode", ["manual", "automatic"])
def test_self_parent_is_rejected_without_change(peer: Peer, mode: str) -> None:
    db_path, sync = peer
    conn = get_connection(db_path)
    sync.entries = [
        _entry(
            FIRST_UUID,
            {"id": "pd-30", "title": "Self", "project": "project", "parent_uuid": FIRST_UUID},
        )
    ]
    with pytest.raises(Exception, match="own"):
        _pull(conn, mode)
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
    assert _state(conn, "sync_cursor") == "7"
    assert _state(conn, "pull_required") == "true"
    conn.close()


def test_cycle_within_batch_is_rejected(peer: Peer) -> None:
    db_path, sync = peer
    conn = get_connection(db_path)
    sync.entries = [
        _entry(
            FIRST_UUID,
            {"id": "pd-30", "title": "A", "project": "project", "parent_uuid": SECOND_UUID},
        ),
        _entry(
            SECOND_UUID, {"id": "pd-31", "title": "B", "project": "project", "parent_id": "pd-30"}
        ),
    ]
    with pytest.raises(Exception, match="cycle"):
        cloud._pull(conn, full=False)
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
    conn.close()


@pytest.mark.parametrize("mode", ["manual", "automatic"])
def test_cycle_through_local_tasks_is_rejected(peer: Peer, mode: str) -> None:
    db_path, sync = peer
    conn = get_connection(db_path)
    top = create_task_with_next_id(conn, "Top", "project")
    middle = create_task_with_next_id(conn, "Middle", "project", parent_id=top["id"])
    _mark_all_pushed(conn)
    sync.entries = [
        _entry(
            top["uuid"],
            {
                "id": top["id"],
                "title": "Top",
                "project": "project",
                "parent_uuid": middle["uuid"],
                "updated_at": LATER,
            },
        )
    ]
    with pytest.raises(Exception, match="cycle"):
        _pull(conn, mode)
    assert get_task(conn, top["id"])["parent_id"] is None
    conn.close()


def test_reparent_without_cycle_is_accepted(peer: Peer) -> None:
    db_path, sync = peer
    conn = get_connection(db_path)
    first = create_task_with_next_id(conn, "First", "project")
    second = create_task_with_next_id(conn, "Second", "project", parent_id=first["id"])
    _mark_all_pushed(conn)
    # Swap the hierarchy in one batch: the final graph has no cycle.
    sync.entries = [
        _entry(
            second["uuid"],
            {"id": second["id"], "title": "Second", "project": "project", "updated_at": LATER},
        ),
        _entry(
            first["uuid"],
            {
                "id": first["id"],
                "title": "First",
                "project": "project",
                "parent_uuid": second["uuid"],
                "updated_at": LATER,
            },
        ),
    ]
    cloud._pull(conn, full=False)
    assert get_task(conn, first["id"])["parent_id"] == second["id"]
    assert get_task(conn, second["id"])["parent_id"] is None
    conn.close()


def test_list_fields_round_trip_through_storage(peer: Peer) -> None:
    db_path, sync = peer
    conn = get_connection(db_path)
    payload = {
        "id": "pd-30",
        "title": "Remote",
        "project": "project",
        "tags": ["first", "second"],
        "blocked_by": ["an external dependency"],
    }
    sync.entries = [_entry(FIRST_UUID, payload)]
    cloud._pull(conn, full=False)
    task = get_task(conn, "pd-30")
    entry = json.loads(cloud._task_to_entry(task, conn)["content"])
    assert (entry["tags"], entry["blocked_by"]) == (payload["tags"], payload["blocked_by"])
    conn.close()


# ---------------------------------------------------------------------------
# 7. Timestamp ordering and push watermarks
# ---------------------------------------------------------------------------


ZONES = ["America/Los_Angeles", "Asia/Tokyo"]


@pytest.fixture(params=ZONES)
def zone(request: pytest.FixtureRequest) -> Iterator[str]:
    """Run under a fixed local timezone; naive 'T' values depend on it."""
    previous = os.environ.get("TZ")
    os.environ["TZ"] = request.param
    time.tzset()
    try:
        yield request.param
    finally:
        if previous is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = previous
        time.tzset()


def _utc(value: str) -> str:
    instant = cloud._sync_instant(value)
    assert instant is not None
    return instant.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        # Trigger and isoformat output: naive with 'T' is local time.
        (
            "2026-01-10T09:00:00",
            {
                "America/Los_Angeles": "2026-01-10 17:00:00.000000",
                "Asia/Tokyo": "2026-01-10 00:00:00.000000",
            },
        ),
        (
            "2026-01-10T09:00:00.125",
            {
                "America/Los_Angeles": "2026-01-10 17:00:00.125000",
                "Asia/Tokyo": "2026-01-10 00:00:00.125000",
            },
        ),
        # CURRENT_TIMESTAMP output: naive with a space is UTC.
        ("2026-01-10 09:00:00", "2026-01-10 09:00:00.000000"),
        ("2026-01-10T09:00:00Z", "2026-01-10 09:00:00.000000"),
        ("2026-01-10T09:00:00+02:00", "2026-01-10 07:00:00.000000"),
        ("2026-01-10 09:00:00-05:00", "2026-01-10 14:00:00.000000"),
    ],
)
def test_sync_instant_reads_each_format(zone: str, value: str, expected: dict | str) -> None:
    assert _utc(value) == (expected[zone] if isinstance(expected, dict) else expected)


def test_sync_instant_rejects_unreadable_values() -> None:
    assert cloud._sync_instant("not a time") is None
    assert cloud._sync_instant("") is None
    assert cloud._sync_instant(None) is None


@pytest.mark.parametrize(
    ("local", "remote", "newer"),
    [
        # The review's case: 09:00 local is before 23:00 UTC in both zones.
        (
            "2026-01-10T09:00:00",
            "2026-01-10 23:00:00",
            {"America/Los_Angeles": True, "Asia/Tokyo": True},
        ),
        (
            "2026-01-10 23:00:00",
            "2026-01-10T09:00:00",
            {"America/Los_Angeles": False, "Asia/Tokyo": False},
        ),
        # 12:00 UTC against 09:00 local: the zone decides.
        (
            "2026-01-10 12:00:00",
            "2026-01-10T09:00:00",
            {"America/Los_Angeles": True, "Asia/Tokyo": False},
        ),
        ("2026-01-10T10:00:00+02:00", "2026-01-10T09:00:00+00:00", True),
        ("2026-01-10T09:00:00+00:00", "2026-01-10T10:00:00+02:00", False),
        ("2026-01-10T09:00:00.500", "2026-01-10T09:00:00.250", False),
        ("2026-01-10T09:00:00Z", "2026-01-10 09:00:00.001", True),
    ],
)
def test_remote_is_newer_compares_instants(
    zone: str, local: str, remote: str, newer: dict | bool
) -> None:
    expected = newer[zone] if isinstance(newer, dict) else newer
    assert cloud._remote_is_newer({"updated_at": local}, {"updated_at": remote}) is expected


WATERMARK = "2026-01-10T09:00:00.000"  # local: 17:00Z in Los Angeles, 00:00Z in Tokyo


@pytest.mark.parametrize(
    ("updated_at", "pending"),
    [
        ("2026-01-10T09:00:00.000", {"America/Los_Angeles": True, "Asia/Tokyo": True}),
        ("2026-01-10T08:59:59.999", {"America/Los_Angeles": False, "Asia/Tokyo": False}),
        ("2026-01-10 05:00:00", {"America/Los_Angeles": False, "Asia/Tokyo": True}),
        ("2026-01-10 20:00:00", {"America/Los_Angeles": True, "Asia/Tokyo": True}),
        ("2026-01-10T10:00:00+09:00", {"America/Los_Angeles": False, "Asia/Tokyo": True}),
        ("2026-01-10T18:00:00Z", {"America/Los_Angeles": True, "Asia/Tokyo": True}),
    ],
)
def test_push_watermark_compares_instants(
    peer: Peer, zone: str, updated_at: str, pending: dict
) -> None:
    db_path, _sync = peer
    conn = get_connection(db_path)
    task = create_task_with_next_id(conn, "Stored", "project")
    conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (updated_at, task["id"]))
    conn.commit()
    cloud._mark_pushed(conn, WATERMARK)
    assert (task["id"] in _pending_ids(conn)) is pending[zone]
    assert cloud._has_local_changes(conn, task["id"]) is pending[zone]
    assert cloud._has_pending_auto_push(conn) is pending[zone]
    conn.close()


@pytest.mark.parametrize(
    ("version", "kept"),
    [
        ("2026-01-10 05:00:00", {"America/Los_Angeles": False, "Asia/Tokyo": True}),
        ("2026-01-10T09:00:00.000", {"America/Los_Angeles": True, "Asia/Tokyo": True}),
        ("2026-01-10T10:00:00+09:00", {"America/Los_Angeles": False, "Asia/Tokyo": True}),
    ],
)
def test_pushed_versions_are_pruned_by_instant(
    peer: Peer, zone: str, version: str, kept: dict
) -> None:
    db_path, _sync = peer
    conn = get_connection(db_path)
    cloud._mark_rows_pushed(conn, [{"uuid": FIRST_UUID, "updated_at": version}])
    cloud._mark_pushed(conn, WATERMARK)
    rows = conn.execute("SELECT updated_at FROM cloud_pushed_versions").fetchall()
    assert ([row["updated_at"] for row in rows] == [version]) is kept[zone]
    conn.close()


def test_scoped_push_version_matches_exact_stored_text(peer: Peer, zone: str) -> None:
    """A sent version is matched by the stored text itself, whatever its format."""
    db_path, _sync = peer
    conn = get_connection(db_path)
    task = create_task_with_next_id(conn, "Stored", "project")
    conn.execute("UPDATE tasks SET updated_at = '2026-01-10 20:00:00' WHERE id = ?", (task["id"],))
    conn.commit()
    cloud._mark_pushed(conn, WATERMARK)
    assert task["id"] in _pending_ids(conn)
    cloud._mark_rows_pushed(conn, [get_task(conn, task["id"])])
    assert task["id"] not in _pending_ids(conn)
    conn.close()


@pytest.mark.parametrize("mode", ["manual", "automatic"])
def test_pull_applies_newer_edit_with_space_separator(peer: Peer, mode: str) -> None:
    db_path, sync = peer
    conn = get_connection(db_path)
    task = create_task_with_next_id(conn, "Local", "project")
    conn.execute("UPDATE tasks SET updated_at = '2026-01-10T09:00:00' WHERE id = ?", (task["id"],))
    conn.commit()
    sync.entries = [
        _entry(
            task["uuid"],
            {
                "id": task["id"],
                "title": "Remote",
                "project": "project",
                "updated_at": "2026-01-10 23:00:00",
            },
        )
    ]
    _pull(conn, mode)
    assert get_task(conn, task["id"])["title"] == "Remote"
    conn.close()


def test_automatic_push_captures_boundary_before_selection(
    peer: Peer, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, sync = peer
    conn = get_connection(db_path)
    sent = create_task_with_next_id(conn, "Sent", "project")
    late = create_task_with_next_id(conn, "Late", "project")
    _mark_all_pushed(conn)
    conn.execute("UPDATE tasks SET title = 'Sent edit' WHERE id = ?", (sent["id"],))
    conn.commit()

    # A strictly increasing clock makes the order of the boundary capture and
    # the concurrent edit observable.
    clock = iter(datetime(2100, 1, 1) + timedelta(seconds=n) for n in range(1000))
    monkeypatch.setattr(cloud, "_auto_now", lambda: next(clock))
    original_deletes = cloud._get_pending_deletes
    injected = False

    def edit_after_selection(c):
        nonlocal injected
        if not injected:
            injected = True
            stamp = cloud._push_watermark_boundary(cloud._auto_now())
            c.execute(
                "UPDATE tasks SET title = 'Late edit', updated_at = ? WHERE id = ?",
                (stamp, late["id"]),
            )
            c.commit()
        return original_deletes(c)

    monkeypatch.setattr(cloud, "_get_pending_deletes", edit_after_selection)
    sent_count = cloud._automatic_push_once(conn)
    monkeypatch.setattr(cloud, "_get_pending_deletes", original_deletes)

    assert injected
    assert sent_count == 1
    assert _pushed_titles(sync) == ["Sent edit"]
    # The edit landed after selection, so the advanced watermark must not hide it.
    assert cloud._has_pending_auto_push(conn)
    assert _pending_ids(conn) == {late["id"]}
    conn.close()


def test_project_scoped_push_keeps_other_projects_pending(peer: Peer) -> None:
    db_path, sync = peer
    conn = get_connection(db_path)
    _mark_all_pushed(conn)
    create_task_with_next_id(conn, "First project edit", "project")
    create_task_with_next_id(conn, "Other project edit", "other")
    conn.close()

    scoped = CliRunner().invoke(main, ["cloud", "push", "-p", "project"])
    assert scoped.exit_code == 0, scoped.output
    assert _pushed_titles(sync) == ["First project edit"]

    sync.pushed.clear()
    unscoped = CliRunner().invoke(main, ["cloud", "push"])
    assert unscoped.exit_code == 0, unscoped.output
    assert _pushed_titles(sync) == ["Other project edit"]

    sync.pushed.clear()
    again = CliRunner().invoke(main, ["cloud", "push"])
    assert again.exit_code == 0, again.output
    assert sync.pushed == []


def test_scoped_push_then_edit_is_still_pending(peer: Peer) -> None:
    db_path, sync = peer
    conn = get_connection(db_path)
    _mark_all_pushed(conn)
    task = create_task_with_next_id(conn, "Scoped", "project")
    conn.close()
    assert CliRunner().invoke(main, ["cloud", "push", "-p", "project"]).exit_code == 0

    conn = get_connection(db_path)
    conn.execute("UPDATE tasks SET title = 'Edited after push' WHERE id = ?", (task["id"],))
    conn.commit()
    assert _pending_ids(conn) == {task["id"]}
    conn.close()


# ---------------------------------------------------------------------------
# 10. Focus-cache failures during automatic pull stay out of JSON errors
# ---------------------------------------------------------------------------


def test_cache_failure_during_automatic_pull_stays_out_of_json_errors(
    peer: Peer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, sync = peer
    conn = get_connection(db_path)
    task = create_task_with_next_id(conn, "Focused", "project")
    root = tmp_path / "worktree"
    root.mkdir()
    set_focus(conn, root, task["id"])
    conn.commit()
    refresh_focus_cache(conn, root)
    assert focus_cache_path(root).exists()
    _mark_all_pushed(conn)
    conn.close()
    sync.entries = [_entry(task["uuid"])]

    def broken_cache(_root: object) -> None:
        raise OSError("cache directory is read-only")

    monkeypatch.setattr("bloon.cli.common.remove_focus_cache", broken_cache)
    monkeypatch.chdir(root)
    result = CliRunner().invoke(main, ["done", task["id"], "--json"], env={"BLOON_AUTO_SYNC": "1"})

    assert result.exit_code != 0
    assert result.stdout == ""
    document = json.loads(result.stderr)
    assert "error" in document
    logged = " ".join(entry.get("error", "") for entry in read_log_entries(limit=20))
    assert "cache directory is read-only" in logged
