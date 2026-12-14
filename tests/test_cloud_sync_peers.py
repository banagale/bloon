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
from pathlib import Path
from types import SimpleNamespace

import click
import pytest
from click.testing import CliRunner

from bloon.cli import cloud, main
from bloon.db import (
    create_project,
    create_task_with_next_id,
    delete_task,
    get_connection,
    has_deferred_parent,
    init_db,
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
