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

import pytest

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


def _parent_uuid(db: Path, uuid: str) -> str | None:
    conn = get_connection(db)
    row = conn.execute(
        "SELECT p.uuid FROM tasks c LEFT JOIN tasks p ON p.id = c.parent_id WHERE c.uuid = ?",
        (uuid,),
    ).fetchone()
    conn.close()
    return row[0]


def _parent_map(db: Path) -> dict[str, str | None]:
    conn = get_connection(db)
    rows = conn.execute(
        "SELECT c.uuid, p.uuid FROM tasks c LEFT JOIN tasks p ON p.id = c.parent_id"
    ).fetchall()
    conn.close()
    return {r[0]: r[1] for r in rows}


def _comment_bodies(db: Path) -> dict[str, str]:
    conn = get_connection(db)
    rows = conn.execute("SELECT sync_id, body FROM task_comments").fetchall()
    conn.close()
    return {r[0]: r[1] for r in rows}


def _reconcile_plan(db: Path) -> dict:
    out = _cli(db, "reconcile", "--json")
    (collision,) = json.loads(out)["collisions"]
    return collision


def _refs(collision: dict, verdict: str) -> set[tuple[str, str]]:
    return {(r["task_uuid"], r["field"]) for r in collision["references"][verdict]}


@pytest.mark.parametrize("legacy", [False, True], ids=["parent-uuid", "legacy-payload"])
def test_collision_children_end_under_incoming_parent_on_both_machines(
    valt: FakeValtServer, tmp_path: Path, legacy: bool
) -> None:
    s = _seed_collision(tmp_path, valt, legacy=legacy)
    q, m = s["q"], s["m"]
    a, a1, q3, b, b1, b2 = (s[k] for k in ("a", "a1", "q3", "b", "b1", "b2"))

    # Pull side: M's children are not linked to Q's pd-1; they wait for M's.
    for child in (b1, b2):
        row = _row(q, child["uuid"])
        assert row["parent_id"] is None
    conn = get_connection(q)
    pending = dict(conn.execute("SELECT task_uuid, parent_uuid FROM cloud_pending_parents"))
    conn.close()
    assert pending == {b1["uuid"]: b["uuid"], b2["uuid"]: b["uuid"]}
    assert _parent_uuid(q, a1["uuid"]) == a["uuid"]

    # Dry run sorts every reference by the task it means.
    plan = _reconcile_plan(q)
    assert plan["local_uuid"] == a["uuid"] and plan["incoming_uuid"] == b["uuid"]
    assert _refs(plan, "local") == {
        (a1["uuid"], "parent_id"),
        (a1["uuid"], "description"),
        (a1["uuid"], "comment"),
        (q3["uuid"], "blocked_by"),
    }
    assert _refs(plan, "incoming") == {
        (b1["uuid"], "description"),
        (b1["uuid"], "comment"),
        (b2["uuid"], "blocked_by"),
    }
    assert plan["references"]["ambiguous"] == []
    new_id = plan["new_id"]

    _cli(q, "reconcile", "--apply", "--yes")

    # Q: the local task moved with its own references; M's stayed on pd-1.
    assert _row(q, a["uuid"])["id"] == new_id
    assert _row(q, b["uuid"])["id"] == "pd-1"
    assert _parent_uuid(q, a1["uuid"]) == a["uuid"]
    assert _parent_uuid(q, b1["uuid"]) == b["uuid"]
    assert _parent_uuid(q, b2["uuid"]) == b["uuid"]
    assert _row(q, a1["uuid"])["description"] == f"Part of {new_id}"
    assert _row(q, q3["uuid"])["blocked_by"] == new_id
    assert _row(q, b1["uuid"])["description"] == "Part of pd-1"
    assert _row(q, b2["uuid"])["blocked_by"] == "pd-1"
    bodies = set(_comment_bodies(q).values())
    assert {f"Follows {new_id}", "Waiting on pd-1"} <= bodies

    # Converge: Q pulls then pushes, M pulls.
    _cli(q, "pull")
    _cli(q, "push")
    _cli(m, "pull")
    _cli(q, "pull")

    expected = {
        a["uuid"]: None,
        a1["uuid"]: a["uuid"],
        q3["uuid"]: None,
        b["uuid"]: None,
        b1["uuid"]: b["uuid"],
        b2["uuid"]: b["uuid"],
    }
    assert _parent_map(q) == expected
    assert _parent_map(m) == expected
    for db in (q, m):
        assert _row(db, a["uuid"])["id"] == new_id
        assert _row(db, b["uuid"])["id"] == "pd-1"
        conn = get_connection(db)
        assert conn.execute("SELECT COUNT(*) FROM cloud_pending_parents").fetchone()[0] == 0
        conn.close()
    assert _row(m, q3["uuid"])["blocked_by"] == new_id
    assert _row(m, b2["uuid"])["blocked_by"] == "pd-1"
    assert _comment_bodies(q) == _comment_bodies(m)


def test_reconcile_moves_children_a_pre_fix_pull_linked_wrongly(
    valt: FakeValtServer, tmp_path: Path
) -> None:
    """A database already damaged by the old pull heals on reconcile."""
    s = _seed_collision(tmp_path, valt, legacy=True)
    q, a, a1, b, b1, b2 = (s[k] for k in ("q", "a", "a1", "b", "b1", "b2"))

    # Reproduce what the old pull did: link M's children to Q's pd-1.
    conn = get_connection(q)
    for child in (b1, b2):
        stamp = conn.execute(
            "SELECT updated_at FROM tasks WHERE uuid = ?", (child["uuid"],)
        ).fetchone()[0]
        conn.execute("UPDATE tasks SET parent_id = 'pd-1' WHERE uuid = ?", (child["uuid"],))
        conn.execute("UPDATE tasks SET updated_at = ? WHERE uuid = ?", (stamp, child["uuid"]))
    conn.execute("DELETE FROM cloud_pending_parents")
    conn.commit()
    conn.close()
    assert _parent_uuid(q, b1["uuid"]) == a["uuid"]

    plan = _reconcile_plan(q)
    assert (b1["uuid"], "parent_id") in _refs(plan, "incoming")
    assert (b2["uuid"], "parent_id") in _refs(plan, "incoming")
    assert (a1["uuid"], "parent_id") in _refs(plan, "local")

    _cli(q, "reconcile", "--apply", "--yes")

    assert _parent_uuid(q, a1["uuid"]) == a["uuid"]
    assert _parent_uuid(q, b1["uuid"]) == b["uuid"]
    assert _parent_uuid(q, b2["uuid"]) == b["uuid"]
    # The relink is remote replay, not a local edit to push back.
    assert _row(q, b1["uuid"])["updated_at"] == _row(s["m"], b1["uuid"])["updated_at"]


def test_reference_on_a_pulled_row_edited_here_is_reported_ambiguous(
    valt: FakeValtServer, tmp_path: Path
) -> None:
    s = _seed_collision(tmp_path, valt, legacy=False)
    q, b, b1 = s["q"], s["b"], s["b1"]
    conn = get_connection(q)
    conn.execute("UPDATE tasks SET title = 'Edited here' WHERE uuid = ?", (b1["uuid"],))
    conn.commit()
    conn.close()

    plan = _reconcile_plan(q)
    ambiguous = {(r["task_uuid"], r["field"]) for r in plan["references"]["ambiguous"]}
    assert (b1["uuid"], "description") in ambiguous
    reasons = {r["reason"] for r in plan["references"]["ambiguous"]}
    assert any("edited on this machine" in reason for reason in reasons)

    text = _cli(q, "reconcile")
    assert "ambiguous" in text

    _cli(q, "reconcile", "--apply", "--yes")
    # Kept on the contested id, which the incoming task now holds.
    assert _row(q, b1["uuid"])["description"] == "Part of pd-1"
    assert _row(q, b["uuid"])["id"] == "pd-1"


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
