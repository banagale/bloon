"""Tests for `bloon cloud reconcile` and the atomic renumber primitive.

Covers bl-582:
- [behavioral:new] reconcile lists collisions and renumbers one side to a free
  id, keeping uuid canonical and rewriting parent_id, blocked_by, and free-text.
- [behavioral:preserve] reconcile is dry-run by default; writes only on --apply.
- [governance] a DB backup is captured before any reconcile write.
"""

import json
import tempfile
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import cloud
from bloon.cli.main import main
from bloon.db import (
    create_project,
    create_task,
    get_connection,
    init_db,
    renumber_task_atomic,
    resolve_task_alias,
)

INCOMING_UUID = "d0f4d83f-e335-45f6-a622-fb24c777bf43"


def _seed_comment(conn, task_id: str, body: str) -> None:
    conn.execute(
        "INSERT INTO task_comments (task_id, body) VALUES (?, ?)", (task_id, body)
    )
    conn.commit()


def test_renumber_task_atomic_rewrites_all_reference_kinds() -> None:
    """Structured and free-text references all follow the renumber; uuid holds;
    no old->new alias is created (the freed id will be reassigned)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        with closing(get_connection(db_path)) as conn:
            init_db(conn)
            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Parent", "test")
            create_task(conn, "te-2", "Child", "test", parent_id="te-1")
            conn.execute("UPDATE tasks SET blocked_by = 'te-1' WHERE id = 'te-2'")
            create_task(
                conn,
                "te-3",
                "Refers to te-1 and te-10",
                "test",
                description="blocked on te-1 but not te-10 or te-1abc",
                done_when="- after te-1\n- unrelated te-100",
            )
            _seed_comment(conn, "te-3", "see te-1 and also te-15 here")
            conn.commit()

            original_uuid = conn.execute(
                "SELECT uuid FROM tasks WHERE id = 'te-1'"
            ).fetchone()["uuid"]

            renumber_task_atomic(conn, "te-1", "te-500")

            # Task itself moved, uuid preserved, old id freed.
            assert conn.execute("SELECT 1 FROM tasks WHERE id = 'te-1'").fetchone() is None
            moved = conn.execute("SELECT uuid FROM tasks WHERE id = 'te-500'").fetchone()
            assert moved is not None
            assert moved["uuid"] == original_uuid

            # Structured references.
            child = conn.execute(
                "SELECT parent_id, blocked_by FROM tasks WHERE id = 'te-2'"
            ).fetchone()
            assert child["parent_id"] == "te-500"
            assert child["blocked_by"] == "te-500"

            # Free-text references, word-boundary aware (te-10 / te-100 / te-15 kept).
            row = conn.execute(
                "SELECT description, done_when FROM tasks WHERE id = 'te-3'"
            ).fetchone()
            # te-10 (digit suffix) and te-1abc (alpha suffix) both left intact.
            assert row["description"] == "blocked on te-500 but not te-10 or te-1abc"
            assert row["done_when"] == "- after te-500\n- unrelated te-100"
            body = conn.execute(
                "SELECT body FROM task_comments WHERE task_id = 'te-3'"
            ).fetchone()["body"]
            assert body == "see te-500 and also te-15 here"

            # No alias hijack: te-1 does not resolve to the renumbered task.
            assert resolve_task_alias(conn, "te-1") is None


def _seed_collision_db(db_path: Path) -> str:
    """Create a local te-5 and record an incoming collision on that id."""
    with closing(get_connection(db_path)) as conn:
        init_db(conn)
        cloud._ensure_cloud_tables(conn)
        create_project(conn, "test", "te")
        for n in range(1, 6):
            create_task(conn, f"te-{n}", f"Local task {n}", "test")
        local_uuid = conn.execute("SELECT uuid FROM tasks WHERE id='te-5'").fetchone()[
            "uuid"
        ]
        cloud._set_cloud_state(
            conn,
            "id_collisions",
            json.dumps(
                [
                    {
                        "id": "te-5",
                        "incoming_uuid": INCOMING_UUID,
                        "local_uuid": local_uuid,
                        "incoming_title": "Different remote task",
                        "incoming_task": {
                            "id": "te-5",
                            "uuid": INCOMING_UUID,
                            "title": "Different remote task",
                            "project": "test",
                        },
                    }
                ]
            ),
        )
        conn.commit()
        return local_uuid


def test_reconcile_dry_run_lists_but_writes_nothing() -> None:
    """[behavioral:preserve] Default reconcile is a dry run: it reports the
    collision and leaves the shared DB untouched."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        local_uuid = _seed_collision_db(db_path)
        env = {"BLOON_DB_PATH": str(db_path), "BLOON_MACHINE_OFFSET": "0"}

        result = CliRunner().invoke(main, ["cloud", "reconcile", "--json"], env=env)

        assert result.exit_code == 0, result.output
        payload = json.loads(result.output)
        assert payload["applied"] is False
        assert len(payload["collisions"]) == 1
        c = payload["collisions"][0]
        assert c["id"] == "te-5"
        assert c["incoming_uuid"] == INCOMING_UUID
        assert c["new_id"] == "te-6"

        # Nothing was written.
        with closing(get_connection(db_path)) as conn:
            row = conn.execute("SELECT uuid FROM tasks WHERE id='te-5'").fetchone()
            assert row is not None and row["uuid"] == local_uuid
        assert not (db_path.parent / "backups").exists()


def test_reconcile_apply_renumbers_backs_up_and_clears_record() -> None:
    """[behavioral:new]+[governance] --apply --yes renumbers the local side into
    a free in-band id, keeps uuid canonical, snapshots the DB first, and clears
    the resolved collision record."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        local_uuid = _seed_collision_db(db_path)
        env = {"BLOON_DB_PATH": str(db_path), "BLOON_MACHINE_OFFSET": "0"}

        result = CliRunner().invoke(
            main, ["cloud", "reconcile", "--apply", "--yes"], env=env
        )

        assert result.exit_code == 0, result.output
        assert "Backup written" in result.output
        assert "Renumbered 1" in result.output

        with closing(get_connection(db_path)) as conn:
            # Local side moved to te-6, uuid unchanged.
            moved = conn.execute("SELECT uuid FROM tasks WHERE id='te-6'").fetchone()
            assert moved is not None and moved["uuid"] == local_uuid
            # Incoming task now occupies the freed id te-5 (fleet converges).
            taken = conn.execute("SELECT uuid FROM tasks WHERE id='te-5'").fetchone()
            assert taken is not None and taken["uuid"] == INCOMING_UUID
            # Collision record cleared; next_seq advanced past te-6.
            assert cloud._detect_id_collisions(conn) == []
            assert conn.execute(
                "SELECT next_seq FROM projects WHERE prefix='te'"
            ).fetchone()["next_seq"] >= 7
            # Push stays BLOCKED after reconcile: the operator must pull first so
            # any newer remote version is applied over the inserted snapshot
            # before a push can send it (stale-overwrite guard).
            assert cloud._get_cloud_state(conn, "auto_sync_push_blocked") == "true"

        # Governance: a backup snapshot exists and is a real SQLite file.
        backups = list((db_path.parent / "backups").glob("*pre-reconcile*"))
        assert len(backups) == 1
        assert backups[0].stat().st_size > 0


def test_reconcile_apply_json_requires_yes() -> None:
    """--apply --json without --yes refuses rather than writing unconfirmed."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        _seed_collision_db(db_path)
        env = {"BLOON_DB_PATH": str(db_path), "BLOON_MACHINE_OFFSET": "0"}

        result = CliRunner().invoke(
            main, ["cloud", "reconcile", "--apply", "--json"], env=env
        )

        assert result.exit_code == 1
        with closing(get_connection(db_path)) as conn:
            assert conn.execute("SELECT 1 FROM tasks WHERE id='te-5'").fetchone() is not None


def test_reconcile_reports_nothing_when_clean() -> None:
    """No recorded collisions -> a clean, no-op report."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        with closing(get_connection(db_path)) as conn:
            init_db(conn)
            cloud._ensure_cloud_tables(conn)
            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Only task", "test")
            conn.commit()
        env = {"BLOON_DB_PATH": str(db_path), "BLOON_MACHINE_OFFSET": "0"}

        result = CliRunner().invoke(main, ["cloud", "reconcile"], env=env)

        assert result.exit_code == 0, result.output
        assert "No display-id collisions" in result.output


class _FakeEntry:
    def __init__(self, source_id, content, is_deleted=False):
        self.source_id = source_id
        self.content = content
        self.is_deleted = is_deleted


class _FakeSync:
    def __init__(self, entries):
        self._entries = entries

    def pull_all(self, cursor=0, producers=None, kinds=None):
        return list(self._entries), len(self._entries)


class _FakeClient:
    def __init__(self, entries):
        self.sync = _FakeSync(entries)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_reconcile_rescan_finds_unrecorded_collision(monkeypatch) -> None:
    """--rescan discovers a collision that was never recorded, by scanning the
    full remote corpus, and can heal it."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        with closing(get_connection(db_path)) as conn:
            init_db(conn)
            cloud._ensure_cloud_tables(conn)
            create_project(conn, "test", "te")
            for n in range(1, 6):
                create_task(conn, f"te-{n}", f"Local task {n}", "test")
            local_uuid = conn.execute(
                "SELECT uuid FROM tasks WHERE id='te-5'"
            ).fetchone()["uuid"]
            conn.commit()

        # Remote holds te-5 under a DIFFERENT uuid; nothing was ever recorded.
        remote = [
            _FakeEntry(
                source_id=INCOMING_UUID,
                content=json.dumps(
                    {"id": "te-5", "title": "Remote te-5", "project": "test"}
                ),
            )
        ]
        monkeypatch.setattr(cloud, "_get_valt_client", lambda: _FakeClient(remote))
        env = {"BLOON_DB_PATH": str(db_path), "BLOON_MACHINE_OFFSET": "0"}

        # Record-based (default) sees nothing; rescan finds it.
        default_run = CliRunner().invoke(main, ["cloud", "reconcile"], env=env)
        assert "No display-id collisions" in default_run.output

        rescan = CliRunner().invoke(
            main, ["cloud", "reconcile", "--rescan", "--json"], env=env
        )
        assert rescan.exit_code == 0, rescan.output
        payload = json.loads(rescan.output)
        assert [c["id"] for c in payload["collisions"]] == ["te-5"]
        assert payload["collisions"][0]["new_id"] == "te-6"

        applied = CliRunner().invoke(
            main, ["cloud", "reconcile", "--rescan", "--apply", "--yes"], env=env
        )
        assert applied.exit_code == 0, applied.output
        with closing(get_connection(db_path)) as conn:
            # Local moved to te-6; incoming now holds the freed te-5 (converged).
            moved = conn.execute("SELECT uuid FROM tasks WHERE id='te-6'").fetchone()
            assert moved is not None and moved["uuid"] == local_uuid
            taken = conn.execute("SELECT uuid FROM tasks WHERE id='te-5'").fetchone()
            assert taken is not None and taken["uuid"] == INCOMING_UUID


def test_reconcile_refuses_n_way_collision_before_any_write() -> None:
    """N-way (two remote uuids claim one local id) fails closed before writing,
    so a partial reconcile cannot commit the first move then fail the second."""
    other_uuid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        with closing(get_connection(db_path)) as conn:
            init_db(conn)
            cloud._ensure_cloud_tables(conn)
            create_project(conn, "test", "te")
            create_task(conn, "te-5", "Local", "test")
            local_uuid = conn.execute(
                "SELECT uuid FROM tasks WHERE id='te-5'"
            ).fetchone()["uuid"]

            def rec(u):
                return {
                    "id": "te-5",
                    "incoming_uuid": u,
                    "local_uuid": local_uuid,
                    "incoming_title": f"remote {u[:4]}",
                    "incoming_task": {"id": "te-5", "uuid": u, "title": "r", "project": "test"},
                }

            cloud._set_cloud_state(
                conn, "id_collisions", json.dumps([rec(INCOMING_UUID), rec(other_uuid)])
            )
            conn.commit()

        env = {"BLOON_DB_PATH": str(db_path), "BLOON_MACHINE_OFFSET": "0"}
        result = CliRunner().invoke(
            main, ["cloud", "reconcile", "--apply", "--yes"], env=env
        )
        assert result.exit_code != 0
        # No write happened: te-5 still holds the original local task.
        with closing(get_connection(db_path)) as conn:
            row = conn.execute("SELECT uuid FROM tasks WHERE id='te-5'").fetchone()
            assert row is not None and row["uuid"] == local_uuid
        assert not (db_path.parent / "backups").exists()


def test_replay_reinserts_skipped_row_once_id_is_free() -> None:
    """A row skipped behind the cursor is re-inserted by replay once its id is
    free, so an ordinary pull converges instead of leaving it lost."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        with closing(get_connection(db_path)) as conn:
            init_db(conn)
            cloud._ensure_cloud_tables(conn)
            create_project(conn, "test", "te")
            # te-5's id is FREE locally (the local side already moved away),
            # and a record carries the skipped incoming payload.
            cloud._set_cloud_state(
                conn,
                "id_collisions",
                json.dumps(
                    [
                        {
                            "id": "te-5",
                            "incoming_uuid": INCOMING_UUID,
                            "local_uuid": "old-local",
                            "incoming_title": "Skipped remote",
                            "incoming_task": {
                                "id": "te-5",
                                "uuid": INCOMING_UUID,
                                "title": "Skipped remote",
                                "project": "test",
                            },
                        }
                    ]
                ),
            )
            conn.commit()

            replayed = cloud._replay_resolved_id_collisions(conn)
            assert replayed == 1
            row = conn.execute("SELECT uuid FROM tasks WHERE id='te-5'").fetchone()
            assert row is not None and row["uuid"] == INCOMING_UUID
            # Record cleared once converged.
            assert cloud._load_id_collision_records(conn) == []


def test_collision_records_are_not_evicted_at_fifty() -> None:
    """Unresolved collision records are recovery state and must not be capped;
    the 51st must not evict the 1st."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        with closing(get_connection(db_path)) as conn:
            init_db(conn)
            cloud._ensure_cloud_tables(conn)
            for i in range(60):
                task_dict = {
                    "id": f"te-{i}",
                    "uuid": f"uuid-{i}",
                    "title": f"t{i}",
                    "project": "test",
                }
                cloud._record_id_collision(conn, task_dict, f"remote-{i}")
            recs = cloud._load_id_collision_records(conn)
            assert len(recs) == 60
            assert any(r["id"] == "te-0" for r in recs)  # first not evicted


def test_insert_remote_task_rejects_malformed_even_on_collision() -> None:
    """A payload missing required fields is a hard failure, not a skippable
    collision, even when its id collides locally. This keeps genuine invalid
    content a pull failure rather than a recoverable collision record."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        with closing(get_connection(db_path)) as conn:
            init_db(conn)
            create_project(conn, "test", "te")
            create_task(conn, "te-5", "Local", "test")  # id te-5 taken locally
            conn.commit()

            # Colliding id, but no title/project -> must raise, not return False.
            with pytest.raises(ValueError):
                cloud._insert_remote_task(conn, {"id": "te-5"}, "some-other-uuid")


def test_reconcile_refuses_malformed_payload_before_write() -> None:
    """A collision whose recorded payload is uninsertable fails closed before
    any renumber, so the local side is never partially moved."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        with closing(get_connection(db_path)) as conn:
            init_db(conn)
            cloud._ensure_cloud_tables(conn)
            create_project(conn, "test", "te")
            create_task(conn, "te-5", "Local", "test")
            local_uuid = conn.execute(
                "SELECT uuid FROM tasks WHERE id='te-5'"
            ).fetchone()["uuid"]
            cloud._set_cloud_state(
                conn,
                "id_collisions",
                json.dumps(
                    [
                        {
                            "id": "te-5",
                            "incoming_uuid": INCOMING_UUID,
                            "local_uuid": local_uuid,
                            "incoming_title": "malformed",
                            # Missing title/project: uninsertable.
                            "incoming_task": {"id": "te-5", "uuid": INCOMING_UUID},
                        }
                    ]
                ),
            )
            conn.commit()

        env = {"BLOON_DB_PATH": str(db_path), "BLOON_MACHINE_OFFSET": "0"}
        result = CliRunner().invoke(
            main, ["cloud", "reconcile", "--apply", "--yes"], env=env
        )
        assert result.exit_code != 0
        with closing(get_connection(db_path)) as conn:
            row = conn.execute("SELECT uuid FROM tasks WHERE id='te-5'").fetchone()
            assert row is not None and row["uuid"] == local_uuid  # untouched
        assert not (db_path.parent / "backups").exists()  # failed before backup


def test_manual_push_is_blocked_after_reconcile_until_pull() -> None:
    """[P0] The push block reconcile sets is enforced on the MANUAL push path,
    not just automatic sync, and clears after a pull."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        _seed_collision_db(db_path)
        env = {"BLOON_DB_PATH": str(db_path), "BLOON_MACHINE_OFFSET": "0"}

        applied = CliRunner().invoke(
            main, ["cloud", "reconcile", "--apply", "--yes"], env=env
        )
        assert applied.exit_code == 0, applied.output

        blocked = CliRunner().invoke(main, ["cloud", "push"], env=env)
        assert blocked.exit_code != 0
        assert "blocked" in blocked.output.lower()

        # Simulate a successful pull clearing the block; push no longer refuses
        # on the block (it may still fail for lack of a configured server, but
        # not with the block message).
        with closing(get_connection(db_path)) as conn:
            cloud._set_cloud_state(conn, "auto_sync_push_blocked", "false")
            conn.commit()
        after = CliRunner().invoke(main, ["cloud", "push"], env=env)
        assert "blocked until a successful" not in after.output.lower()


def test_detect_skips_collision_already_converged() -> None:
    """[P1] A record whose incoming uuid is already present locally (converged
    under a renumbered id) is not reported as live, so reconcile does not
    needlessly renumber the local task."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        with closing(get_connection(db_path)) as conn:
            init_db(conn)
            cloud._ensure_cloud_tables(conn)
            create_project(conn, "test", "te")
            create_task(conn, "te-5", "Local A", "test")
            local_uuid = conn.execute(
                "SELECT uuid FROM tasks WHERE id='te-5'"
            ).fetchone()["uuid"]
            # B already converged locally under a renumbered id.
            create_task(conn, "te-1000007", "Remote B (converged)", "test")
            conn.execute(
                "UPDATE tasks SET uuid = ? WHERE id = 'te-1000007'", (INCOMING_UUID,)
            )
            cloud._set_cloud_state(
                conn,
                "id_collisions",
                json.dumps(
                    [
                        {
                            "id": "te-5",
                            "incoming_uuid": INCOMING_UUID,
                            "local_uuid": local_uuid,
                            "incoming_title": "Remote B",
                            "incoming_task": {
                                "id": "te-5",
                                "uuid": INCOMING_UUID,
                                "title": "Remote B",
                                "project": "test",
                            },
                        }
                    ]
                ),
            )
            conn.commit()
            assert cloud._detect_id_collisions(conn) == []

        env = {"BLOON_DB_PATH": str(db_path), "BLOON_MACHINE_OFFSET": "0"}
        result = CliRunner().invoke(main, ["cloud", "reconcile", "--apply", "--yes"], env=env)
        assert result.exit_code == 0, result.output
        with closing(get_connection(db_path)) as conn:
            # A was left alone.
            row = conn.execute("SELECT uuid FROM tasks WHERE id='te-5'").fetchone()
            assert row is not None and row["uuid"] == local_uuid


def test_insert_remote_task_reports_uniqueness_ignore_as_not_inserted() -> None:
    """[P1] INSERT OR IGNORE that no-ops on the uuid uniqueness returns False,
    not an unconditional True."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        with closing(get_connection(db_path)) as conn:
            init_db(conn)
            create_project(conn, "test", "te")
            create_task(conn, "te-5", "Existing", "test")
            existing_uuid = conn.execute(
                "SELECT uuid FROM tasks WHERE id='te-5'"
            ).fetchone()["uuid"]
            conn.commit()

            # Free id te-9, but the uuid already exists -> ignored insert.
            inserted = cloud._insert_remote_task(
                conn,
                {"id": "te-9", "uuid": existing_uuid, "title": "dup", "project": "test"},
                existing_uuid,
            )
            assert inserted is False
            assert conn.execute("SELECT 1 FROM tasks WHERE id='te-9'").fetchone() is None


def test_insert_rejects_malformed_optional_field_before_collision() -> None:
    """[P1] A colliding payload with a malformed optional field (tags: 123) is a
    hard failure before the collision short-circuit, not a recoverable record."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        with closing(get_connection(db_path)) as conn:
            init_db(conn)
            create_project(conn, "test", "te")
            create_task(conn, "te-5", "Local", "test")  # te-5 taken
            conn.commit()
            with pytest.raises(ValueError):
                cloud._insert_remote_task(
                    conn,
                    {"id": "te-5", "title": "x", "project": "test", "tags": 123},
                    "other-uuid",
                )


def test_reconcile_refuses_malformed_optional_field_before_write() -> None:
    """[P1] reconcile fails closed on a stored payload with a malformed optional
    field, before backup or any rename (no partial reconcile)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        with closing(get_connection(db_path)) as conn:
            init_db(conn)
            cloud._ensure_cloud_tables(conn)
            create_project(conn, "test", "te")
            create_task(conn, "te-5", "Local", "test")
            local_uuid = conn.execute(
                "SELECT uuid FROM tasks WHERE id='te-5'"
            ).fetchone()["uuid"]
            cloud._set_cloud_state(
                conn,
                "id_collisions",
                json.dumps(
                    [
                        {
                            "id": "te-5",
                            "incoming_uuid": INCOMING_UUID,
                            "local_uuid": local_uuid,
                            "incoming_title": "bad",
                            "incoming_task": {
                                "id": "te-5",
                                "title": "bad",
                                "project": "test",
                                "tags": 123,  # malformed optional field
                            },
                        }
                    ]
                ),
            )
            conn.commit()
        env = {"BLOON_DB_PATH": str(db_path), "BLOON_MACHINE_OFFSET": "0"}
        result = CliRunner().invoke(
            main, ["cloud", "reconcile", "--apply", "--yes"], env=env
        )
        assert result.exit_code != 0
        with closing(get_connection(db_path)) as conn:
            row = conn.execute("SELECT uuid FROM tasks WHERE id='te-5'").fetchone()
            assert row is not None and row["uuid"] == local_uuid
        assert not (db_path.parent / "backups").exists()


def test_replay_does_not_wedge_on_malformed_payload() -> None:
    """[P1] A malformed stored payload (id free) does not raise during replay,
    so it cannot wedge automatic pull; the record is left for manual handling."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        with closing(get_connection(db_path)) as conn:
            init_db(conn)
            cloud._ensure_cloud_tables(conn)
            create_project(conn, "test", "te")  # te-5 is FREE
            cloud._set_cloud_state(
                conn,
                "id_collisions",
                json.dumps(
                    [
                        {
                            "id": "te-5",
                            "incoming_uuid": INCOMING_UUID,
                            "local_uuid": None,
                            "incoming_title": "bad",
                            "incoming_task": {
                                "id": "te-5",
                                "title": "bad",
                                "project": "test",
                                "tags": 123,
                            },
                        }
                    ]
                ),
            )
            conn.commit()

            replayed = cloud._replay_resolved_id_collisions(conn)  # must not raise
            assert replayed == 0
            assert conn.execute("SELECT 1 FROM tasks WHERE id='te-5'").fetchone() is None
            assert len(cloud._load_id_collision_records(conn)) == 1  # kept


def test_rescan_skips_collision_already_converged(monkeypatch) -> None:
    """[P1] --rescan applies the same already-converged-uuid rule as record-based
    detection: a remote row whose uuid is already local (reconciled here, only
    the remote's old snapshot lingers) is not a live collision, so A is left."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        with closing(get_connection(db_path)) as conn:
            init_db(conn)
            cloud._ensure_cloud_tables(conn)
            create_project(conn, "test", "te")
            create_task(conn, "te-5", "Local A", "test")
            local_uuid = conn.execute(
                "SELECT uuid FROM tasks WHERE id='te-5'"
            ).fetchone()["uuid"]
            # B already reconciled locally to te-1000007 (its uuid present).
            create_task(conn, "te-1000007", "Local B (converged)", "test")
            conn.execute(
                "UPDATE tasks SET uuid = ? WHERE id = 'te-1000007'", (INCOMING_UUID,)
            )
            conn.commit()

        # Remote still carries B's stale te-5 snapshot, awaiting the renumber push.
        remote = [
            _FakeEntry(
                source_id=INCOMING_UUID,
                content=json.dumps({"id": "te-5", "title": "B", "project": "test"}),
            )
        ]
        monkeypatch.setattr(cloud, "_get_valt_client", lambda: _FakeClient(remote))
        env = {"BLOON_DB_PATH": str(db_path), "BLOON_MACHINE_OFFSET": "0"}

        listing = CliRunner().invoke(
            main, ["cloud", "reconcile", "--rescan", "--json"], env=env
        )
        assert listing.exit_code == 0, listing.output
        assert json.loads(listing.output)["collisions"] == []

        applied = CliRunner().invoke(
            main, ["cloud", "reconcile", "--rescan", "--apply", "--yes"], env=env
        )
        assert applied.exit_code == 0, applied.output
        with closing(get_connection(db_path)) as conn:
            row = conn.execute("SELECT uuid FROM tasks WHERE id='te-5'").fetchone()
            assert row is not None and row["uuid"] == local_uuid  # A untouched
