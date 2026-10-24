"""Display-id collisions must not re-parent remote children onto the local task.

The scenario: machine Q mints pd-1 for its own umbrella task and cannot push.
Machine M independently mints pd-1 for a different umbrella and creates
children under it. When Q pulls, M's pd-1 is a recorded display-id collision.
M's children name their parent as "pd-1", which on Q is Q's task, so a
friendly-id lookup links them to the wrong parent. Reconcile then renumbered
Q's task and rewrote every "pd-1" reference on every row, so the wrongly
linked children followed it a second time.

These tests run the real pull, push and reconcile commands for two temporary
databases against the in-process Valt stand-in.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from bloon.cli import cloud
from bloon.db import (
    add_comment,
    create_project,
    create_task_with_next_id,
    get_connection,
    init_db,
    set_project_next_seq,
)
from tests import test_cloud_content_sync as content_sync
from tests.test_cloud_content_sync import FakeValtServer, _cli, _machine

# The in-process Valt fixture: real push/pull/reconcile against two temp DBs.
valt = content_sync.valt


def _setup_machine(tmp_path: Path, name: str) -> Path:
    db = _machine(tmp_path, name)
    conn = get_connection(db)
    create_project(conn, "project", "pd")
    conn.close()
    _cli(db, "pull")  # bootstrap against the shared remote
    return db


def _strip_parent_uuids(valt: FakeValtServer) -> None:
    """Make every task entry look as if an older client had pushed it."""
    for row in valt.rows.values():
        if row["kind"] != "task":
            continue
        payload = json.loads(row["content"])
        payload.pop("parent_uuid", None)
        row["content"] = json.dumps(payload)


def _seed_collision(tmp_path: Path, valt: FakeValtServer, *, legacy: bool) -> dict:
    """Both machines mint pd-1; M's children of pd-1 reach Q."""
    q = _setup_machine(tmp_path, "q")
    m = _setup_machine(tmp_path, "m")

    conn = get_connection(q)
    a = create_task_with_next_id(conn, "Local umbrella", "project")
    a1 = create_task_with_next_id(
        conn, "Local child", "project", parent_id=a["id"], description=f"Part of {a['id']}"
    )
    q3 = create_task_with_next_id(conn, "Local blocked", "project", blocked_by=a["id"])
    a1_comment = add_comment(conn, a1["id"], f"Follows {a['id']}")
    conn.close()

    conn = get_connection(m)
    b = create_task_with_next_id(conn, "Remote umbrella", "project")
    set_project_next_seq(conn, "project", 10)  # keep the children off Q's ids
    b1 = create_task_with_next_id(
        conn, "Remote child one", "project", parent_id=b["id"], description=f"Part of {b['id']}"
    )
    b2 = create_task_with_next_id(
        conn, "Remote child two", "project", parent_id=b["id"], blocked_by=b["id"]
    )
    add_comment(conn, b1["id"], f"Waiting on {b['id']}")
    conn.close()
    assert a["id"] == b["id"] == "pd-1"

    _cli(m, "push")
    if legacy:
        _strip_parent_uuids(valt)
    _cli(q, "pull")
    return {
        "q": q,
        "m": m,
        "a": a,
        "a1": a1,
        "q3": q3,
        "b": b,
        "b1": b1,
        "b2": b2,
        "a1_comment": a1_comment,
    }


def _row(db: Path, uuid: str) -> sqlite3.Row:
    conn = get_connection(db)
    row = conn.execute("SELECT * FROM tasks WHERE uuid = ?", (uuid,)).fetchone()
    conn.close()
    assert row is not None, uuid
    return row


def test_push_keeps_a_deferred_parent_link(valt: FakeValtServer, tmp_path: Path) -> None:
    """A child still waiting for its parent publishes that parent, not NULL."""
    s = _seed_collision(tmp_path, valt, legacy=False)
    q, b, b1 = s["q"], s["b"], s["b1"]
    conn = get_connection(q)
    row = dict(conn.execute("SELECT * FROM tasks WHERE uuid = ?", (b1["uuid"],)).fetchone())
    assert row["parent_id"] is None
    payload = json.loads(cloud._task_to_entry(row, conn)["content"])
    conn.close()
    assert payload["parent_id"] == "pd-1"
    assert payload["parent_uuid"] == b["uuid"]


def test_parent_uuid_resolves_across_differing_friendly_ids(tmp_path: Path) -> None:
    """A payload's parent uuid wins over its friendly id."""
    db = tmp_path / "bloon.db"
    conn = get_connection(db)
    init_db(conn)
    create_project(conn, "project", "pd")
    cloud._ensure_cloud_tables(conn)
    parent = create_task_with_next_id(conn, "Parent here as pd-1", "project")
    decoy = create_task_with_next_id(conn, "Unrelated pd-2", "project")
    payload = {
        "id": "pd-9",
        "title": "Child",
        "project": "project",
        "parent_id": decoy["id"],  # the sender's label for the parent
        "parent_uuid": parent["uuid"],
        "updated_at": "2026-01-01T00:00:00",
    }
    assert cloud._insert_remote_task(conn, payload, "00000000-0000-4000-8000-000000000009")
    child = conn.execute("SELECT parent_id FROM tasks WHERE id = 'pd-9'").fetchone()
    conn.close()
    assert child["parent_id"] == parent["id"]
