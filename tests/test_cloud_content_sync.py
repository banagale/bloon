"""Full-fidelity content sync through Valt.

These tests run the real push/pull code against an in-process stand-in that
mirrors Valt's server semantics: entries keyed by (producer, source_id) across
kinds, a content-hash skip, soft-deleted tombstones that keep their last
content, a 1 MB content limit, kind filters and cursor-ordered paging. Every
database is a temporary file; nothing reaches a real server or the operator's
database.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import sqlite3
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from bloon.cli import cloud, cloud_content, main
from bloon.cli.common import task_to_dict
from bloon.db import (
    SCHEMA_VERSION,
    add_attachment_from_bytes,
    add_comment,
    add_link,
    add_ref,
    create_project,
    create_task_with_next_id,
    delete_comment,
    delete_task,
    get_attachment_content,
    get_connection,
    get_prefix_reservation,
    get_project,
    get_task,
    init_db,
    link_attachment,
    link_primary_attachment,
    move_task,
    remove_link,
    remove_ref,
    rename_project,
    renumber_task_atomic,
    resolve_task_alias,
    unlink_attachment,
    update_comment,
    update_task,
)
from bloon.sync_registry import (
    MACHINE_LOCAL_TABLES,
    SYNCED_TABLES,
)

MAX_CONTENT = 1_048_576


class FakeEntry:
    def __init__(self, **values: object) -> None:
        self.__dict__.update(values)


class FakeValtServer:
    """In-process Valt with the server's upsert, tombstone and paging rules."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], dict] = {}
        self.seq = 0
        self.push_requests = 0
        self.pull_requests = 0

    # -- push ---------------------------------------------------------------
    def push(self, entries: list, idempotency_key: str | None = None) -> SimpleNamespace:
        self.push_requests += 1
        payload = [e if isinstance(e, dict) else vars(e) for e in entries]
        seen: set[tuple[str, str]] = set()
        for e in payload:
            assert len(e["content"]) <= MAX_CONTENT, "entry exceeds Valt's 1 MB limit"
            pair = (e["producer"], e["source_id"])
            assert pair not in seen, f"duplicate source_id in one batch: {pair}"
            seen.add(pair)
        created = updated = skipped = deleted = 0
        for e in payload:
            key = (e["producer"], e["source_id"])
            digest = hashlib.sha256(e["content"].encode()).hexdigest()
            row = self.rows.get(key)
            if row is not None:
                if e["is_deleted"] and row["is_deleted"]:
                    skipped += 1
                elif e["is_deleted"]:
                    # Valt keeps the last live content on a soft delete.
                    self.seq += 1
                    row.update(is_deleted=True, content_hash=digest, change_seq=self.seq)
                    deleted += 1
                elif digest == row["content_hash"]:
                    skipped += 1
                else:
                    self.seq += 1
                    row.update(
                        content=e["content"],
                        metadata=e.get("metadata"),
                        content_hash=digest,
                        is_deleted=False,
                        change_seq=self.seq,
                    )
                    updated += 1
            else:
                self.seq += 1
                self.rows[key] = {
                    "producer": e["producer"],
                    "kind": e["kind"],
                    "source_id": e["source_id"],
                    "content": e["content"],
                    "metadata": e.get("metadata"),
                    "content_hash": digest,
                    "is_deleted": e["is_deleted"],
                    "change_seq": self.seq,
                }
                if e["is_deleted"]:
                    deleted += 1
                else:
                    created += 1
        return SimpleNamespace(created=created, updated=updated, skipped=skipped, deleted=deleted)

    # -- pull ---------------------------------------------------------------
    def pull(
        self,
        cursor: int = 0,
        limit: int = 100,
        producers: list[str] | None = None,
        kinds: list[str] | None = None,
    ) -> SimpleNamespace:
        self.pull_requests += 1
        rows = sorted(
            (
                r
                for r in self.rows.values()
                if r["change_seq"] > cursor
                and (not producers or r["producer"] in producers)
                and (not kinds or r["kind"] in kinds)
            ),
            key=lambda r: r["change_seq"],
        )
        page = rows[:limit]
        return SimpleNamespace(
            entries=[SimpleNamespace(**r) for r in page],
            next_cursor=page[-1]["change_seq"] if page else cursor,
            has_more=len(rows) > limit,
        )

    def pull_all(
        self,
        cursor: int = 0,
        producers: list[str] | None = None,
        kinds: list[str] | None = None,
        batch_size: int = 1000,
    ) -> tuple[list, int]:
        out: list = []
        while True:
            page = self.pull(cursor=cursor, limit=batch_size, producers=producers, kinds=kinds)
            out.extend(page.entries)
            cursor = page.next_cursor
            if not page.has_more:
                return out, cursor

    def status(self) -> SimpleNamespace:
        live = [r for r in self.rows.values() if not r["is_deleted"]]
        return SimpleNamespace(
            total_entries=len(live),
            entries_by_producer={"bloon": len(live)},
            highest_change_seq=self.seq,
        )

    def live(self, kind: str) -> list[dict]:
        return [r for r in self.rows.values() if r["kind"] == kind and not r["is_deleted"]]


class FakeClient:
    def __init__(self, server: FakeValtServer) -> None:
        self.sync = server

    def __enter__(self) -> FakeClient:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False


class StaleCursor(Exception):
    pass


@pytest.fixture
def valt(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeValtServer:
    server = FakeValtServer()
    config = tmp_path / "cloud.json"
    config.write_text(json.dumps({"server_url": "http://valt.test", "api_key": "example"}))
    monkeypatch.setattr(cloud, "CLOUD_CONFIG_PATH", config)
    monkeypatch.setattr(cloud, "_get_valt_client", lambda: FakeClient(server))
    monkeypatch.setattr(cloud, "_get_automatic_valt_client", lambda: FakeClient(server))
    monkeypatch.setattr(
        cloud,
        "_require_valt",
        lambda symbol="Valt": FakeEntry if symbol == "Entry" else StaleCursor,
    )
    monkeypatch.setattr(cloud_content, "_sleep", lambda _s: None)
    monkeypatch.setattr(cloud, "time", SimpleNamespace(sleep=lambda _s: None))
    return server


def _machine(tmp_path: Path, name: str) -> Path:
    path = tmp_path / name / "bloon.db"
    path.parent.mkdir(parents=True)
    conn = get_connection(path)
    init_db(conn)
    conn.close()
    return path


def _cli(db_path: Path, *args: str) -> str:
    runner = CliRunner(env={"BLOON_DB_PATH": str(db_path), "BLOON_AUTO_SYNC": "0"})
    result = runner.invoke(main, ["cloud", *args], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    return result.output


def _populate(db_path: Path) -> dict:
    """Exercise every content-bearing table, including edits and blobs of
    every storage shape: raw inline, zstd inline, chunked inline, external."""
    rng = random.Random(512)
    conn = get_connection(db_path)
    create_project(conn, "project", "pd")
    create_project(conn, "other", "ot")
    parent = create_task_with_next_id(conn, "Parent", "project", description="See pd-2")
    child = create_task_with_next_id(conn, "Child", "project", parent_id=parent["id"])
    peer = create_task_with_next_id(conn, "Peer", "project")
    movable = create_task_with_next_id(conn, "Moves", "project")

    conn.execute(
        """UPDATE tasks SET session_id = ?, session_source = ?, state_reason = ?,
               expectations = ?, started_at = ?, claimed_machine = ?,
               claimed_session = ?, claimed_agent = ?, claimed_at = ? WHERE id = ?""",
        (
            "session-1",
            "example",
            "waiting on review",
            '{"tests": "pass"}',
            "2026-01-01T00:00:00",
            "machine-a",
            "session-1",
            "agent",
            "2026-01-01T00:00:00+00:00",
            parent["id"],
        ),
    )
    conn.commit()

    first = add_comment(conn, parent["id"], "First comment")
    add_comment(conn, parent["id"], "Second comment")
    add_comment(conn, child["id"], "Child comment\nwith lines")
    update_comment(conn, first, "First comment, edited")

    add_ref(conn, parent["id"], "url", "https://example.test/a", "Spec", "the spec")
    add_ref(conn, child["id"], "TEAM", "TEAM-123")
    add_link(conn, peer["id"], "blocks", parent["id"])
    add_link(conn, parent["id"], "relates_to", child["id"])

    moved = move_task(conn, movable["id"], "other", "ot")
    moved_id = moved[0][1]
    # A prefix change that keeps old ids writes aliases and a rename record.
    create_project(conn, "alpha", "al")
    create_task_with_next_id(conn, "Renamed with its project", "alpha")
    rename_project(conn, "alpha", "beta", "be", reserve_alias=True)
    add_comment(conn, moved_id, "Comment after the move")

    blobs = {
        "tiny": b"tiny",
        "text": ("line of text\n" * 800).encode(),
        "chunked_inline": rng.randbytes(450 * 1024),
        "external": rng.randbytes(1_200_000),
    }
    hashes = {}
    for name, data in blobs.items():
        file_hash, _size, _new = add_attachment_from_bytes(conn, data, db_path)
        hashes[name] = file_hash
    link_attachment(conn, parent["id"], hashes["tiny"], None, "tiny.txt", "text/plain")
    link_attachment(conn, parent["id"], hashes["text"], "notes", "notes.md", "text/markdown")
    link_primary_attachment(conn, child["id"], hashes["chunked_inline"], "brief.md", "text/plain")
    link_attachment(conn, moved_id, hashes["external"], None, "big.bin", None)
    conn.close()
    return {
        "parent": parent,
        "child": child,
        "peer": peer,
        "moved_id": moved_id,
        "hashes": hashes,
        "blobs": blobs,
    }


def _fingerprint(db_path: Path) -> dict[str, list]:
    conn = sqlite3.connect(db_path)
    out: dict[str, list] = {}
    for table, spec in SYNCED_TABLES.items():
        if table == "tasks":
            cols = [
                r[1]
                for r in conn.execute("PRAGMA table_info(tasks)")
                if r[1] not in spec.local_columns
            ]
            out[table] = conn.execute(
                f"SELECT {', '.join(cols)} FROM tasks ORDER BY uuid"
            ).fetchall()
        else:
            assert spec.fingerprint_sql, table
            out[table] = conn.execute(spec.fingerprint_sql).fetchall()
    conn.close()
    return out


def _blob_bytes(db_path: Path) -> dict[str, bytes | None]:
    conn = get_connection(db_path)
    hashes = [r[0] for r in conn.execute("SELECT hash FROM attachments")]
    out = {h: get_attachment_content(conn, h, db_path) for h in hashes}
    conn.close()
    return out


def _outbox(db_path: Path) -> list[tuple]:
    conn = sqlite3.connect(db_path)
    rows = conn.execute("SELECT kind, key FROM sync_outbox").fetchall()
    conn.close()
    return rows


def test_round_trip_reproduces_every_synced_table(valt: FakeValtServer, tmp_path: Path) -> None:
    a = _machine(tmp_path, "a")
    seeded = _populate(a)

    _cli(a, "pull")  # adopts the (empty) remote and bootstraps content sync
    _cli(a, "push")
    assert _outbox(a) == []

    b = _machine(tmp_path, "b")
    _cli(b, "pull")

    left, right = _fingerprint(a), _fingerprint(b)
    for table in SYNCED_TABLES:
        assert left[table], f"fixture left {table} empty"
        assert left[table] == right[table], f"{table} differs after the round trip"
    assert _blob_bytes(a) == _blob_bytes(b)
    assert _blob_bytes(b)[seeded["hashes"]["external"]] == seeded["blobs"]["external"]
    external = b.parent / "files" / seeded["hashes"]["external"]
    assert external.read_bytes() == seeded["blobs"]["external"]
    # Pulled rows are not echoed back as local changes.
    assert _outbox(b) == []

    # Comments keep their sync identity, never the local autoincrement id.
    for row in valt.live("comment"):
        assert row["source_id"].startswith("comment:")
        assert "id" not in json.loads(row["content"])


def test_blobs_are_hex_and_fit_valts_limits(valt: FakeValtServer, tmp_path: Path) -> None:
    a = _machine(tmp_path, "a")
    seeded = _populate(a)
    _cli(a, "pull")
    _cli(a, "push")

    chunks = valt.live("attachment_chunk")
    assert chunks, "large blobs must travel as chunks"
    for row in valt.live("attachment") + chunks:
        assert len(row["content"]) <= MAX_CONTENT
        data = json.loads(row["content"]).get("data")
        if data:
            assert set(data) <= set("0123456789abcdef")
    manifests = {json.loads(r["content"])["hash"]: r for r in valt.live("attachment")}
    assert set(manifests) == set(seeded["hashes"].values())


def test_backfill_is_explicit_paced_and_idempotent(valt: FakeValtServer, tmp_path: Path) -> None:
    a = _machine(tmp_path, "a")
    _populate(a)
    conn = sqlite3.connect(a)
    conn.execute("DELETE FROM sync_outbox")  # as if written before content sync
    conn.commit()
    conn.close()

    _cli(a, "pull")
    _cli(a, "push")
    assert not valt.live("comment"), "history must not upload without a backfill"

    out = _cli(a, "backfill", "--dry-run")
    assert "comment" in out
    assert not valt.live("comment")

    _cli(a, "backfill")
    uploaded = len(valt.rows)
    seq = valt.seq
    assert valt.live("comment") and valt.live("attachment") and valt.live("alias")

    _cli(a, "backfill")  # second run: everything already present and unchanged
    assert len(valt.rows) == uploaded
    assert valt.seq == seq

    b = _machine(tmp_path, "b")
    _cli(b, "pull")
    assert _fingerprint(a) == _fingerprint(b)


def test_backfill_requires_content_bootstrap(valt: FakeValtServer, tmp_path: Path) -> None:
    a = _machine(tmp_path, "a")
    _populate(a)
    runner = CliRunner(env={"BLOON_DB_PATH": str(a), "BLOON_AUTO_SYNC": "0"})
    result = runner.invoke(main, ["cloud", "backfill"])
    assert result.exit_code == 1
    assert "bloon cloud pull" in result.output
    assert not valt.rows


def test_incremental_changes_and_deletes_propagate(valt: FakeValtServer, tmp_path: Path) -> None:
    a = _machine(tmp_path, "a")
    seeded = _populate(a)
    _cli(a, "pull")
    _cli(a, "push")
    b = _machine(tmp_path, "b")
    _cli(b, "pull")

    conn = get_connection(b)
    parent_id, child_id = seeded["parent"]["id"], seeded["child"]["id"]
    comments = conn.execute(
        "SELECT id, body FROM task_comments WHERE task_id = ? ORDER BY id", (parent_id,)
    ).fetchall()
    update_comment(conn, comments[0]["id"], "Edited on the second machine")
    delete_comment(conn, comments[1]["id"])
    add_comment(conn, child_id, "New on the second machine")
    remove_ref(conn, parent_id, "url", "https://example.test/a")
    add_ref(conn, child_id, "url", "https://example.test/b", "Second")
    remove_link(conn, parent_id, "relates_to", child_id)
    unlink_attachment(conn, parent_id, seeded["hashes"]["text"])
    conn.execute("UPDATE task_aliases SET session_id = 'session-example'")
    conn.commit()
    conn.close()

    _cli(b, "push")
    assert _outbox(b) == []
    _cli(a, "pull")
    assert _fingerprint(a) == _fingerprint(b)
    assert _outbox(a) == []


def test_deleted_task_content_is_dropped_not_held(valt: FakeValtServer, tmp_path: Path) -> None:
    a = _machine(tmp_path, "a")
    seeded = _populate(a)
    _cli(a, "pull")
    _cli(a, "push")
    conn = get_connection(a)
    delete_task(conn, seeded["peer"]["id"])
    delete_task(conn, seeded["parent"]["id"])  # cascades to the child
    conn.close()
    _cli(a, "push")
    parent_uuid = seeded["parent"]["uuid"]
    orphaned = [
        r for r in valt.live("comment") if json.loads(r["content"])["task_uuid"] == parent_uuid
    ]
    assert orphaned, "cascade deletes leave content entries live on the server"

    b = _machine(tmp_path, "b")
    _cli(b, "pull")
    conn = sqlite3.connect(b)
    held = conn.execute("SELECT kind, COUNT(*) FROM cloud_pending_content GROUP BY kind").fetchall()
    conn.close()
    # Comments, refs and links of deleted tasks are dropped, so nothing is
    # left waiting on a task that will never arrive.
    assert held == []
    assert _fingerprint(a) == _fingerprint(b)


def test_upgraded_peer_receives_content_pushed_before_it_upgraded(
    valt: FakeValtServer, tmp_path: Path
) -> None:
    """Content kinds use their own cursors, so a peer whose task cursor is
    already past newer entries still receives every comment."""
    a = _machine(tmp_path, "a")
    seeded = _populate(a)
    _cli(a, "pull")
    _cli(a, "push")
    conn = get_connection(a)
    delete_task(conn, seeded["peer"]["id"])
    conn.close()
    _cli(a, "push")

    b = _machine(tmp_path, "b")
    # B is still on a task-only client: its pull reaches the server head
    # without ever reading the content kinds interleaved in that range.
    real = cloud._manual_content_pull
    cloud._manual_content_pull = lambda *_args, **_kw: None
    try:
        _cli(b, "pull")
    finally:
        cloud._manual_content_pull = real
    conn = sqlite3.connect(b)
    cursor = int(
        conn.execute("SELECT value FROM cloud_state WHERE key = 'sync_cursor'").fetchone()[0]
    )
    assert conn.execute("SELECT COUNT(*) FROM task_comments").fetchone()[0] == 0
    conn.execute("DELETE FROM cloud_task_tombstones")  # old clients kept none
    conn.commit()
    conn.close()
    assert cursor >= max(r["change_seq"] for r in valt.live("comment"))

    _cli(b, "pull")  # upgraded: content streams start at 0 regardless
    assert _fingerprint(a) == _fingerprint(b)
    conn = sqlite3.connect(b)
    # The one-time tombstone scan learned about the task deleted earlier.
    assert conn.execute(
        "SELECT 1 FROM cloud_task_tombstones WHERE task_uuid = ?", (seeded["peer"]["uuid"],)
    ).fetchone()
    assert conn.execute("SELECT COUNT(*) FROM cloud_pending_content").fetchone()[0] == 0
    conn.close()


def test_automatic_sync_pushes_and_pulls_content(
    valt: FakeValtServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = _machine(tmp_path, "a")
    seeded = _populate(a)
    _cli(a, "pull")
    _cli(a, "push")
    b = _machine(tmp_path, "b")
    _cli(b, "pull")

    monkeypatch.setenv("BLOON_DB_PATH", str(b))
    monkeypatch.setenv("BLOON_AUTO_SYNC", "1")
    conn = get_connection(b)
    add_comment(conn, seeded["child"]["id"], "Written with automatic sync on")
    conn.close()
    cloud._run_automatic_sync("push")
    assert _outbox(b) == []

    monkeypatch.setenv("BLOON_DB_PATH", str(a))
    conn = get_connection(a)
    cloud._set_cloud_state(conn, "auto_sync_last_pull_at", "")
    conn.close()
    cloud._run_automatic_sync("pull")
    conn = sqlite3.connect(a)
    bodies = [r[0] for r in conn.execute("SELECT body FROM task_comments")]
    conn.close()
    assert "Written with automatic sync on" in bodies


def test_automatic_content_backlog_drains_without_blocking_task_push(
    valt: FakeValtServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = _machine(tmp_path, "a")
    seeded = _populate(a)
    _cli(a, "pull")
    _cli(a, "push")
    conn = get_connection(a)
    for n in range(cloud_content.AUTO_PUSH_MAX_ENTRIES + 5):
        add_comment(conn, seeded["child"]["id"], f"bulk {n}", commit=False)
    conn.commit()
    conn.execute("UPDATE tasks SET title = 'Renamed' WHERE id = ?", (seeded["peer"]["id"],))
    conn.commit()
    conn.close()

    monkeypatch.setenv("BLOON_DB_PATH", str(a))
    monkeypatch.setenv("BLOON_AUTO_SYNC", "1")
    cloud._run_automatic_sync("push")
    titles = [json.loads(r["content"]).get("title") for r in valt.live("task")]
    assert "Renamed" in titles
    # One bounded batch per command boundary, oldest first.
    assert len(_outbox(a)) == 5
    cloud._run_automatic_sync("push")
    assert _outbox(a) == []


def test_unbootstrapped_machine_does_not_auto_push_content(
    valt: FakeValtServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = _machine(tmp_path, "a")
    seeded = _populate(a)
    conn = get_connection(a)
    cloud._ensure_cloud_tables(conn)
    cloud._set_cloud_state(conn, "bootstrapped", "true")  # task sync only
    add_comment(conn, seeded["child"]["id"], "pending")
    conn.close()
    monkeypatch.setenv("BLOON_DB_PATH", str(a))
    monkeypatch.setenv("BLOON_AUTO_SYNC", "1")
    cloud._run_automatic_sync("push")
    assert not valt.live("comment")
    assert _outbox(a)


def test_conflicting_comment_edit_keeps_newer_and_logs(
    valt: FakeValtServer, tmp_path: Path
) -> None:
    a = _machine(tmp_path, "a")
    seeded = _populate(a)
    _cli(a, "pull")
    _cli(a, "push")
    b = _machine(tmp_path, "b")
    _cli(b, "pull")
    parent_id = seeded["parent"]["id"]

    def edit(db: Path, body: str) -> None:
        conn = get_connection(db)
        cid = conn.execute(
            "SELECT id FROM task_comments WHERE task_id = ? ORDER BY id LIMIT 1", (parent_id,)
        ).fetchone()[0]
        update_comment(conn, cid, body)
        conn.close()

    edit(b, "older edit on b")
    time.sleep(0.01)
    edit(a, "newer edit on a")
    _cli(b, "push")
    _cli(a, "pull")  # a's pending edit is newer: kept, conflict logged
    conn = sqlite3.connect(a)
    assert conn.execute("SELECT body FROM task_comments WHERE body = 'newer edit on a'").fetchone()
    assert conn.execute("SELECT 1 FROM cloud_conflicts WHERE resolution = 'local_wins'").fetchone()
    conn.close()
    _cli(a, "push")
    _cli(b, "pull")
    assert _fingerprint(a) == _fingerprint(b)


def test_machine_local_cap_records_attachment_as_missing(
    valt: FakeValtServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(cloud_content.MAX_ATTACHMENT_ENV, str(1_000_000))
    a = _machine(tmp_path, "a")
    seeded = _populate(a)
    _cli(a, "pull")
    _cli(a, "push")
    b = _machine(tmp_path, "b")
    _cli(b, "pull")
    big = seeded["hashes"]["external"]
    assert _blob_bytes(b)[big] is None  # recorded, bytes stayed on machine a
    left, right = _fingerprint(a), _fingerprint(b)
    assert left["task_attachments"] == right["task_attachments"]


# ---------------------------------------------------------------------------
# Comment identity and migration
# ---------------------------------------------------------------------------


def _downgrade_to_v22(conn: sqlite3.Connection) -> None:
    """Strip the content-sync schema so the database looks like one written before it."""
    for (name,) in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE 'trg_sync_%'"
    ).fetchall():
        conn.execute(f"DROP TRIGGER {name}")
    conn.execute("DROP INDEX IF EXISTS idx_comments_sync_id")
    conn.execute("ALTER TABLE task_comments DROP COLUMN sync_id")
    conn.execute("ALTER TABLE task_comments DROP COLUMN updated_at")
    conn.execute("DROP TABLE sync_outbox")
    conn.execute("DROP TABLE sync_apply_guard")
    conn.execute("UPDATE schema_version SET version = 22")
    conn.commit()


def test_migration_at_fleet_scale_assigns_ids_without_queuing_history(tmp_path: Path) -> None:
    path = tmp_path / "bloon.db"
    conn = get_connection(path)
    init_db(conn)
    create_project(conn, "project", "pd")
    _downgrade_to_v22(conn)
    task_rows = [
        (f"pd-{n}", f"00000000-0000-4000-8000-{n:012d}", f"Task {n}", "project")
        for n in range(1, 13_001)
    ]
    conn.executemany("INSERT INTO tasks (id, uuid, title, project) VALUES (?, ?, ?, ?)", task_rows)
    comment_rows = [(f"pd-{1 + n % 13_000}", f"Comment {n % 9_000}") for n in range(10_000)]
    # Identical duplicates on one task, as hooks sometimes post.
    comment_rows += [("pd-1", "Comment 0")] * 3
    conn.executemany(
        "INSERT INTO task_comments (task_id, body, created_at) "
        "VALUES (?, ?, '2026-01-01 00:00:00')",
        comment_rows,
    )
    conn.commit()

    started = time.monotonic()
    init_db(conn)
    elapsed = time.monotonic() - started

    assert conn.execute("SELECT version FROM schema_version").fetchone()[0] == SCHEMA_VERSION
    total, distinct, missing = conn.execute(
        "SELECT COUNT(*), COUNT(DISTINCT sync_id), SUM(sync_id IS NULL) FROM task_comments"
    ).fetchone()
    assert total == distinct == len(comment_rows)
    assert missing == 0
    assert conn.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0] == 0
    assert elapsed < 30, f"migration took {elapsed:.1f}s"

    ids = dict(conn.execute("SELECT id, sync_id FROM task_comments").fetchall())
    init_db(conn)  # idempotent: nothing reassigned
    assert dict(conn.execute("SELECT id, sync_id FROM task_comments").fetchall()) == ids

    # Change tracking is live after the upgrade.
    add_comment(conn, "pd-2", "after upgrade")
    assert conn.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0] == 1
    conn.close()


def test_shared_history_gets_the_same_comment_identity_on_both_machines(
    tmp_path: Path,
) -> None:
    """Machines that shared one Dropbox database hold the same comments under
    unrelated local ids. Both must derive the same sync key, or a backfill
    would upload every shared comment twice."""
    keys = []
    for name, filler in (("a", 0), ("b", 7)):
        path = tmp_path / name / "bloon.db"
        path.parent.mkdir()
        conn = get_connection(path)
        init_db(conn)
        create_project(conn, "project", "pd")
        _downgrade_to_v22(conn)
        conn.execute(
            "INSERT INTO tasks (id, uuid, title, project) "
            "VALUES ('pd-1', '00000000-0000-4000-8000-000000000001', 'Shared', 'project')"
        )
        for _ in range(filler):  # skew the autoincrement ids between machines
            conn.execute("INSERT INTO task_comments (task_id, body) VALUES ('pd-1', 'x')")
        conn.execute("DELETE FROM task_comments")
        conn.execute(
            "INSERT INTO task_comments (task_id, body, created_at) "
            "VALUES ('pd-1', 'Shared history', '2026-01-02 03:04:05')"
        )
        conn.commit()
        init_db(conn)
        keys.append(
            conn.execute(
                "SELECT id, sync_id FROM task_comments WHERE body = 'Shared history'"
            ).fetchone()
        )
        conn.close()
    assert keys[0][0] != keys[1][0]
    assert keys[0][1] == keys[1][1]


def test_new_comments_use_random_sync_ids(tmp_path: Path) -> None:
    conn = get_connection(tmp_path / "bloon.db")
    init_db(conn)
    create_project(conn, "project", "pd")
    task = create_task_with_next_id(conn, "Task", "project")
    one = add_comment(conn, task["id"], "same")
    two = add_comment(conn, task["id"], "same")
    conn.execute(
        "INSERT INTO task_comments (task_id, body) VALUES (?, 'raw insert')", (task["id"],)
    )
    ids = [r[0] for r in conn.execute("SELECT sync_id FROM task_comments ORDER BY id")]
    assert len(set(ids)) == 3 and all(ids)
    assert one != two
    conn.close()


# ---------------------------------------------------------------------------
# Registry: every table is synced or deliberately machine-local
# ---------------------------------------------------------------------------


def _all_tables(tmp_path: Path) -> set[str]:
    conn = get_connection(tmp_path / "bloon.db")
    init_db(conn)
    cloud._ensure_cloud_tables(conn)
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    conn.close()
    return names


def test_every_table_is_synced_or_declared_machine_local(tmp_path: Path) -> None:
    tables = _all_tables(tmp_path)
    synced, local = set(SYNCED_TABLES), set(MACHINE_LOCAL_TABLES)
    assert not synced & local
    unclassified = tables - synced - local
    assert not unclassified, (
        f"new table(s) {sorted(unclassified)}: add a sync kind for them or list them "
        "in bloon.sync_registry.MACHINE_LOCAL_TABLES with the reason"
    )
    stale = (synced | local) - tables
    assert not stale, f"registry names tables that no longer exist: {sorted(stale)}"


def test_every_column_of_a_synced_table_is_carried_or_declared_local(tmp_path: Path) -> None:
    conn = get_connection(tmp_path / "bloon.db")
    init_db(conn)
    create_project(conn, "project", "pd")
    task = create_task_with_next_id(conn, "Task", "project")
    entry = cloud._task_to_entry(dict(conn.execute("SELECT * FROM tasks").fetchone()), conn)
    carried = set(json.loads(entry["content"]))
    task_cols = {r[1] for r in conn.execute("PRAGMA table_info(tasks)")}
    missing = task_cols - carried - set(SYNCED_TABLES["tasks"].local_columns)
    assert not missing, f"task column(s) {sorted(missing)} are neither synced nor declared local"
    assert task["uuid"] in entry["source_id"]

    for table, spec in SYNCED_TABLES.items():
        if table == "tasks":
            continue
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        fingerprint = conn.execute(spec.fingerprint_sql).description
        assert fingerprint is not None
        # Every non-local column must reach the fingerprint, directly or via
        # the owning task's uuid (task_id / source_task_id / target_task_id).
        identity = {"task_id", "source_task_id", "target_task_id"}
        sql = spec.fingerprint_sql
        for col in cols - set(spec.local_columns) - identity:
            if table == "attachments" and col in {"content", "compression", "external_path"}:
                continue  # storage representation; compared as decoded bytes
            assert col in sql, f"{table}.{col} is not carried by sync"
    conn.close()


def test_task_entry_still_excludes_focus_and_local_state(tmp_path: Path) -> None:
    conn = get_connection(tmp_path / "bloon.db")
    init_db(conn)
    create_project(conn, "project", "pd")
    create_task_with_next_id(conn, "Task", "project")
    row = dict(conn.execute("SELECT * FROM tasks").fetchone())
    assert set(task_to_dict(row)) <= set(json.loads(cloud._task_to_entry(row, conn)["content"]))
    conn.close()


def test_outbox_survives_a_push_racing_a_newer_edit(tmp_path: Path) -> None:
    """A row re-dirtied while a push is in flight keeps its newer change."""
    path = tmp_path / "bloon.db"
    conn = get_connection(path)
    init_db(conn)
    create_project(conn, "project", "pd")
    task = create_task_with_next_id(conn, "Task", "project")
    cid = add_comment(conn, task["id"], "v1")
    selected = conn.execute("SELECT MAX(seq) FROM sync_outbox").fetchone()[0]
    update_comment(conn, cid, "v2")  # edit lands while the push is "in flight"
    conn.execute("DELETE FROM sync_outbox WHERE seq <= ?", (selected,))
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0] == 1
    conn.close()
    assert os.path.exists(path)


def test_automatic_push_leaves_large_attachments_for_manual_push(
    valt: FakeValtServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = _machine(tmp_path, "a")
    seeded = _populate(a)
    _cli(a, "pull")
    _cli(a, "push")
    conn = get_connection(a)
    big = random.Random(1).randbytes(cloud_content.AUTO_PUSH_MAX_BLOB_BYTES + 1)
    big_hash, _, _ = add_attachment_from_bytes(conn, big, a)
    link_attachment(conn, seeded["child"]["id"], big_hash, None, "big.bin", None)
    add_comment(conn, seeded["child"]["id"], "small change")
    conn.close()

    monkeypatch.setenv("BLOON_DB_PATH", str(a))
    monkeypatch.setenv("BLOON_AUTO_SYNC", "1")
    cloud._run_automatic_sync("push")
    assert _outbox(a) == [("attachment", big_hash)]
    conn = get_connection(a)
    assert "large attachment" in dict(cloud_content.status_rows(conn))["Pending Content (unpushed)"]
    conn.close()

    _cli(a, "push")
    assert _outbox(a) == []
    b = _machine(tmp_path, "b")
    _cli(b, "pull")
    assert _blob_bytes(b)[big_hash] == big
    assert _fingerprint(a) == _fingerprint(b)


def test_first_pull_keeps_a_record_of_overwritten_shared_history(
    valt: FakeValtServer, tmp_path: Path
) -> None:
    a = _machine(tmp_path, "a")
    seeded = _populate(a)
    _cli(a, "pull")
    _cli(a, "push")

    # b holds the same ref with a different label, from before content sync.
    b = _machine(tmp_path, "b")
    _cli(b, "pull")
    conn = sqlite3.connect(b)
    conn.execute("DELETE FROM cloud_state WHERE key = 'content_backfilled_at'")
    conn.execute(
        "UPDATE task_refs SET label = 'Local label' WHERE ref_value = 'https://example.test/a'"
    )
    conn.execute("DELETE FROM sync_outbox")
    conn.commit()
    conn.close()

    conn = get_connection(a)
    conn.execute(
        "UPDATE task_refs SET label = 'Remote label' WHERE ref_value = 'https://example.test/a'"
    )
    conn.commit()
    conn.close()
    _cli(a, "push")
    _cli(b, "pull")

    conn = sqlite3.connect(b)
    assert conn.execute(
        "SELECT label FROM task_refs WHERE ref_value = 'https://example.test/a'"
    ).fetchone() == ("Remote label",)
    kept = conn.execute(
        "SELECT local_snapshot FROM cloud_conflicts "
        "WHERE resolution = 'server_wins_before_backfill'"
    ).fetchall()
    conn.close()
    assert any("Local label" in row[0] for row in kept)
    assert seeded


def test_older_payload_without_task_extras_keeps_local_values(tmp_path: Path) -> None:
    """An entry from a client that predates the extras must not null them out."""
    conn = get_connection(tmp_path / "bloon.db")
    init_db(conn)
    create_project(conn, "project", "pd")
    task = create_task_with_next_id(conn, "Task", "project")
    conn.execute(
        "UPDATE tasks SET state_reason = ?, started_at = ? WHERE id = ?",
        ("blocked upstream", "2026-01-01T00:00:00", task["id"]),
    )
    conn.commit()
    payload = json.loads(
        cloud._task_to_entry(dict(conn.execute("SELECT * FROM tasks").fetchone()), conn)["content"]
    )
    for key in ("session_id", "session_source", "state_reason", "expectations", "started_at"):
        payload.pop(key)
    payload["title"] = "Retitled elsewhere"
    cloud._ensure_cloud_tables(conn)
    cloud._apply_remote_task(conn, task["id"], payload)
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task["id"],)).fetchone()
    assert row["title"] == "Retitled elsewhere"
    assert row["state_reason"] == "blocked upstream"
    assert row["started_at"] == "2026-01-01T00:00:00"


# ---------------------------------------------------------------------------
# Catching up on a large remote backlog
# ---------------------------------------------------------------------------


class _Clock:
    """Fake monotonic clock: every pull request costs a fixed amount of time."""

    def __init__(self, server: FakeValtServer, per_pull: float) -> None:
        self.now = 0.0
        real_pull = server.pull

        def pull(*args: object, **kwargs: object) -> SimpleNamespace:
            self.now += per_pull
            return real_pull(*args, **kwargs)

        server.pull = pull  # type: ignore[method-assign]

    def __call__(self) -> float:
        return self.now


def _command() -> None:
    """One ordinary command boundary: pull before, push after."""
    cloud._run_automatic_sync("pull")
    cloud._run_automatic_sync("push")


def _edit_comment(db_path: Path, sync_id: str, body: str) -> None:
    conn = get_connection(db_path)
    cid = conn.execute("SELECT id FROM task_comments WHERE sync_id = ?", (sync_id,)).fetchone()[0]
    update_comment(conn, cid, body)
    conn.close()


def _remote_comment(valt: FakeValtServer, sync_id: str) -> str:
    return json.loads(valt.rows[("bloon", f"comment:{sync_id}")]["content"])["body"]


def _remote_bodies(valt: FakeValtServer) -> set[str]:
    return {json.loads(r["content"])["body"] for r in valt.live("comment")}


def test_peer_behind_a_large_backlog_pushes_in_bounded_commands_without_stale_overwrite(
    valt: FakeValtServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = _machine(tmp_path, "a")
    seeded = _populate(a)
    _cli(a, "pull")
    _cli(a, "push")
    b = _machine(tmp_path, "b")
    _cli(b, "pull")
    conn = sqlite3.connect(a)
    shared = conn.execute(
        "SELECT sync_id FROM task_comments WHERE body = 'First comment, edited'"
    ).fetchone()[0]
    conn.close()

    # b edits a shared comment first; a edits it later, behind a backfill-sized
    # burst, so the newer remote version sits deep in b's unpulled tail.
    _edit_comment(b, shared, "older edit on b")
    time.sleep(0.01)
    backlog = 15 * cloud_content.ROWS.auto_page_limit
    conn = get_connection(a)
    for n in range(backlog):
        add_comment(conn, seeded["child"]["id"], f"backfill {n}", commit=False)
    conn.commit()
    conn.close()
    _edit_comment(a, shared, "newer edit on a")
    _cli(a, "push")
    assert _remote_comment(valt, shared) == "newer edit on a"

    conn = get_connection(b)
    add_comment(conn, seeded["parent"]["id"], "written on b while behind")
    conn.close()

    monkeypatch.setattr(cloud_content, "_monotonic", _Clock(valt, per_pull=0.5))
    monkeypatch.setenv("BLOON_DB_PATH", str(b))
    monkeypatch.setenv("BLOON_AUTO_SYNC", "1")

    _command()
    conn = get_connection(b)
    assert cloud_content.catching_up(conn)
    assert "catching up on comments" in dict(cloud_content.status_rows(conn))["Content Sync"]
    conn.close()
    # Still behind on rows: b's edit must not have overwritten a's newer one,
    # and its new comment waits rather than racing the tail.
    assert _remote_comment(valt, shared) == "newer edit on a"
    assert "written on b while behind" not in _remote_bodies(valt)

    commands = 1
    while "written on b while behind" not in _remote_bodies(valt):
        _command()
        commands += 1
        assert commands <= 3, "catch-up should take a bounded number of commands"
    # One automatic page per command would have needed 15 or more commands,
    # each at most once a minute.
    assert commands < backlog // cloud_content.ROWS.auto_page_limit

    assert _remote_comment(valt, shared) == "newer edit on a"
    conn = sqlite3.connect(b)
    assert conn.execute(
        "SELECT body FROM task_comments WHERE sync_id = ?", (shared,)
    ).fetchone() == ("newer edit on a",)
    assert conn.execute(
        "SELECT 1 FROM cloud_conflicts WHERE resolution = 'server_wins' "
        "AND local_snapshot LIKE '%older edit on b%'"
    ).fetchone()
    conn.close()
    conn = get_connection(b)
    assert not cloud_content.catching_up(conn)
    conn.close()
    assert _outbox(b) == []


def test_rows_push_while_attachments_are_still_catching_up(
    valt: FakeValtServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = _machine(tmp_path, "a")
    seeded = _populate(a)
    _cli(a, "pull")
    _cli(a, "push")
    b = _machine(tmp_path, "b")
    _cli(b, "pull")

    conn = get_connection(a)
    for n in range(60):
        file_hash, _, _ = add_attachment_from_bytes(conn, f"note {n}".encode(), a)
        link_attachment(conn, seeded["child"]["id"], file_hash, None, f"n{n}.txt", None)
    conn.close()
    _cli(a, "push")

    conn = get_connection(b)
    add_comment(conn, seeded["parent"]["id"], "row change on b")
    local_hash, _, _ = add_attachment_from_bytes(conn, b"attached on b", b)
    conn.close()

    monkeypatch.setattr(cloud_content, "_monotonic", _Clock(valt, per_pull=0.5))
    monkeypatch.setattr(cloud_content, "CATCHUP_SUGGEST_PULL_CHANGES", 5)
    monkeypatch.setenv("BLOON_DB_PATH", str(b))
    monkeypatch.setenv("BLOON_AUTO_SYNC", "1")

    _command()
    conn = get_connection(b)
    assert [s.name for s in cloud_content.blocked_streams(conn)] == ["blobs"]
    rows = dict(cloud_content.status_rows(conn))
    assert "catching up on attachments" in rows["Content Sync"]
    assert "1 wait for catch-up" in rows["Pending Content (unpushed)"]
    _label, value, suggest = cloud_content.backlog_row(conn, valt.seq)
    assert suggest and "bloon cloud pull" in value
    conn.close()
    # The rows stream reached its end, so the comment went out; the blob waits.
    assert "row change on b" in _remote_bodies(valt)
    assert ("bloon", f"attachment:{local_hash}") not in valt.rows
    assert _outbox(b) == [("attachment", local_hash)]

    status = CliRunner(env={"BLOON_DB_PATH": str(b), "BLOON_AUTO_SYNC": "0"}).invoke(
        main, ["cloud", "status"], catch_exceptions=False
    )
    assert "catching up" in status.output
    assert "bloon cloud pull" in status.output

    for _ in range(3):
        _command()
        if not _outbox(b):
            break
    assert _outbox(b) == []
    assert ("bloon", f"attachment:{local_hash}") in valt.rows
    _cli(a, "pull")
    assert _fingerprint(a)["task_attachments"] == _fingerprint(b)["task_attachments"]


def test_single_flag_block_from_an_older_client_still_holds_every_stream(
    tmp_path: Path,
) -> None:
    db = _machine(tmp_path, "a")
    conn = get_connection(db)
    cloud._ensure_cloud_tables(conn)
    create_project(conn, "project", "pd")
    task = create_task_with_next_id(conn, "Task", "project")
    add_comment(conn, task["id"], "pending")
    cloud._set_cloud_state(conn, "content_bootstrapped", "true")
    cloud._set_cloud_state(conn, "content_push_blocked", "true")
    assert len(cloud_content.blocked_streams(conn)) == len(cloud_content.STREAMS)
    assert not cloud_content.has_pending_auto_push(conn)
    conn.close()


def test_rename_reservation_and_redirects_reach_a_peer(
    valt: FakeValtServer, tmp_path: Path
) -> None:
    a = _machine(tmp_path, "a")
    conn = get_connection(a)
    create_project(conn, "alpha", "al")
    create_task_with_next_id(conn, "Renamed task", "alpha")
    conn.close()
    _cli(a, "pull")
    runner = CliRunner(env={"BLOON_DB_PATH": str(a), "BLOON_AUTO_SYNC": "0"})
    argv = ["project", "rename", "alpha", "beta", "--prefix", "be", "--reserve-alias", "--force"]
    result = runner.invoke(main, argv)
    assert result.exit_code == 0, result.output
    _cli(a, "push")
    assert valt.live("project_rename") and valt.live("alias")

    b = _machine(tmp_path, "b")
    _cli(b, "pull")
    runner = CliRunner(env={"BLOON_DB_PATH": str(b), "BLOON_AUTO_SYNC": "0"})
    result = runner.invoke(main, ["show", "al-1", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["id"] == "be-1"
    result = runner.invoke(main, ["project", "add", "gamma", "--prefix", "al"])
    assert result.exit_code != 0
    assert "reserved" in result.output and "'alpha'" in result.output


@pytest.mark.parametrize("record_first", [False, True], ids=["tasks-first", "record-first"])
def test_project_rename_replays_with_references_in_either_order(
    valt: FakeValtServer, tmp_path: Path, record_first: bool
) -> None:
    origin = _machine(tmp_path, "origin")
    peer = _machine(tmp_path, "peer")
    _cli(origin, "pull")
    with get_connection(origin) as conn:
        create_project(conn, "alpha", "al")
        create_project(conn, "other", "ot")
        parent = create_task_with_next_id(conn, "Parent", "alpha", description="See al-2")
        create_task_with_next_id(conn, "Child", "alpha", parent_id="al-1", blocked_by="al-1")
        create_task_with_next_id(conn, "Dependent", "other", blocked_by="al-2")
        add_comment(conn, "al-1", "See al-2")
        add_ref(conn, "al-1", "url", "https://example.test/parent")
        add_link(conn, "al-2", "relates_to", "ot-1")
        attachment, _, _ = add_attachment_from_bytes(conn, b"Example attachment", origin)
        link_attachment(conn, "al-1", attachment, filename="example.txt")
        conn.execute("INSERT INTO task_aliases (old_id, new_id) VALUES ('ex-1', 'al-1')")
    _cli(origin, "push")
    _cli(peer, "pull")
    with get_connection(peer) as conn:
        create_project(conn, "alpha", "al")
        conn.execute("UPDATE projects SET path = '/tmp/example' WHERE name = 'alpha'")
        conn.execute(
            "INSERT INTO focus (machine, worktree_root, task_id) VALUES (?, ?, 'al-1')",
            ("example", "/tmp/example"),
        )
        conn.execute("INSERT INTO work_queue (task_id, position) VALUES ('al-2', 1)")
        before = dict(conn.execute("SELECT uuid, updated_at FROM tasks"))

    with get_connection(origin) as conn:
        rename_project(conn, "alpha", "beta", "be", reserve_alias=True, rewrite_text=True)
        conn.execute("UPDATE tasks SET updated_at = '2030-01-01T00:00:00' WHERE project = 'beta'")
    _cli(origin, "push")

    hidden = {
        key: valt.rows.pop(key)
        for key, row in list(valt.rows.items())
        if (row["kind"] == "task") == record_first
    }
    if record_first:
        request_count = valt.push_requests
        runner = CliRunner(env={"BLOON_DB_PATH": str(peer), "BLOON_AUTO_SYNC": "1"})
        result = runner.invoke(main, ["list", "--global", "--json"], catch_exceptions=False)
        assert result.exit_code == 0, result.output
        assert valt.push_requests == request_count
    else:
        _cli(peer, "pull")
    with get_connection(peer) as conn:
        if record_first:
            assert dict(conn.execute("SELECT uuid, updated_at FROM tasks")) == before
            assert get_project(conn, "beta")["prefix"] == "be"
        else:
            assert conn.execute("SELECT project FROM tasks WHERE id = 'al-1'").fetchone()[0] == (
                "beta"
            )
    valt.rows.update(hidden)
    _cli(peer, "pull")

    with get_connection(peer) as conn:
        assert get_project(conn, "alpha") is None
        project = get_project(conn, "beta")
        assert (project["prefix"], project["path"]) == ("be", "/tmp/example")
        row = conn.execute("SELECT uuid, description FROM tasks WHERE id = 'be-1'").fetchone()
        assert tuple(row) == (parent["uuid"], "See be-2")
        row = conn.execute("SELECT parent_id, blocked_by FROM tasks WHERE id = 'be-2'").fetchone()
        assert tuple(row) == ("be-1", "be-1")
        blocker = conn.execute("SELECT blocked_by FROM tasks WHERE id = 'ot-1'").fetchone()
        assert blocker[0] == "be-2"
        assert tuple(conn.execute("SELECT task_id, body FROM task_comments").fetchone()) == (
            "be-1",
            "See be-2",
        )
        for table in ("task_refs", "task_attachments", "focus"):
            assert conn.execute(f"SELECT task_id FROM {table}").fetchone()[0] == "be-1"
        assert conn.execute("SELECT task_id FROM work_queue").fetchone()[0] == "be-2"
        link = conn.execute("SELECT source_task_id, target_task_id FROM task_links").fetchone()
        assert tuple(link) == ("be-2", "ot-1")
        assert resolve_task_alias(conn, "al-1") == resolve_task_alias(conn, "ex-1") == "be-1"
        assert get_prefix_reservation(conn, "al")["reserved"] == 1
        assert not conn.execute("SELECT 1 FROM task_aliases WHERE old_id = new_id").fetchone()
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        assert not cloud._has_pending_auto_push(conn)
    snapshot = _fingerprint(peer)
    with get_connection(peer) as conn:
        cloud._set_cloud_state(conn, cloud_content.ROWS.cursor_key, "0")
    _cli(peer, "pull")
    assert _fingerprint(peer) == snapshot
    assert _outbox(peer) == []


def _install_legacy_task_timestamp_trigger(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """DROP TRIGGER trg_tasks_updated_at;
           CREATE TRIGGER trg_tasks_updated_at AFTER UPDATE ON tasks
           WHEN NEW.updated_at IS OLD.updated_at BEGIN
             UPDATE tasks SET updated_at = '2030-01-01T00:00:00' WHERE id = NEW.id;
           END;"""
    )


def test_current_schema_repairs_legacy_task_timestamp_trigger(tmp_path: Path) -> None:
    peer = _machine(tmp_path, "peer")
    with get_connection(peer) as conn:
        create_project(conn, "alpha", "al")
        create_task_with_next_id(conn, "Task", "alpha")
        conn.execute("UPDATE tasks SET updated_at = '2000-01-01T00:00:00'")
        _install_legacy_task_timestamp_trigger(conn)
        assert conn.execute("SELECT version FROM schema_version").fetchone()[0] == SCHEMA_VERSION

    with get_connection(peer) as conn:
        init_db(conn)
        with cloud_content.applying_remote(conn):
            conn.execute("UPDATE tasks SET title = 'Remote edit'")
        assert conn.execute("SELECT updated_at FROM tasks").fetchone()[0] == "2000-01-01T00:00:00"
        conn.execute("UPDATE tasks SET title = 'Local edit'")
        assert conn.execute("SELECT updated_at FROM tasks").fetchone()[0] > "2000-01-01T00:00:00"


@pytest.mark.parametrize("stored", [True, False], ids=["stored", "pulled"])
def test_project_rename_replay_keeps_push_selection_with_legacy_trigger(
    valt: FakeValtServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored: bool
) -> None:
    peer = _machine(tmp_path, "peer")
    _cli(peer, "pull")
    monkeypatch.setenv("BLOON_DB_PATH", str(peer))
    with get_connection(peer) as conn:
        create_project(conn, "alpha", "al")
        create_project(conn, "other", "ot")
        clean = create_task_with_next_id(conn, "Clean", "alpha")
        dirty = create_task_with_next_id(conn, "Original", "alpha")
        dependent = create_task_with_next_id(
            conn, "Dependent", "other", parent_id="al-1", blocked_by="al-2"
        )
        cloud._mark_pushed(conn, "2000-02-01T00:00:00")
        conn.execute("UPDATE tasks SET updated_at = '2000-03-01T00:00:00' WHERE project = 'alpha'")
        conn.execute(
            "UPDATE tasks SET updated_at = '2000-01-01T00:00:00' WHERE uuid = ?",
            (dependent["uuid"],),
        )
        if stored:
            # Reproduce the half-applied state left by an older pull.
            with cloud_content.applying_remote(conn):
                conn.execute("UPDATE tasks SET project = 'beta' WHERE project = 'alpha'")
                conn.execute("INSERT INTO task_aliases (old_id, new_id) VALUES ('al-1', 'al-1')")
        cloud._record_remote_applied(conn, clean["uuid"])
        cloud._record_remote_applied(conn, dirty["uuid"])
        conn.execute(
            "UPDATE tasks SET title = 'Local edit', updated_at = '2000-04-01T00:00:00' "
            "WHERE uuid = ?",
            (dirty["uuid"],),
        )
        before = dict(conn.execute("SELECT uuid, updated_at FROM tasks"))
        assert not cloud._has_local_changes(conn, "al-1")
        assert cloud._has_local_changes(conn, "al-2")
        assert not cloud._has_local_changes(conn, "ot-1")
        _install_legacy_task_timestamp_trigger(conn)
        assert conn.execute("SELECT version FROM schema_version").fetchone()[0] == SCHEMA_VERSION

    origin = _machine(tmp_path, "origin")
    with get_connection(origin) as conn:
        create_project(conn, "alpha", "al")
        create_task_with_next_id(conn, "First", "alpha")
        create_task_with_next_id(conn, "Second", "alpha")
        rename_project(conn, "alpha", "beta", "be", reserve_alias=True)
        key = conn.execute("SELECT sync_id FROM project_renames").fetchone()[0]
        entries, _ = cloud_content.serialize(conn, "project_rename", key, origin)

    # Bypass init_db so timestamp preservation is tested with the legacy
    # trigger still installed, independent of schema repair at CLI entry.
    with get_connection(peer) as conn:
        if stored:
            entry = entries[0]
            with cloud_content.applying_remote(conn):
                applied = cloud_content.apply_entry(
                    conn, "project_rename", entry["source_id"], entry["content"], False, peer
                )
                assert applied == cloud_content.APPLIED
            cloud._replay_stored_project_renames(conn)
        else:
            valt.push(entries)
            cloud._pull(conn, full=False)

        assert get_project(conn, "beta")["prefix"] == "be"
        assert resolve_task_alias(conn, "al-1") == "be-1"
        assert resolve_task_alias(conn, "al-2") == "be-2"
        assert dict(conn.execute("SELECT uuid, updated_at FROM tasks")) == before
        assert not cloud._has_local_changes(conn, "be-1")
        assert cloud._has_local_changes(conn, "be-2")
        assert not cloud._has_local_changes(conn, "ot-1")
        title = conn.execute("SELECT title FROM tasks WHERE id = 'be-2'").fetchone()[0]
        assert title == "Local edit"
        assert tuple(
            conn.execute("SELECT parent_id, blocked_by FROM tasks WHERE id = 'ot-1'").fetchone()
        ) == ("be-1", "be-2")
    assert _outbox(peer) == []


@pytest.mark.parametrize("automatic", [False, True], ids=["manual", "automatic"])
def test_late_old_prefix_task_uses_current_project_and_id(
    valt: FakeValtServer, tmp_path: Path, automatic: bool
) -> None:
    origin = _machine(tmp_path, "origin")
    peer = _machine(tmp_path, "peer")
    late = _machine(tmp_path, "late")
    _cli(origin, "pull")
    with get_connection(origin) as conn:
        create_project(conn, "alpha", "al")
        create_task_with_next_id(conn, "Parent", "alpha")
    _cli(origin, "push")
    _cli(late, "pull")
    with get_connection(late) as conn:
        create_project(conn, "alpha", "al")
        child = create_task_with_next_id(
            conn, "Late task", "alpha", parent_id="al-1", blocked_by="al-1"
        )
    with get_connection(origin) as conn:
        rename_project(conn, "alpha", "beta", "be", reserve_alias=True)
    _cli(origin, "push")
    _cli(peer, "pull")
    _cli(late, "push")  # This sender has never seen the rename.
    if automatic:
        request_count = valt.push_requests
        runner = CliRunner(env={"BLOON_DB_PATH": str(peer), "BLOON_AUTO_SYNC": "1"})
        result = runner.invoke(main, ["list", "--global", "--json"], catch_exceptions=False)
        assert result.exit_code == 0, result.output
        assert valt.push_requests == request_count
    else:
        _cli(peer, "pull")
    with get_connection(peer) as conn:
        row = conn.execute(
            "SELECT id, project, parent_id, blocked_by FROM tasks WHERE uuid = ?", (child["uuid"],)
        ).fetchone()
        assert tuple(row) == ("be-2", "beta", "be-1", "be-1")
        assert resolve_task_alias(conn, "al-2") == "be-2"
        assert not cloud._has_pending_auto_push(conn)
    assert _outbox(peer) == []


@pytest.mark.parametrize("reverse", [False, True], ids=["chronological", "reverse"])
def test_project_rename_chain_converges_and_name_only_change_keeps_ids(
    valt: FakeValtServer, tmp_path: Path, reverse: bool
) -> None:
    origin = _machine(tmp_path, "origin")
    peer = _machine(tmp_path, "peer")
    _cli(origin, "pull")
    with get_connection(origin) as conn:
        create_project(conn, "alpha", "al")
        create_task_with_next_id(conn, "Task", "alpha")
    _cli(origin, "push")
    _cli(peer, "pull")
    with get_connection(peer) as conn:
        create_project(conn, "alpha", "al")
        conn.execute("UPDATE projects SET path = '/tmp/example' WHERE name = 'alpha'")
    with get_connection(origin) as conn:
        rename_project(conn, "alpha", "beta", "be", reserve_alias=True)
        rename_project(conn, "beta", "gamma", "be")
        entries = [
            entry
            for row in conn.execute("SELECT key FROM sync_outbox WHERE kind = 'project_rename'")
            for entry in cloud_content.serialize(conn, "project_rename", row["key"], origin)[0]
        ]
    entries.sort(key=lambda entry: json.loads(entry["content"])["renamed_at"], reverse=reverse)
    for entry in entries:
        valt.push([entry])
        _cli(peer, "pull")
    with get_connection(peer) as conn:
        assert not get_project(conn, "alpha") and not get_project(conn, "beta")
        assert get_project(conn, "gamma")["path"] == "/tmp/example"
        assert tuple(conn.execute("SELECT id, project FROM tasks").fetchone()) == ("be-1", "gamma")
        assert resolve_task_alias(conn, "al-1") == "be-1"
    assert _outbox(peer) == []


def test_project_rename_collision_can_reconcile_live_task(
    valt: FakeValtServer, tmp_path: Path
) -> None:
    origin = _machine(tmp_path, "origin")
    peer = _machine(tmp_path, "peer")
    _cli(origin, "pull")
    with get_connection(origin) as conn:
        create_project(conn, "alpha", "al")
        old = create_task_with_next_id(conn, "Source task", "alpha")
    _cli(origin, "push")
    _cli(peer, "pull")
    with get_connection(peer) as conn:
        create_project(conn, "beta", "be")
        holder = create_task_with_next_id(conn, "Local holder", "beta")
        conn.execute("UPDATE tasks SET title = 'Unpushed edit' WHERE uuid = ?", (old["uuid"],))
        conn.execute(
            "UPDATE tasks SET updated_at = '2030-01-01T00:00:00' WHERE uuid = ?", (old["uuid"],)
        )
        add_comment(conn, "al-1", "Keep my local comment")
    with get_connection(origin) as conn:
        rename_project(conn, "alpha", "beta", "be", reserve_alias=True)
    _cli(origin, "push")
    _cli(peer, "pull")
    _cli(peer, "pull")
    with get_connection(peer) as conn:
        assert dict(conn.execute("SELECT id, uuid FROM tasks")) == {
            "be-1": holder["uuid"],
            "al-1": old["uuid"],
        }
        assert len(cloud._load_id_collision_records(conn)) == 1
        assert resolve_task_alias(conn, "al-1") is None
    assert "Display-ID Collisions" in _cli(peer, "status")
    plan = json.loads(_cli(peer, "reconcile", "--json"))["collisions"]
    assert [(row["id"], row["incoming_uuid"]) for row in plan] == [("be-1", old["uuid"])]
    _cli(peer, "reconcile", "--apply", "--yes")
    with get_connection(peer) as conn:
        assert not cloud._load_id_collision_records(conn)
        assert dict(conn.execute("SELECT id, uuid FROM tasks")) == {
            plan[0]["new_id"]: holder["uuid"],
            "be-1": old["uuid"],
        }
        assert conn.execute("SELECT title FROM tasks WHERE id = 'be-1'").fetchone()[0] == (
            "Unpushed edit"
        )
        assert conn.execute("SELECT task_id FROM task_comments").fetchone()[0] == "be-1"
        assert resolve_task_alias(conn, "al-1") == "be-1"


def test_project_rename_leaves_a_reused_name_and_unreserved_prefix_alone(
    valt: FakeValtServer, tmp_path: Path
) -> None:
    peer = _machine(tmp_path, "peer")
    _cli(peer, "pull")
    with get_connection(peer) as conn:
        create_project(conn, "alpha", "al")
        original = create_task_with_next_id(conn, "Original project", "alpha")
        rename_project(conn, "alpha", "beta", "be")
        create_project(conn, "alpha", "al")
        reused = create_task_with_next_id(conn, "Independent project", "alpha")
    _cli(peer, "pull")
    with get_connection(peer) as conn:
        assert dict(conn.execute("SELECT id, uuid FROM tasks")) == {
            "be-1": original["uuid"],
            "al-1": reused["uuid"],
        }
        assert get_project(conn, "alpha")["prefix"] == "al"
        assert get_prefix_reservation(conn, "al") is None


@pytest.mark.parametrize("push_fails", [False, True], ids=["success", "failure"])
def test_rename_command_pushes_large_backlog_and_reports_failure(
    valt: FakeValtServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, push_fails: bool
) -> None:
    origin = _machine(tmp_path, "origin")
    _cli(origin, "pull")
    with get_connection(origin) as conn:
        create_project(conn, "alpha", "al")
        for seq in range(cloud._AUTO_PUSH_MAX_ENTRIES + 1):
            create_task_with_next_id(conn, f"Task {seq}", "alpha")
    _cli(origin, "push")
    before = valt.push_requests
    if push_fails:

        def reject_push(**_kwargs: object) -> None:
            raise RuntimeError("example network failure")

        monkeypatch.setattr(valt, "push", reject_push)

    runner = CliRunner(env={"BLOON_DB_PATH": str(origin), "BLOON_AUTO_SYNC": "1"})
    result = runner.invoke(
        main,
        ["project", "rename", "alpha", "beta", "--prefix", "be", "--reserve-alias", "--json"],
        catch_exceptions=False,
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["tasks_migrated"] == cloud._AUTO_PUSH_MAX_ENTRIES + 1
    with get_connection(origin) as conn:
        assert get_project(conn, "beta")["prefix"] == "be"
    if push_fails:
        assert "example network failure" in result.stderr
        assert "Run 'bloon cloud push' to retry" in result.stderr
        assert _outbox(origin)
    else:
        assert valt.push_requests >= before + 3
        assert valt.live("project_rename")
        assert all(json.loads(row["content"])["project"] == "beta" for row in valt.live("task"))
        assert _outbox(origin) == []


def _rename_pair(tmp_path: Path) -> tuple[Path, Path, dict]:
    origin = _machine(tmp_path, "origin")
    peer = _machine(tmp_path, "peer")
    _cli(origin, "pull")
    with get_connection(origin) as conn:
        create_project(conn, "alpha", "al")
        task = create_task_with_next_id(conn, "Source task", "alpha")
    _cli(origin, "push")
    _cli(peer, "pull")
    return origin, peer, task


def _push_task_row(valt: FakeValtServer, task: dict, **changes: object) -> None:
    entry = next(row for row in valt.live("task") if row["source_id"] == task["uuid"])
    valt.push([{**entry, "content": json.dumps({**json.loads(entry["content"]), **changes})}])


@pytest.mark.parametrize("legacy_alias", [False, True], ids=["current", "legacy"])
def test_pulled_task_move_redirects_old_id(
    valt: FakeValtServer, tmp_path: Path, legacy_alias: bool
) -> None:
    origin, peer, task = _rename_pair(tmp_path)
    with get_connection(origin) as conn:
        create_project(conn, "other", "ot")
        assert move_task(conn, "al-1", "other", "ot") == [("al-1", "ot-1")]
    with get_connection(peer) as conn:
        add_comment(conn, "al-1", "Peer comment")
    _cli(origin, "push")
    if legacy_alias:
        entry = valt.live("alias")[0]
        content = json.loads(entry["content"])
        content.pop("move_project", None)
        valt.push([{**entry, "content": json.dumps(content)}])
    _cli(peer, "pull")
    _cli(peer, "pull")
    with get_connection(peer) as conn:
        assert resolve_task_alias(conn, "al-1") == "ot-1"
        assert get_task(conn, "al-1")["uuid"] == get_task(conn, "ot-1")["uuid"] == task["uuid"]
        assert conn.execute("SELECT task_id FROM task_comments").fetchone()[0] == "ot-1"
        assert not conn.execute("SELECT 1 FROM cloud_pending_content").fetchone()


def test_pulled_task_move_waits_for_occupied_destination(
    valt: FakeValtServer, tmp_path: Path
) -> None:
    origin, peer, task = _rename_pair(tmp_path)
    with get_connection(origin) as conn:
        create_project(conn, "other", "ot")
        move_task(conn, "al-1", "other", "ot")
    with get_connection(peer) as conn:
        create_project(conn, "other", "ot")
        holder = create_task_with_next_id(conn, "Independent task", "other")
    _cli(origin, "push")
    _cli(peer, "pull")
    with get_connection(peer) as conn:
        assert get_task(conn, "al-1")["uuid"] == task["uuid"]
        assert get_task(conn, "ot-1")["uuid"] == holder["uuid"]
        assert resolve_task_alias(conn, "al-1") is None
        renumber_task_atomic(conn, "ot-1", "ot-2")
    _cli(peer, "pull")
    with get_connection(peer) as conn:
        assert resolve_task_alias(conn, "al-1") == "ot-1"
        assert get_task(conn, "ot-1")["uuid"] == task["uuid"]
        assert get_task(conn, "ot-2")["uuid"] == holder["uuid"]


def test_dry_run_pull_with_only_remote_rename_writes_nothing(
    valt: FakeValtServer, tmp_path: Path
) -> None:
    origin, peer, _ = _rename_pair(tmp_path)
    with get_connection(origin) as conn:
        rename_project(conn, "alpha", "beta", "be", reserve_alias=True)
        key = conn.execute("SELECT sync_id FROM project_renames").fetchone()[0]
        entries, _ = cloud_content.serialize(conn, "project_rename", key, origin)
    valt.push(entries)
    with get_connection(peer) as conn:
        before = list(conn.iterdump())
    _cli(peer, "pull", "--dry-run")
    with get_connection(peer) as conn:
        assert get_task(conn, "al-1")["id"] == "al-1"
        assert list(conn.iterdump()) == before


def test_dry_run_pull_leaves_missing_database_absent(valt: FakeValtServer, tmp_path: Path) -> None:
    path = tmp_path / "missing" / "bloon.db"
    _cli(path, "pull", "--dry-run")
    assert not path.parent.exists()


def test_rename_pulls_remote_edit_beyond_automatic_page_before_stamping(
    valt: FakeValtServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin, _, task = _rename_pair(tmp_path)
    with get_connection(origin) as conn:
        create_project(conn, "other", "ot")
        unrelated = create_task_with_next_id(conn, "Unrelated task", "other")
    _cli(origin, "push")
    _cli(origin, "pull")
    with get_connection(origin) as conn:
        conn.execute("UPDATE tasks SET updated_at = '2000-01-01T00:00:00' WHERE id = 'al-1'")
    _push_task_row(valt, unrelated, title="Unrelated change")
    _push_task_row(valt, task, updated_at="2000-01-02T00:00:00", description="Remote edit")
    pull = valt.pull

    def one_task_per_page(**kwargs: object) -> SimpleNamespace:
        if kwargs.get("kinds") == ["task"]:
            kwargs["limit"] = 1
        return pull(**kwargs)

    monkeypatch.setattr(valt, "pull", one_task_per_page)
    runner = CliRunner(env={"BLOON_DB_PATH": str(origin), "BLOON_AUTO_SYNC": "1"})
    result = runner.invoke(
        main, ["project", "rename", "alpha", "beta", "--prefix", "be", "--reserve-alias", "--json"]
    )
    assert result.exit_code == 0, result.output
    pushed = next(row for row in valt.live("task") if row["source_id"] == task["uuid"])
    assert json.loads(pushed["content"])["description"] == "Remote edit"
    with get_connection(origin) as conn:
        assert get_task(conn, "be-1")["description"] == "Remote edit"


def test_failed_rename_preflight_leaves_task_snapshot_unchanged(
    valt: FakeValtServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin, _, _ = _rename_pair(tmp_path)
    with get_connection(origin) as conn:
        before = get_task(conn, "al-1")
    push_requests = valt.push_requests

    def fail_pull(**_kwargs: object) -> None:
        raise RuntimeError("example read failure")

    monkeypatch.setattr(valt, "pull_all", fail_pull)
    runner = CliRunner(env={"BLOON_DB_PATH": str(origin), "BLOON_AUTO_SYNC": "1"})
    result = runner.invoke(
        main, ["project", "rename", "alpha", "beta", "--prefix", "be", "--reserve-alias", "--json"]
    )
    assert result.exit_code == 1
    assert not result.stdout
    assert "example read failure" in json.loads(result.stderr)["error"]
    assert valt.push_requests == push_requests
    with get_connection(origin) as conn:
        assert get_task(conn, "al-1") == before
        assert not get_project(conn, "beta")


def test_rename_replay_does_not_create_redirect_for_sequence_hole(
    valt: FakeValtServer, tmp_path: Path
) -> None:
    origin, peer, _ = _rename_pair(tmp_path)
    with get_connection(origin) as conn:
        conn.execute("UPDATE projects SET next_seq = 10 WHERE name = 'alpha'")
        create_task_with_next_id(conn, "Another source task", "alpha")
    _cli(origin, "push")
    _cli(peer, "pull")
    with get_connection(peer) as conn:
        create_project(conn, "beta", "be")
        conn.execute("UPDATE projects SET next_seq = 7 WHERE name = 'beta'")
        create_task_with_next_id(conn, "Independent destination task", "beta")
    with get_connection(origin) as conn:
        rename_project(conn, "alpha", "beta", "be", reserve_alias=True)
    _cli(origin, "push")
    _cli(peer, "pull")
    _cli(peer, "pull")
    with get_connection(peer) as conn:
        assert resolve_task_alias(conn, "al-7") is None
        assert resolve_task_alias(conn, "al-10") == "be-10"


def test_rename_chain_preserves_exact_registration_at_mixed_route(
    valt: FakeValtServer, tmp_path: Path
) -> None:
    origin, peer, task = _rename_pair(tmp_path)
    with get_connection(origin) as conn:
        rename_project(conn, "alpha", "beta", "be")
        rename_project(conn, "beta", "gamma", "ga")
    _cli(origin, "push")
    with get_connection(peer) as conn:
        create_project(conn, "beta", "al")
        independent = create_task_with_next_id(conn, "Independent task", "beta")
    _cli(peer, "pull")
    with get_connection(peer) as conn:
        assert get_project(conn, "beta")["prefix"] == "al"
        tasks = {
            row["uuid"]: (row["id"], row["project"])
            for row in conn.execute("SELECT uuid, id, project FROM tasks")
        }
        assert tasks[independent["uuid"]] == ("al-2", "beta")
        assert tasks[task["uuid"]] == ("ga-1", "gamma")


def _late_rename_collision(valt: FakeValtServer, tmp_path: Path) -> tuple[Path, str, str]:
    origin, peer, task = _rename_pair(tmp_path)
    with get_connection(origin) as conn:
        rename_project(conn, "alpha", "beta", "be", reserve_alias=True)
    _cli(origin, "push")
    _cli(peer, "pull")
    with get_connection(peer) as conn:
        conn.execute("UPDATE projects SET next_seq = 7 WHERE name = 'beta'")
        holder = create_task_with_next_id(conn, "Local holder", "beta")
    incoming_uuid = "00000000-0000-4000-8000-000000000001"
    entry = next(row for row in valt.live("task") if row["source_id"] == task["uuid"])
    incoming = {
        **json.loads(entry["content"]),
        "id": "al-7",
        "project": "alpha",
        "uuid": incoming_uuid,
    }
    valt.push([{**entry, "source_id": incoming_uuid, "content": json.dumps(incoming)}])
    _cli(peer, "pull")
    return peer, incoming_uuid, holder["uuid"]


@pytest.mark.parametrize("recovery", ["reconcile", "replay"])
def test_late_rename_collision_recovery_keeps_reserved_redirect(
    valt: FakeValtServer, tmp_path: Path, recovery: str
) -> None:
    peer, incoming_uuid, _ = _late_rename_collision(valt, tmp_path)
    if recovery == "reconcile":
        _cli(peer, "reconcile", "--apply", "--yes")
    else:
        with get_connection(peer) as conn:
            renumber_task_atomic(conn, "be-7", "be-8")
        _cli(peer, "pull")
    with get_connection(peer) as conn:
        assert get_task(conn, "be-7")["uuid"] == incoming_uuid
        assert resolve_task_alias(conn, "al-7") == "be-7"


@pytest.mark.parametrize("old_id_held", [False, True])
def test_reconcile_rescan_renumbers_normalized_id_holder(
    valt: FakeValtServer, tmp_path: Path, old_id_held: bool
) -> None:
    peer, incoming_uuid, holder_uuid = _late_rename_collision(valt, tmp_path)
    if old_id_held:
        with get_connection(peer) as conn:
            create_project(conn, "other", "ot")
            unrelated = create_task_with_next_id(conn, "Unrelated holder", "other")
            renumber_task_atomic(conn, unrelated["id"], "al-7")
    plan = json.loads(_cli(peer, "reconcile", "--rescan", "--json"))["collisions"]
    assert [(item["id"], item["local_uuid"], item["incoming_uuid"]) for item in plan] == [
        ("be-7", holder_uuid, incoming_uuid)
    ]
    _cli(peer, "reconcile", "--rescan", "--apply", "--yes")
    with get_connection(peer) as conn:
        assert get_task(conn, "be-7")["uuid"] == incoming_uuid
        if old_id_held:
            assert get_task(conn, "al-7")["uuid"] == unrelated["uuid"]


def test_pulled_alias_for_another_live_task_is_refused_and_recorded(
    valt: FakeValtServer, tmp_path: Path
) -> None:
    origin, peer, task = _rename_pair(tmp_path)
    with get_connection(peer) as conn:
        renumber_task_atomic(conn, "al-1", "be-1")
        create_project(conn, "alpha", "al")
        holder = create_task_with_next_id(conn, "Independent task", "alpha")
    with get_connection(origin) as conn:
        rename_project(conn, "alpha", "beta", "be", reserve_alias=True)
    _cli(origin, "push")
    _cli(peer, "pull")
    with get_connection(peer) as conn:
        assert get_task(conn, "al-1")["uuid"] == holder["uuid"]
        assert not conn.execute("SELECT 1 FROM task_aliases WHERE old_id = 'al-1'").fetchone()
        conflict = conn.execute(
            "SELECT local_snapshot, remote_snapshot FROM cloud_conflicts WHERE task_id = 'al-1'"
        ).fetchone()
        assert holder["uuid"] in conflict["local_snapshot"]
        assert task["uuid"] in conflict["remote_snapshot"]


def test_edit_uses_live_id_when_a_legacy_alias_shadows_it(tmp_path: Path) -> None:
    peer = _machine(tmp_path, "peer")
    with get_connection(peer) as conn:
        create_project(conn, "alpha", "al")
        holder = create_task_with_next_id(conn, "Live task", "alpha")
        target = create_task_with_next_id(conn, "Other task", "alpha")
        conn.execute("INSERT INTO task_aliases (old_id, new_id) VALUES (?, ?)", ("al-1", "al-2"))
        assert get_task(conn, "al-1")["uuid"] == holder["uuid"]
        assert update_task(conn, "al-1", title="Edited")["uuid"] == holder["uuid"]
        assert get_task(conn, "al-2")["title"] == target["title"]


@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_interrupted_project_rename_push_prints_committed_result_and_retry(
    valt: FakeValtServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, json_output: bool
) -> None:
    origin, _, _ = _rename_pair(tmp_path)
    with get_connection(origin) as conn:
        for seq in range(100):
            create_task_with_next_id(conn, f"Task {seq}", "alpha")
    push = valt.push
    requests_before = valt.push_requests

    def interrupt_after_first_batch(**kwargs: object) -> SimpleNamespace:
        if valt.push_requests > requests_before:
            raise KeyboardInterrupt
        print("Example push started", file=sys.stderr)
        return push(**kwargs)

    monkeypatch.setattr(valt, "push", interrupt_after_first_batch)
    runner = CliRunner(env={"BLOON_DB_PATH": str(origin), "BLOON_AUTO_SYNC": "1"})
    args = ["project", "rename", "alpha", "beta", "--prefix", "be", "--reserve-alias", "--force"]
    result = runner.invoke(main, [*args, "--json"] if json_output else args)
    assert result.exit_code == 1
    assert valt.push_requests == requests_before + 1
    with get_connection(origin) as conn:
        assert get_project(conn, "beta")["prefix"] == "be"
    if json_output:
        assert json.loads(result.stdout)["tasks_migrated"] == 101
    else:
        assert "Renamed project alpha -> beta" in result.stdout
    committed = '"tasks_migrated"' if json_output else "Renamed project alpha -> beta"
    assert result.output.index(committed) < result.output.index("Example push started")
    assert "Run 'bloon cloud push' to retry" in result.stderr
