"""Malformed remote task content stops both pull paths before any change.

Every client here is an in-process fake; no Valt server is contacted.
"""

import json
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from bloon.cli import cloud, main
from bloon.db import create_project, create_task_with_next_id, get_connection, init_db

GOOD_UUID = "00000000-0000-4000-8000-000000000001"
BAD_UUID = "00000000-0000-4000-8000-000000000002"
PARENT_UUID = "00000000-0000-4000-8000-000000000003"
CHILD_UUID = "00000000-0000-4000-8000-000000000004"
COLLIDING_UUID = "00000000-0000-4000-8000-000000000005"

LATER = (datetime.now() + timedelta(hours=1)).isoformat()

MALFORMED = {
    "not-json": "{not-json",
    "not-object": json.dumps(["pd-1", "Title"]),
    "missing-title": json.dumps({"id": "pd-30", "project": "project"}),
    "bad-tags": json.dumps({"id": "pd-30", "title": "Bad", "project": "project", "tags": 123}),
    "nested-scalar": json.dumps(
        {"id": "pd-30", "title": "Bad", "project": "project", "status": {"x": 1}}
    ),
}


def _entry(uuid: str, payload: dict | str | None = None) -> SimpleNamespace:
    if payload is None:
        return SimpleNamespace(source_id=uuid, content="{}", is_deleted=True)
    content = payload if isinstance(payload, str) else json.dumps(payload)
    return SimpleNamespace(source_id=uuid, content=content, is_deleted=False)


class ManualClient:
    """Fake for the manual path: one task batch, then empty content streams."""

    entries: list[SimpleNamespace] = []
    next_cursor = 0
    content_pulls = 0

    def __init__(self) -> None:
        self.sync = self

    def __enter__(self) -> "ManualClient":
        return self

    def __exit__(self, *args: object) -> bool:
        return False

    def pull_all(self, **kwargs: object) -> tuple[list[SimpleNamespace], int]:
        return list(type(self).entries), type(self).next_cursor

    def pull(self, **kwargs: object) -> SimpleNamespace:
        type(self).content_pulls += 1
        return SimpleNamespace(entries=[], next_cursor=0, has_more=False)


class AutoClient:
    """Fake for the automatic path: one terminal page."""

    page = SimpleNamespace(entries=[], next_cursor=0, has_more=False)

    def __init__(self) -> None:
        self.sync = self

    def __enter__(self) -> "AutoClient":
        return self

    def __exit__(self, *args: object) -> bool:
        return False

    def pull(self, **kwargs: object) -> SimpleNamespace:
        return type(self).page


@pytest.fixture
def peer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "peer.db"
    conn = get_connection(db_path)
    init_db(conn)
    create_project(conn, "project", "pd")
    cloud._ensure_cloud_tables(conn)
    cloud._set_cloud_state(conn, "sync_cursor", "7")
    cloud._set_cloud_state(conn, "bootstrapped", "false")
    cloud._set_cloud_state(conn, "auto_sync_push_blocked", "true")
    conn.close()
    ManualClient.entries = []
    ManualClient.next_cursor = 0
    ManualClient.content_pulls = 0
    monkeypatch.setattr(cloud, "_get_valt_client", ManualClient)
    monkeypatch.setattr(cloud, "_get_automatic_valt_client", AutoClient)
    monkeypatch.setenv("BLOON_DB_PATH", str(db_path))
    monkeypatch.setenv("BLOON_AUTO_SYNC", "0")
    return db_path


def _state(db_path: Path) -> dict[str, str | None]:
    conn = get_connection(db_path)
    state = {
        key: cloud._get_cloud_state(conn, key)
        for key in ("sync_cursor", "bootstrapped", "auto_sync_push_blocked", "last_pull_at")
    }
    conn.close()
    return state


def _titles(db_path: Path) -> list[str]:
    conn = get_connection(db_path)
    rows = conn.execute("SELECT title FROM tasks ORDER BY title").fetchall()
    conn.close()
    return [row["title"] for row in rows]


UNCHANGED = {
    "sync_cursor": "7",
    "bootstrapped": "false",
    "auto_sync_push_blocked": "true",
    "last_pull_at": None,
}


def _manual_pull(*args: str) -> object:
    return CliRunner().invoke(main, ["cloud", "pull", *args])


@pytest.mark.parametrize("content", MALFORMED.values(), ids=MALFORMED.keys())
def test_manual_pull_stops_on_malformed_content(peer: Path, content: str) -> None:
    ManualClient.entries = [
        _entry(GOOD_UUID, {"id": "pd-20", "title": "Valid", "project": "project"}),
        _entry(BAD_UUID, content),
    ]
    ManualClient.next_cursor = 9

    result = _manual_pull()

    assert result.exit_code == 1, result.output
    assert f"remote task {BAD_UUID} has invalid task content" in " ".join(result.output.split())
    assert _state(peer) == UNCHANGED
    assert _titles(peer) == []
    assert ManualClient.content_pulls == 0


def test_manual_pull_rejects_malformed_update_to_existing_task(peer: Path) -> None:
    """Updates go through the same decoder as inserts."""
    conn = get_connection(peer)
    task = create_task_with_next_id(conn, "Local", "project")
    conn.close()
    bad = {"id": task["id"], "title": "Remote", "project": "project", "updated_at": LATER}
    bad["blocked_by"] = "pd-9"
    ManualClient.entries = [_entry(task["uuid"], bad)]
    ManualClient.next_cursor = 9

    result = _manual_pull()

    assert result.exit_code == 1, result.output
    assert _state(peer) == UNCHANGED
    assert _titles(peer) == ["Local"]


def test_full_pull_with_malformed_content_keeps_local_only_tasks(
    peer: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BLOON_ALLOW_FULL_PULL", "1")
    conn = get_connection(peer)
    create_task_with_next_id(conn, "Local only", "project")
    conn.close()
    ManualClient.entries = [_entry(BAD_UUID, MALFORMED["not-json"])]
    ManualClient.next_cursor = 9

    result = _manual_pull("--full")

    assert result.exit_code == 1, result.output
    assert _titles(peer) == ["Local only"]
    assert _state(peer) == UNCHANGED


@pytest.mark.parametrize("content", MALFORMED.values(), ids=MALFORMED.keys())
def test_automatic_pull_stops_on_malformed_content(peer: Path, content: str) -> None:
    AutoClient.page = SimpleNamespace(
        entries=[
            _entry(GOOD_UUID, {"id": "pd-20", "title": "Valid", "project": "project"}),
            _entry(BAD_UUID, content),
        ],
        next_cursor=9,
        has_more=False,
    )
    conn = get_connection(peer)
    with pytest.raises(cloud.InvalidRemoteTaskError, match=BAD_UUID):
        cloud._automatic_pull_once(conn)
    conn.close()

    assert _state(peer) == UNCHANGED
    assert _titles(peer) == []


def _corrected_batch(conn) -> tuple[list[SimpleNamespace], dict[str, str]]:
    """A batch exercising collision, tombstone, deferred parent and sparse payloads."""
    held = create_task_with_next_id(conn, "Holds contested id", "project")
    doomed = create_task_with_next_id(conn, "Deleted remotely", "project")
    entries = [
        # Child arrives before its parent: the link is deferred, then resolved.
        _entry(
            CHILD_UUID,
            {
                "id": "pd-41",
                "title": "Child",
                "project": "project",
                "parent_id": "pd-40",
                "parent_uuid": PARENT_UUID,
            },
        ),
        _entry(doomed["uuid"]),
        _entry(COLLIDING_UUID, {"id": held["id"], "title": "Colliding", "project": "project"}),
        # Only the required fields: optional ones take their defaults.
        _entry(GOOD_UUID, {"id": "pd-20", "title": "Sparse", "project": "project"}),
        _entry(PARENT_UUID, {"id": "pd-40", "title": "Parent", "project": "project"}),
    ]
    return entries, {"held": held["id"], "doomed": doomed["id"]}


def _assert_corrected_outcomes(db_path: Path, ids: dict[str, str]) -> None:
    conn = get_connection(db_path)
    rows = {
        row["title"]: row
        for row in conn.execute("SELECT id, title, status, priority, parent_id FROM tasks")
    }
    assert sorted(rows) == ["Child", "Holds contested id", "Parent", "Sparse"]
    assert rows["Child"]["parent_id"] == "pd-40"
    assert (rows["Sparse"]["status"], rows["Sparse"]["priority"]) == ("open", 2)
    assert rows["Holds contested id"]["id"] == ids["held"]
    collisions = cloud._load_id_collision_records(conn)
    assert [(c["id"], c["incoming_uuid"]) for c in collisions] == [(ids["held"], COLLIDING_UUID)]
    conn.close()


def test_manual_pull_applies_corrected_retry(peer: Path) -> None:
    ManualClient.entries = [_entry(BAD_UUID, MALFORMED["bad-tags"])]
    ManualClient.next_cursor = 9
    assert _manual_pull().exit_code == 1

    conn = get_connection(peer)
    entries, ids = _corrected_batch(conn)
    conn.close()
    ManualClient.entries = entries
    result = _manual_pull()

    assert result.exit_code == 0, result.output
    _assert_corrected_outcomes(peer, ids)
    state = _state(peer)
    assert (state["sync_cursor"], state["bootstrapped"], state["auto_sync_push_blocked"]) == (
        "9",
        "true",
        "false",
    )


def test_automatic_pull_applies_corrected_retry(peer: Path) -> None:
    AutoClient.page = SimpleNamespace(
        entries=[_entry(BAD_UUID, MALFORMED["missing-title"])], next_cursor=9, has_more=False
    )
    conn = get_connection(peer)
    with pytest.raises(cloud.InvalidRemoteTaskError):
        cloud._automatic_pull_once(conn)

    entries, ids = _corrected_batch(conn)
    AutoClient.page = SimpleNamespace(entries=entries, next_cursor=9, has_more=False)
    assert cloud._automatic_pull_once(conn) == (4, True)
    conn.close()

    _assert_corrected_outcomes(peer, ids)
    state = _state(peer)
    assert (state["sync_cursor"], state["bootstrapped"], state["auto_sync_push_blocked"]) == (
        "9",
        "true",
        "false",
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("id", "not an id"),
        ("project", 7),
        ("title", 1),
        ("status", 7),
        ("status", "unknown"),
        ("status", None),
        ("priority", "urgent"),
        ("priority", True),
        ("priority", 4),
        ("priority", None),
        ("due", "2025-02-29"),
        ("defer", 7),
        ("owner", True),
        ("description", 3),
        ("done_when", False),
        ("parent_id", "not an id"),
        ("parent_uuid", 7),
        ("uuid", []),
        ("tags", [1]),
        ("blocked_by", ["pd-9", 3]),
        ("session_id", 1),
        ("session_source", False),
        ("created_in_session", 1),
        ("state_reason", 1),
        ("expectations", "not JSON"),
        ("expectations", '{"example": "\ud800"}'),
        ("created_at", 1),
        ("updated_at", "invalid"),
        ("completed_at", False),
        ("started_at", "invalid"),
        ("claimed_machine", 1),
        ("claimed_session", 1),
        ("claimed_agent", 1),
        ("claimed_at", "invalid"),
    ],
)
def test_decoder_rejects_invalid_task_fields(field: str, value: object) -> None:
    payload = {"id": "pd-30", "title": "Remote", "project": "project", field: value}
    with pytest.raises(cloud.InvalidRemoteTaskError, match=field):
        cloud._decode_remote_tasks([_entry(BAD_UUID, payload)])


@pytest.mark.parametrize("mode", ["manual", "full", "automatic"])
def test_invalid_batch_preserves_tasks_and_state(
    peer: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv("BLOON_ALLOW_FULL_PULL", "1")
    conn = get_connection(peer)
    local = create_task_with_next_id(conn, "Local task", "project")
    doomed = create_task_with_next_id(conn, "Local only", "project")
    cloud._set_cloud_state(conn, "auto_sync_push_blocked", "false")
    # This snapshot is now replayable. Validation must precede even recovery
    # of rows behind the cursor, which can independently mutate local tasks.
    recovered = {"id": "pd-50", "title": "Recovered", "project": "project"}
    cloud._record_id_collision(conn, recovered, COLLIDING_UUID)
    before = _state(peer)
    entries = [
        _entry(doomed["uuid"]),
        _entry(GOOD_UUID, {"id": "pd-20", "title": "Valid", "project": "project"}),
        _entry(
            local["uuid"],
            {
                "id": local["id"],
                "title": "Invalid update",
                "project": "project",
                "updated_at": LATER,
                "priority": "urgent",
            },
        ),
    ]
    if mode == "automatic":
        AutoClient.page = SimpleNamespace(entries=entries, next_cursor=9, has_more=False)
        with pytest.raises(cloud.InvalidRemoteTaskError, match="priority"):
            cloud._automatic_pull_once(conn)
    else:
        ManualClient.entries = entries
        ManualClient.next_cursor = 9
        result = _manual_pull(*(["--full"] if mode == "full" else []))
        assert result.exit_code == 1, result.output
        assert "priority" in result.stderr
        assert ManualClient.content_pulls == 0

    assert _state(peer) == before
    assert _titles(peer) == ["Local only", "Local task"]
    assert len(cloud._load_id_collision_records(conn)) == 1
    conn.close()


def test_project_rename_json_reports_single_pull_error(
    peer: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cloud, "automatic_sync_status", lambda: (True, ""))
    ManualClient.entries = [_entry(BAD_UUID, MALFORMED["not-json"])]
    ManualClient.next_cursor = 9

    result = CliRunner().invoke(main, ["project", "rename", "project", "product", "--json"])

    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    assert BAD_UUID in json.loads(result.stderr)["error"]
    with get_connection(peer) as conn:
        assert conn.execute("SELECT name FROM projects").fetchone()["name"] == "project"


def test_decoder_accepts_local_wire_shapes_and_unknown_fields() -> None:
    payload = {
        "id": "bl-abcd",
        "title": "Remote task",
        "project": "Example project",
        "uuid": GOOD_UUID,
        "parent_id": "pd-10",
        "parent_uuid": PARENT_UUID,
        "status": "closed",
        "priority": 0,
        "due": "2024-02-29",
        "defer": None,
        "created_at": "2025-01-01 09:00:00",
        "updated_at": "2025-01-01T09:01:00+00:00",
        "tags": ["first", "second"],
        "blocked_by": ["an external dependency"],
        "expectations": '{"needs_linear": true}',
        "future_field": {"shape": []},
    }

    local = datetime.fromisoformat(payload["updated_at"]).astimezone().replace(tzinfo=None)
    assert cloud._decode_remote_tasks([_entry(GOOD_UUID, payload)]) == [
        {**payload, "updated_at": local.isoformat()}
    ]


@pytest.mark.parametrize(
    "payload", [None, {"id": "pd-30", "title": "Remote", "project": "project"}]
)
def test_decoder_rejects_invalid_source_id(payload: dict | None) -> None:
    with pytest.raises(cloud.InvalidRemoteTaskError, match="source_id"):
        cloud._decode_remote_tasks([_entry("invalid", payload)])


def test_decoder_rejects_mismatched_payload_uuid() -> None:
    payload = {"id": "pd-30", "title": "Remote", "project": "project", "uuid": GOOD_UUID}
    with pytest.raises(cloud.InvalidRemoteTaskError, match="uuid.*source ID"):
        cloud._decode_remote_tasks([_entry(BAD_UUID, payload)])
