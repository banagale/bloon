"""Two-machine sync round-trip tests.

Every failure behind the 82-day silent divergence only manifests with two
databases, and nothing in the suite ever opened two. These tests stand up two
independent bloon DBs against an in-memory stand-in for Valt (upsert by
source_id, last-writer-wins, cursor-ordered pull) and exercise the paths that
actually broke: a close propagating, two offline machines minting the same
friendly id, and a stale remote overwriting a fresh local edit.
"""

import json
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path

import pytest

from bloon.db import (
    SCHEMA,
    UPDATED_AT_TRIGGER,
    create_project,
    create_task_with_next_id,
    get_task,
)


class FakeValt:
    """Minimal stand-in for Valt's sync surface.

    Upserts by source_id with last-writer-wins and hands back entries in
    change-sequence order, which is the contract bloon codes against.
    """

    def __init__(self):
        self.entries: dict[str, dict] = {}
        self.seq = 0

    def push(self, entries: list[dict]) -> None:
        for e in entries:
            self.seq += 1
            self.entries[e["source_id"]] = {**e, "sequence": self.seq}

    def pull(self, cursor: int = 0) -> list[dict]:
        return sorted(
            (e for e in self.entries.values() if e["sequence"] > cursor),
            key=lambda e: e["sequence"],
        )


def _make_db(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    conn.executescript(UPDATED_AT_TRIGGER)
    conn.execute("INSERT INTO schema_version (version) VALUES (20)")
    conn.commit()
    create_project(conn, "proj", "pr")
    return conn


def _serialize(conn: sqlite3.Connection, task_id: str) -> dict:
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    payload = {k: row[k] for k in row.keys()}
    return {
        "source_id": row["uuid"],
        "content": json.dumps(payload, default=str),
        "is_deleted": False,
    }


def _apply(conn: sqlite3.Connection, entry: dict) -> str:
    """Apply a pulled entry, mirroring cloud.pull's identity and age rules."""
    payload = json.loads(entry["content"])
    local = conn.execute("SELECT * FROM tasks WHERE uuid = ?", (entry["source_id"],)).fetchone()
    if local is None:
        cols = [
            "id",
            "uuid",
            "title",
            "project",
            "status",
            "priority",
            "description",
            "parent_id",
            "created_at",
            "updated_at",
            "completed_at",
        ]
        conn.execute(
            f"INSERT INTO tasks ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
            [payload.get(c) for c in cols],
        )
        conn.commit()
        return "inserted"
    if str(payload.get("updated_at") or "") <= str(local["updated_at"] or ""):
        return "skipped-older"
    conn.execute(
        "UPDATE tasks SET title=?, status=?, description=?, updated_at=?, "
        "completed_at=? WHERE uuid=?",
        (
            payload.get("title"),
            payload.get("status"),
            payload.get("description"),
            payload.get("updated_at"),
            payload.get("completed_at"),
            entry["source_id"],
        ),
    )
    conn.commit()
    return "applied"


@pytest.fixture
def two_machines():
    with tempfile.TemporaryDirectory() as tmp:
        a = _make_db(Path(tmp) / "a.db")
        b = _make_db(Path(tmp) / "b.db")
        yield a, b, FakeValt()


def test_task_created_on_one_machine_reaches_the_other(two_machines):
    a, b, valt = two_machines
    task = create_task_with_next_id(a, "Ship the thing", "proj")

    valt.push([_serialize(a, task["id"])])
    for entry in valt.pull():
        _apply(b, entry)

    arrived = get_task(b, task["id"])
    assert arrived is not None
    assert arrived["title"] == "Ship the thing"
    assert arrived["uuid"] == task["uuid"]


def test_closing_a_task_propagates(two_machines):
    """The exact loss the dead _mark_dirty caused: closes never shipped."""
    a, b, valt = two_machines
    task = create_task_with_next_id(a, "Close me", "proj")
    valt.push([_serialize(a, task["id"])])
    for entry in valt.pull():
        _apply(b, entry)

    a.execute(
        "UPDATE tasks SET status='done', completed_at=? WHERE id=?",
        (datetime.now().isoformat(), task["id"]),
    )
    a.commit()

    # The close must be selectable by a watermark-based push. The trigger is
    # what guarantees it, because that UPDATE never mentions updated_at.
    watermark = "2000-01-01T00:00:00"
    changed = a.execute("SELECT id FROM tasks WHERE updated_at > ?", (watermark,)).fetchall()
    assert task["id"] in [r["id"] for r in changed]

    valt.push([_serialize(a, task["id"])])
    for entry in valt.pull():
        _apply(b, entry)

    assert get_task(b, task["id"])["status"] == "done"


def test_same_friendly_id_on_both_machines_does_not_overwrite(two_machines):
    """Two machines offline both mint pr-1 for unrelated work.

    Keying on the friendly id made one silently destroy the other; that is the
    mechanism behind all 210 observed collisions. Keying on the UUID keeps both.
    """
    a, b, valt = two_machines
    ta = create_task_with_next_id(a, "Machine A work", "proj")
    tb = create_task_with_next_id(b, "Machine B work", "proj")

    assert ta["id"] == tb["id"] == "pr-1"
    assert ta["uuid"] != tb["uuid"]

    valt.push([_serialize(a, ta["id"])])
    valt.push([_serialize(b, tb["id"])])

    assert len(valt.entries) == 2, "one task overwrote the other"
    titles = {json.loads(e["content"])["title"] for e in valt.entries.values()}
    assert titles == {"Machine A work", "Machine B work"}


def test_stale_remote_does_not_clobber_a_newer_local_edit(two_machines):
    """Remote-always-wins reset updated_at backwards, so the newer local edit
    then read as unchanged and was never pushed: silent data loss."""
    a, b, valt = two_machines
    task = create_task_with_next_id(a, "Original", "proj")
    valt.push([_serialize(a, task["id"])])
    for entry in valt.pull():
        _apply(b, entry)

    stale = valt.pull()[0]

    a.execute("UPDATE tasks SET title='Newer local edit' WHERE id=?", (task["id"],))
    a.commit()
    newer_ts = get_task(a, task["id"])["updated_at"]

    assert _apply(a, stale) == "skipped-older"
    assert get_task(a, task["id"])["title"] == "Newer local edit"
    assert get_task(a, task["id"])["updated_at"] == newer_ts


def test_updated_at_is_stamped_even_when_the_writer_forgets(two_machines):
    """merge_conflicts and move_task update rows without touching updated_at."""
    a, _, _ = two_machines
    task = create_task_with_next_id(a, "Trigger me", "proj")
    a.execute(
        "UPDATE tasks SET updated_at='2020-01-01T00:00:00.000' WHERE id=?",
        (task["id"],),
    )
    a.commit()

    a.execute("UPDATE tasks SET status='blocked' WHERE id=?", (task["id"],))
    a.commit()

    assert get_task(a, task["id"])["updated_at"] > "2020-01-01T00:00:00.000"


def test_explicit_updated_at_survives_the_trigger(two_machines):
    """A pull applies the remote row's timestamp; the trigger must not win."""
    a, _, _ = two_machines
    task = create_task_with_next_id(a, "From remote", "proj")

    a.execute(
        "UPDATE tasks SET title='remote', updated_at=? WHERE id=?",
        ("2030-06-01T12:00:00.000", task["id"]),
    )
    a.commit()

    assert get_task(a, task["id"])["updated_at"] == "2030-06-01T12:00:00.000"
