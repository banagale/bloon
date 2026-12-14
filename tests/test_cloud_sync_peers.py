"""Several computers syncing through one in-memory server.

Each peer has its own database, time zone and cursor and runs the production
pull and push. The server keeps one row per source_id and replaces it on every
changed push, as Valt does, so a peer reads only the latest version of a row.
"""

import json
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import click
import pytest
from click.testing import CliRunner

from bloon.cli import cloud, main
from bloon.cli.cloud_content import local_time, wire_time
from bloon.db import (
    add_comment,
    add_link,
    create_project,
    create_task_with_next_id,
    delete_task,
    get_connection,
    get_task,
    has_deferred_parent,
    init_db,
    update_comment,
)


class Server:
    def __init__(self) -> None:
        self.rows: dict[str, SimpleNamespace] = {}
        self.sequence = 0
        self.sync = self

    def __enter__(self) -> "Server":
        return self

    def __exit__(self, *_args: object) -> bool:
        return False

    def push(self, entries: list[SimpleNamespace]) -> SimpleNamespace:
        changed = 0
        for entry in entries:
            stored = self.rows.get(entry.source_id)
            if stored and (stored.content, stored.is_deleted) == (entry.content, entry.is_deleted):
                continue
            self.sequence += 1
            changed += 1
            self.rows[entry.source_id] = SimpleNamespace(**vars(entry), sequence=self.sequence)
        return SimpleNamespace(
            created=0, updated=changed, skipped=len(entries) - changed, deleted=0
        )

    def pull_all(
        self, *, cursor: int, kinds: list[str], **_kwargs: object
    ) -> tuple[list[SimpleNamespace], int]:
        rows = [r for r in self.rows.values() if r.sequence > cursor and r.kind in kinds]
        return sorted(rows, key=lambda row: row.sequence), self.sequence

    def pull(self, *, cursor: int, kinds: list[str], **_kwargs: object) -> SimpleNamespace:
        entries, final = self.pull_all(cursor=cursor, kinds=kinds)
        return SimpleNamespace(entries=entries, next_cursor=final, has_more=False)


class Peer:
    """One computer. Every call runs in its time zone, against its database."""

    def __init__(self, path: Path, zone: str, first_id: int) -> None:
        self.path = path
        self.zone = zone
        with self.active() as conn:
            init_db(conn)
            create_project(conn, "project", "pd")
            # Disjoint ID ranges, so display-id collisions stay out of the way.
            conn.execute("UPDATE projects SET next_seq = ?", (first_id,))
            conn.commit()
            cloud._ensure_cloud_tables(conn)

    @contextmanager
    def active(self) -> Iterator:
        previous = {key: os.environ.get(key) for key in ("TZ", "BLOON_DB_PATH")}
        os.environ.update(TZ=self.zone, BLOON_DB_PATH=str(self.path))
        time.tzset()
        conn = get_connection(self.path)
        try:
            yield conn
        finally:
            conn.close()
            for key, value in previous.items():
                os.environ.pop(key, None) if value is None else os.environ.update({key: value})
            time.tzset()
            time.sleep(0.002)  # updated_at has millisecond precision

    def add(self, title: str, parent: str | None = None) -> str:
        with self.active() as conn:
            parent_id = self._row(conn, parent)["id"] if parent else None
            return create_task_with_next_id(conn, title, "project", parent_id=parent_id)["uuid"]

    def edit(self, task: str, **fields: object) -> None:
        with self.active() as conn:
            assignments = ", ".join(f"{field} = ?" for field in fields)
            conn.execute(f"UPDATE tasks SET {assignments} WHERE uuid = ?", (*fields.values(), task))
            conn.commit()

    def move(self, task: str, parent: str) -> None:
        with self.active() as conn:
            parent_id = self._row(conn, parent)["id"]
        self.edit(task, parent_id=parent_id)

    def delete(self, task: str) -> None:
        with self.active() as conn:
            delete_task(conn, self._row(conn, task)["id"])

    def pull(self) -> None:
        with self.active() as conn:
            cloud._pull(conn, full=False)

    def push(self) -> None:
        with self.active() as conn:
            cloud._push(conn)

    def titles(self) -> dict[str, str | None]:
        """Every task's title, with the title of its parent."""
        with self.active() as conn:
            return {
                row["title"]: row["parent"]
                for row in conn.execute(
                    """SELECT t.title, p.title AS parent
                         FROM tasks t LEFT JOIN tasks p ON p.id = t.parent_id"""
                )
            }

    def state(self) -> dict[str, tuple]:
        """What every peer must agree on, and what is left to push."""
        with self.active() as conn:
            watermark = cloud._get_cloud_state(conn, "push_watermark")
            return {
                row["uuid"]: tuple(row)[1:]
                for row in conn.execute(
                    f"""SELECT uuid, title,
                               (SELECT p.uuid FROM tasks p WHERE p.id = tasks.parent_id),
                               {cloud._LOCALLY_CHANGED}
                          FROM tasks ORDER BY uuid""",
                    (watermark,),
                )
            }

    def run(self, *args: str) -> None:
        with self.active():
            result = CliRunner().invoke(main, list(args))
        assert result.exit_code == 0, result.output

    def id_of(self, task: str) -> str:
        with self.active() as conn:
            return self._row(conn, task)["id"]

    def stamp(self, task: str) -> str:
        with self.active() as conn:
            return self._row(conn, task)["updated_at"]

    def pending(self) -> set[str]:
        with self.active() as conn:
            watermark = cloud._get_cloud_state(conn, "push_watermark")
            rows = conn.execute(
                f"SELECT title FROM tasks WHERE {cloud._LOCALLY_CHANGED}", (watermark,)
            )
            return {row["title"] for row in rows}

    @staticmethod
    def _row(conn, task: str):
        return conn.execute("SELECT * FROM tasks WHERE uuid = ?", (task,)).fetchone()


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Server:
    server = Server()
    config = tmp_path / "cloud.json"
    config.write_text(json.dumps({"server_url": "http://valt.test", "api_key": "secret"}))
    monkeypatch.setattr(cloud, "CLOUD_CONFIG_PATH", config)
    monkeypatch.setattr(cloud, "_get_valt_client", lambda: server)
    monkeypatch.setattr(
        cloud, "_require_valt", lambda _symbol="Valt": lambda **values: SimpleNamespace(**values)
    )
    monkeypatch.setenv("BLOON_AUTO_SYNC", "0")
    return server


def test_deleting_a_parent_elsewhere_does_not_undo_a_later_edit_of_its_child(
    server: Server, tmp_path: Path
) -> None:
    first = Peer(tmp_path / "first.db", "UTC", 100)
    second = Peer(tmp_path / "second.db", "UTC", 200)
    parent = first.add("Parent")
    other = first.add("Other parent")
    first.push()
    second.pull()
    child = first.add("Old title", parent)
    first.push()
    second.delete(parent)
    second.push()
    second.pull()
    assert second.titles()["Old title"] is None

    first.edit(child, title="New title")
    first.move(child, other)
    first.push()
    second.push()  # without reading the first peer's edit
    first.pull()
    second.pull()

    expected = {"Other parent": None, "New title": "Other parent"}
    assert first.titles() == expected
    assert second.titles() == expected


def test_own_earlier_upload_does_not_revert_a_later_local_edit(
    server: Server, tmp_path: Path
) -> None:
    east = Peer(tmp_path / "east.db", "America/New_York", 100)
    west = Peer(tmp_path / "west.db", "America/Los_Angeles", 200)
    parent = east.add("Parent")
    east.push()
    west.pull()
    child = east.add("Old title", parent)
    east.push()
    west.delete(parent)
    west.push()
    west.pull()
    west.push()

    west.edit(child, title="Edited in the west")
    west.pull()  # before pushing the edit
    assert west.titles() == {"Edited in the west": None}
    assert west.pending() == {"Edited in the west"}

    west.push()
    east.pull()
    assert east.titles() == {"Edited in the west": None}


def _assert_converged(tmp_path: Path, *peers: Peer, expected: dict[str, str | None]) -> None:
    """Every peer, and one that joins last, holds the same tasks and has nothing to push."""
    for _ in range(3):
        for peer in peers:
            peer.pull()
            peer.push()
    fresh = Peer(tmp_path / "fresh.db", "UTC", 900)
    fresh.pull()
    assert peers[0].titles() == expected
    state = peers[0].state()
    assert all(not pending for _title, _parent, pending in state.values())
    for peer in (*peers[1:], fresh):
        assert peer.state() == state


Trio = tuple[Peer, Peer, Peer, str, str]


@pytest.fixture
def trio(server: Server, tmp_path: Path) -> Trio:
    """Three peers sharing a parent; only the first has its child so far."""
    first, second, third = (
        Peer(tmp_path / f"{name}.db", "UTC", first_id)
        for name, first_id in (("first", 100), ("second", 200), ("third", 300))
    )
    parent = first.add("Parent")
    first.push()
    second.pull()
    third.pull()
    return first, second, third, parent, first.add("Child", parent)


def _delete_unseen_child_parent(trio: Trio) -> None:
    """The second peer deletes the parent; the third holds the child and applies that."""
    first, second, third, parent, _child = trio
    first.push()
    third.pull()
    second.delete(parent)
    second.push()
    third.pull()


def test_child_then_parent_deletion_converges(trio: Trio, tmp_path: Path) -> None:
    first, second, third, _parent, child = trio
    first.push()
    third.pull()
    stamp = third.stamp(child)
    _delete_unseen_child_parent(trio)

    assert third.titles() == {"Child": None}
    assert third.stamp(child) == stamp
    assert third.pending() == set()
    _assert_converged(tmp_path, first, second, third, expected={"Child": None})


def test_parent_deletion_then_child_converges(trio: Trio, tmp_path: Path) -> None:
    first, second, third, parent, _child = trio
    second.delete(parent)
    second.push()
    third.pull()
    first.push()
    third.pull()

    assert third.titles() == {"Child": None}
    assert third.pending() == set()
    _assert_converged(tmp_path, first, second, third, expected={"Child": None})


def test_parent_revived_before_every_peer_saw_its_deletion_converges(
    trio: Trio, tmp_path: Path
) -> None:
    """The first peer's push replaces the tombstone, so it never reads the deletion."""
    first, second, third, parent, child = trio
    _delete_unseen_child_parent(trio)
    stamp = third.stamp(child)
    first.edit(parent, title="Parent edited")
    first.push()
    third.pull()

    assert third.titles() == {"Parent edited": None, "Child": "Parent edited"}
    assert third.stamp(child) == stamp
    assert third.pending() == set()
    expected = {"Parent edited": None, "Child": "Parent edited"}
    _assert_converged(tmp_path, first, second, third, expected=expected)


@pytest.mark.parametrize("revived", [True, False])
def test_title_edit_of_a_detached_child_keeps_its_parent_link(
    trio: Trio, tmp_path: Path, revived: bool
) -> None:
    first, second, third, parent, child = trio
    _delete_unseen_child_parent(trio)
    third.run("update", third.id_of(child), "--title", "Child edited")
    third.push()
    if revived:
        first.edit(parent, title="Parent edited")
        first.push()

    expected = (
        {"Parent edited": None, "Child edited": "Parent edited"}
        if revived
        else {"Child edited": None}
    )
    _assert_converged(tmp_path, first, second, third, expected=expected)


@pytest.mark.parametrize("path", ["update", "update-to-root", "revert", "revert-to-root"])
def test_user_move_of_a_detached_child_outlives_the_returning_parent(
    trio: Trio, tmp_path: Path, path: str
) -> None:
    first, second, third, parent, child = trio
    other = first.add("Other")
    first.push()
    third.pull()
    child_id = third.id_of(child)
    if path.startswith("revert"):
        # Leaves a recorded move away from the place that revert restores.
        third.run("update", child_id, "--parent", "" if "root" in path else third.id_of(other))
        third.run("update", child_id, "--parent", third.id_of(parent))
        third.push()
    _delete_unseen_child_parent(trio)
    before = third.stamp(child)
    assert third.titles()["Child"] is None

    if path.startswith("revert"):
        third.run("revert", child_id, "--field", "parent", "--force")
    else:
        third.run("update", child_id, "--parent", "" if "root" in path else third.id_of(other))
    assert third.stamp(child) > before
    assert third.pending() == {"Child"}
    third.push()
    first.edit(parent, title="Parent edited")
    first.push()

    expected = {
        "Parent edited": None,
        "Other": None,
        "Child": None if "root" in path else "Other",
    }
    _assert_converged(tmp_path, first, second, third, expected=expected)


def test_any_local_write_of_the_parent_clears_the_deferred_link(trio: Trio) -> None:
    """The database does it, so no write path has to remember to."""
    _first, _second, third, _parent, child = trio
    _delete_unseen_child_parent(trio)
    third.edit(child, title="Still deferred")
    with third.active() as conn:
        assert has_deferred_parent(conn, child)
    third.edit(child, parent_id=None)
    with third.active() as conn:
        assert not has_deferred_parent(conn, child)


def test_returning_parent_that_closes_a_cycle_is_refused(server: Server, trio: Trio) -> None:
    first, _second, third, parent, child = trio
    _delete_unseen_child_parent(trio)
    first.edit(parent, title="Parent edited")
    first.push()
    revived = server.rows[parent]
    revived.content = json.dumps({**json.loads(revived.content), "parent_uuid": child})

    with pytest.raises(click.ClickException, match="cycle"):
        third.pull()

    assert third.titles() == {"Child": None}
    with third.active() as conn:
        assert has_deferred_parent(conn, child)


def test_child_waits_for_a_revived_parent_held_back_by_an_id_collision(
    trio: Trio, tmp_path: Path
) -> None:
    first, second, third, parent, child = trio
    _delete_unseen_child_parent(trio)
    with third.active() as conn:
        # Another task takes the deleted parent's ID here before it comes back.
        task = create_task_with_next_id(conn, "Unrelated", "project")
        conn.execute("UPDATE tasks SET id = 'pd-100' WHERE uuid = ?", (task["uuid"],))
        conn.commit()
    first.edit(parent, title="Parent edited")
    first.push()
    third.pull()
    assert third.titles() == {"Unrelated": None, "Child": None}

    third.run("cloud", "reconcile", "--apply", "--yes")
    third.pull()

    expected = {"Unrelated": None, "Parent edited": None, "Child": "Parent edited"}
    assert third.titles() == expected
    assert "Child" not in third.pending()
    _assert_converged(tmp_path, first, second, third, expected=expected)


ZONES = ("America/New_York", "America/Los_Angeles", "Asia/Tokyo")


@pytest.fixture
def zoned(server: Server, tmp_path: Path) -> list[Peer]:
    return [
        Peer(tmp_path / f"{number}.db", zone, number * 100)
        for number, zone in enumerate(ZONES, start=1)
    ]


def _comments(peer: Peer) -> list[tuple]:
    with peer.active() as conn:
        return [
            (row["body"], cloud._sync_instant(row["created_at"]))
            for row in conn.execute("SELECT body, created_at FROM task_comments ORDER BY sync_id")
        ]


@pytest.mark.parametrize("last", range(3))
@pytest.mark.parametrize("earlier", range(3))
def test_later_edit_wins_between_time_zones(
    zoned: list[Peer], tmp_path: Path, earlier: int, last: int
) -> None:
    task = zoned[0].add("Original")
    zoned[0].push()
    zoned[1].pull()
    zoned[2].pull()
    zoned[earlier].edit(task, title="Earlier edit")
    zoned[last].edit(task, title="Later edit")
    zoned[earlier].push()
    zoned[last].pull()  # must not lose to the earlier edit it now reads
    assert zoned[last].titles() == {"Later edit": None}

    zoned[last].push()
    _assert_converged(tmp_path, *zoned, expected={"Later edit": None})


@pytest.mark.parametrize("later_first", [True, False])
def test_later_comment_edit_wins_between_time_zones(zoned: list[Peer], later_first: bool) -> None:
    tokyo, west = zoned[2], zoned[1]
    later, earlier = (tokyo, west) if later_first else (west, tokyo)
    task = later.add("Task")
    with later.active() as conn:
        add_comment(conn, get_task(conn, later.id_of(task))["id"], "Original")
    later.pull()
    later.push()
    earlier.pull()

    def edit(peer: Peer, body: str) -> None:
        with peer.active() as conn:
            comment = conn.execute("SELECT id FROM task_comments").fetchone()["id"]
            update_comment(conn, comment, body)

    edit(earlier, "Earlier edit")
    edit(later, "Later edit")
    earlier.push()
    later.pull()
    later.push()
    earlier.pull()

    assert [body for body, _at in _comments(later)] == ["Later edit"]
    assert _comments(earlier) == _comments(later)


def test_round_trip_between_time_zones_leaves_nothing_to_do(
    server: Server, zoned: list[Peer]
) -> None:
    east, _west, tokyo = zoned
    east.pull()
    tokyo.pull()
    task = east.add("Task")
    other = east.add("Other")
    with east.active() as conn:
        ids = east.id_of(task), east.id_of(other)
    with east.active() as conn:
        add_comment(conn, ids[0], "New comment")
        add_link(conn, ids[0], "relates_to", ids[1])
        # A comment from before comments stored local time.
        conn.execute(
            "INSERT INTO task_comments (task_id, body, sync_id) VALUES (?, 'Old comment', 'old')",
            (ids[0],),
        )
        conn.commit()
    east.run("update", ids[0], "--status", "in_progress")
    east.push()

    task_times = ("created_at", "updated_at", "started_at", "claimed_at")
    for row in server.rows.values():
        content = json.loads(row.content)
        for field in (*task_times, "completed_at"):
            if content.get(field):
                assert datetime.fromisoformat(content[field]).utcoffset() == timedelta(0), field

    def dump(peer: Peer) -> list[tuple]:
        with peer.active() as conn:
            return [
                tuple(row)
                for table in ("tasks", "task_comments", "task_links", "cloud_conflicts")
                for row in conn.execute(f"SELECT * FROM {table} ORDER BY 1")
            ]

    sent, sequence = dump(east), server.sequence
    with east.active() as conn:
        for key in ("sync_cursor", "content_cursor_rows"):
            cloud._set_cloud_state(conn, key, "0")
    east.pull()  # reads its own upload back
    assert dump(east) == sent
    tokyo.pull()
    time.sleep(0.002)
    for peer in (east, tokyo):
        assert peer.pending() == set()
        peer.push()
        with peer.active() as conn:
            assert conn.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0] == 0
    assert server.sequence == sequence

    with east.active() as conn:
        stored_east = dict(conn.execute("SELECT * FROM tasks WHERE uuid = ?", (task,)).fetchone())
    with tokyo.active() as conn:
        stored = dict(conn.execute("SELECT * FROM tasks WHERE uuid = ?", (task,)).fetchone())
        for field in ("created_at", "updated_at", "started_at"):
            assert datetime.fromisoformat(stored[field]).tzinfo is None
            assert "T" in stored[field]
            ahead = datetime.fromisoformat(stored[field]) - datetime.fromisoformat(
                stored_east[field]
            )
            assert ahead in (timedelta(hours=13), timedelta(hours=14)), field
        assert stored["claimed_at"] == stored_east["claimed_at"]
        link = conn.execute("SELECT created_at FROM task_links").fetchone()["created_at"]
        assert "T" not in link  # as CURRENT_TIMESTAMP writes it
    assert _comments(tokyo) == _comments(east)


@pytest.mark.parametrize("zone", ZONES)
def test_trigger_timestamp_text_survives_a_round_trip(zone: str, tmp_path: Path) -> None:
    with Peer(tmp_path / "peer.db", zone, 1).active():
        for value in ("2026-07-10T09:00:00.120", "2026-01-10T09:00:00.120000"):
            assert local_time(wire_time(value)) == value
        assert local_time(wire_time("2026-01-10 09:00:00"), utc=True) == "2026-01-10 09:00:00"
        assert local_time("2026-01-10T09:00:00") == "2026-01-10T09:00:00"


def test_push_watermark_is_stored_as_an_instant_and_old_ones_are_read(
    server: Server, tmp_path: Path
) -> None:
    peer = Peer(tmp_path / "peer.db", "Asia/Tokyo", 1)
    task = peer.add("Task")
    with peer.active() as conn:
        conn.execute("UPDATE tasks SET updated_at = '2026-01-10T09:00:00.000'")
        conn.commit()
        cloud._set_cloud_state(conn, "push_watermark", "2026-01-10T08:59:59.999")
    assert peer.pending() == {"Task"}
    with peer.active() as conn:
        cloud._set_cloud_state(conn, "push_watermark", "2026-01-10T09:00:00.001")
    assert peer.pending() == set()

    peer.pull()
    peer.edit(task, title="Edited")
    peer.push()
    with peer.active() as conn:
        watermark = cloud._get_cloud_state(conn, "push_watermark")
    assert datetime.fromisoformat(watermark).utcoffset() == timedelta(0)
    assert peer.pending() == set()


def _assert_detached_child_syncs(peers: list[Peer], fresh: Peer) -> None:
    """Every peer, and a fresh one, reads the child back and can still push."""
    for _ in range(2):
        for peer in (*peers, fresh):
            peer.pull()
            peer.push()
    for peer in (*peers, fresh):
        assert peer.titles()["Child"] is None
        assert peer.pending() == set()


def test_child_moved_onto_its_deleted_parents_id_still_syncs(
    server: Server, tmp_path: Path
) -> None:
    """The deferred label is the child's own ID; sending it would stop every pull."""
    a, b = (Peer(tmp_path / f"{name}.db", "UTC", 1) for name in "ab")
    for peer in (a, b):
        peer.pull()
        with peer.active() as conn:
            create_project(conn, "other", "ot")
    parent = a.add("Parent")
    a.push()
    b.pull()
    with a.active() as conn:
        child = create_task_with_next_id(
            conn, "Child", "other", parent_id=a._row(conn, parent)["id"]
        )["uuid"]
    a.push()
    b.delete(parent)
    b.push()
    b.pull()
    b.run("move", "ot-1", "project", "--yes")
    assert b.id_of(child) == "pd-1"
    b.push()

    sent = json.loads(server.rows[child].content)
    assert (sent["id"], sent["parent_id"], sent["parent_uuid"]) == ("pd-1", None, parent)
    _assert_detached_child_syncs([a, b], Peer(tmp_path / "fresh.db", "UTC", 1000))
    # The peer that received no label forwards the link without inventing one.
    a.edit(child, description="later")
    a.push()
    assert json.loads(server.rows[child].content)["parent_id"] is None
    _assert_detached_child_syncs([a, b], Peer(tmp_path / "later.db", "UTC", 2000))


def test_child_renumbered_onto_its_deleted_parents_id_still_syncs(
    server: Server, tmp_path: Path
) -> None:
    a, b, c = (Peer(tmp_path / f"{name}.db", "UTC", 1) for name in "abc")
    for peer in (a, b, c):
        peer.pull()
    c.add("Other")
    child, parent = a.add("Child"), a.add("Parent")
    a.push()
    b.pull()
    a.move(child, parent)
    a.push()
    b.delete(parent)
    b.push()
    b.pull()
    c.push()
    b.pull()
    b.run("cloud", "reconcile", "--apply", "--yes")
    b.pull()
    b.push()

    sent = json.loads(server.rows[child].content)
    assert sent["parent_id"] != sent["id"]
    assert sent["parent_uuid"] == parent
    a.pull()
    b.pull()
    assert a.titles()["Child"] is None


@pytest.mark.parametrize("mode", ["manual", "automatic"])
def test_edit_stamped_before_a_push_but_saved_during_it_is_still_sent(
    server: Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """Two commands at once: one closes a task while the other is pushing."""
    monkeypatch.setattr(cloud, "_get_automatic_valt_client", lambda: server)
    first = Peer(tmp_path / "first.db", "UTC", 1)
    second = Peer(tmp_path / "second.db", "Asia/Tokyo", 100)
    first.pull()
    late = first.add("Late")
    first.push()
    second.pull()
    other = first.add("Other")
    stamp = datetime.now(UTC).replace(tzinfo=None).isoformat()
    time.sleep(0.005)  # the push starts after the edit is stamped, before it is saved
    send = server.push

    def save_during_push(entries: list[SimpleNamespace]) -> SimpleNamespace:
        with get_connection(first.path) as conn:
            conn.execute(
                "UPDATE tasks SET title = 'Closed', updated_at = ? WHERE uuid = ?", (stamp, late)
            )
        return send(entries)

    monkeypatch.setattr(server, "push", save_during_push)
    with first.active() as conn:
        cloud._push(conn) if mode == "manual" else cloud._automatic_push_once(conn)
    monkeypatch.setattr(server, "push", send)

    assert first.pending() == {"Closed"}  # and not "Other", which was sent
    first.push()
    second.pull()
    assert second.titles() == {"Closed": None, "Other": None}
    assert first.pending() == second.pending() == set()
    assert second.id_of(other) == first.id_of(other)


def test_finished_push_never_reaches_back_over_unrecorded_versions(
    server: Server, tmp_path: Path
) -> None:
    peer = Peer(tmp_path / "peer.db", "UTC", 1)
    now = datetime(2026, 1, 10, 9, 0)

    def finish(watermark: str) -> str | None:
        with peer.active() as conn:
            cloud._set_cloud_state(conn, "push_watermark", watermark)
            cloud._finish_push(conn, now)
            return cloud._get_cloud_state(conn, "push_watermark")

    trailing = "2026-01-10T08:50:00.000+00:00"
    assert finish("2026-01-10T08:30:00.000+00:00") == trailing
    assert finish("2026-01-10T08:59:00.000") == "2026-01-10T08:59:00.000"
    # A watermark left by a clock that ran ahead would hide every edit.
    assert finish("2026-01-11T09:00:00.000+00:00") == trailing


def test_overlapping_push_keeps_the_record_of_the_newer_version(
    server: Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = Peer(tmp_path / "first.db", "UTC", 1)
    second = Peer(tmp_path / "second.db", "UTC", 100)
    first.pull()
    task = first.add("Old")
    send = server.push

    def overlap(entries: list[SimpleNamespace]) -> SimpleNamespace:
        monkeypatch.setattr(server, "push", send)
        result = send(entries)
        first.edit(task, title="New")
        first.push()
        return result

    monkeypatch.setattr(server, "push", overlap)
    first.push()
    assert first.pending() == set()
    second.pull()
    second.edit(task, title="Newer elsewhere")
    second.push()
    first.push()
    second.pull()
    first.pull()
    assert first.titles() == second.titles() == {"Newer elsewhere": None}


def test_batches_accepted_before_a_failed_push_are_not_sent_again(
    server: Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    peer = Peer(tmp_path / "peer.db", "UTC", 1)
    peer.pull()
    with peer.active() as conn:
        for number in range(101):
            create_task_with_next_id(conn, f"Task {number}", "project")
    send = server.push
    accepted: list[int] = []

    def fail_second(entries: list[SimpleNamespace]) -> SimpleNamespace:
        if accepted:
            raise ConnectionError("offline")
        accepted.append(len(entries))
        return send(entries)

    monkeypatch.setattr(server, "push", fail_second)
    with pytest.raises(SystemExit):
        peer.push()
    monkeypatch.setattr(server, "push", send)
    assert accepted == [100]
    assert len(peer.pending()) == 1


def test_pushed_version_records_do_not_outlive_their_tasks(server: Server, tmp_path: Path) -> None:
    peer = Peer(tmp_path / "peer.db", "UTC", 1)
    peer.pull()
    for _ in range(3):
        task = peer.add("Short-lived")
        peer.run("cloud", "push", "-p", "project")
        peer.delete(task)
        peer.run("cloud", "push", "-p", "project")
    peer.add("Kept")
    peer.run("cloud", "push", "-p", "project")
    with peer.active() as conn:
        assert conn.execute("SELECT COUNT(*) FROM cloud_pushed_versions").fetchone()[0] == 1
