"""Tests for serialized friendly-ID allocation."""

import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from bloon.db import (
    create_project,
    create_task,
    create_task_with_next_id,
    get_connection,
    get_project,
    get_task,
    init_db,
    list_tasks,
)


def test_create_task_with_next_id_repairs_stale_counter() -> None:
    """Allocator skips existing task IDs even if projects.next_seq is stale."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        with closing(get_connection(db_path)) as conn:
            init_db(conn)
            create_project(conn, "test", "te")
            create_task(conn, "te-1", "Existing task", "test")
            conn.execute("UPDATE projects SET next_seq = 1 WHERE name = 'test'")
            conn.commit()

            task = create_task_with_next_id(conn, "New task", "test")

            assert task["id"] == "te-2"
            assert get_project(conn, "test")["next_seq"] == 3


def test_create_task_with_next_id_retries_candidate_conflict() -> None:
    """Allocator retries inside the transaction when the chosen ID conflicts."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        with closing(get_connection(db_path)) as conn:
            init_db(conn)
            create_project(conn, "test", "te")
            conn.execute(
                """
                CREATE TRIGGER force_te_1_conflict
                BEFORE INSERT ON tasks
                WHEN NEW.id = 'te-1'
                BEGIN
                    SELECT RAISE(ABORT, 'UNIQUE constraint failed: tasks.id');
                END
                """
            )
            conn.commit()

            task = create_task_with_next_id(conn, "Retried task", "test")

            assert task["id"] == "te-2"
            assert get_project(conn, "test")["next_seq"] == 3


def test_create_task_with_next_id_rejects_invalid_max_attempts() -> None:
    """Invalid retry budgets fail with a clear caller error."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        with closing(get_connection(db_path)) as conn:
            init_db(conn)
            create_project(conn, "test", "te")

            try:
                create_task_with_next_id(
                    conn,
                    "Impossible task",
                    "test",
                    max_attempts=0,
                )
            except ValueError as exc:
                assert str(exc) == "max_attempts must be at least 1"
            else:
                raise AssertionError("Expected ValueError for max_attempts=0")


def test_create_task_with_next_id_respects_outer_transaction() -> None:
    """Caller-owned transactions decide whether the inserted task commits."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        with closing(get_connection(db_path)) as conn:
            init_db(conn)
            create_project(conn, "test", "te")

            conn.execute("BEGIN IMMEDIATE")
            task = create_task_with_next_id(conn, "Rollback task", "test")
            assert task["id"] == "te-1"
            conn.rollback()

            assert get_task(conn, "te-1") is None
            assert get_project(conn, "test")["next_seq"] == 1


def test_two_machines_same_highwater_mint_disjoint_ids(monkeypatch) -> None:
    """[behavioral:new] Two machines at the same local high-water mark mint
    non-colliding friendly ids without create-time coordination.

    Reproduces the collision mechanism: both machines start from the same
    existing id (te-5). With per-machine offsets, machine A (offset 0) mints
    te-6 while machine B (offset 1_000_000) mints te-1000001. They cannot
    collide.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        a_path = Path(tmpdir) / "a.db"
        b_path = Path(tmpdir) / "b.db"
        for path in (a_path, b_path):
            with closing(get_connection(path)) as conn:
                init_db(conn)
                create_project(conn, "test", "te")
                # Both machines already hold te-5 (same high-water mark), e.g.
                # a shared row that synced to both before the fix.
                create_task(conn, "te-5", "Shared existing task", "test")
                conn.commit()

        monkeypatch.setenv("BLOON_MACHINE_OFFSET", "0")
        with closing(get_connection(a_path)) as conn:
            a_id = create_task_with_next_id(conn, "A's new task", "test")["id"]

        monkeypatch.setenv("BLOON_MACHINE_OFFSET", "1000000")
        with closing(get_connection(b_path)) as conn:
            b_id = create_task_with_next_id(conn, "B's new task", "test")["id"]

        assert a_id == "te-6"
        assert b_id == "te-1000001"
        assert a_id != b_id


def test_band_scoped_highwater_ignores_other_bands(monkeypatch) -> None:
    """A machine's counter is driven by its own band, not pulled foreign ids.

    After a machine at offset 0 has pulled a neighbour's high-band row
    (te-1000001), its next mint must stay in band 0 (te-6), not follow the
    global max into the neighbour's band and re-collide.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        with closing(get_connection(db_path)) as conn:
            init_db(conn)
            create_project(conn, "test", "te")
            create_task(conn, "te-5", "Local task", "test")
            # A row minted by the server machine (offset 1_000_000) that synced in.
            create_task(conn, "te-1000001", "Foreign pulled task", "test")
            conn.commit()

            monkeypatch.setenv("BLOON_MACHINE_OFFSET", "0")
            task = create_task_with_next_id(conn, "Next local task", "test")

            assert task["id"] == "te-6"


def test_offset_machine_first_mint_is_band_floor_plus_one(monkeypatch) -> None:
    """An offset machine with a stale low next_seq still starts inside its band."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        with closing(get_connection(db_path)) as conn:
            init_db(conn)
            create_project(conn, "test", "te")
            # Pre-existing origin-band rows and a stale low counter.
            create_task(conn, "te-42", "Old origin-band task", "test")
            conn.execute("UPDATE projects SET next_seq = 43 WHERE name = 'test'")
            conn.commit()

            monkeypatch.setenv("BLOON_MACHINE_OFFSET", "1000000")
            task = create_task_with_next_id(conn, "First server task", "test")

            assert task["id"] == "te-1000001"
            assert get_project(conn, "test")["next_seq"] == 1000002


def test_create_task_with_next_id_serializes_parallel_connections() -> None:
    """Parallel creators using separate SQLite connections get unique IDs."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        with closing(get_connection(db_path)) as conn:
            init_db(conn)
            create_project(conn, "test", "te")

        def create_one(index: int) -> str:
            with closing(get_connection(db_path)) as worker_conn:
                task = create_task_with_next_id(
                    worker_conn,
                    title=f"Concurrent task {index}",
                    project="test",
                )
                return task["id"]

        with ThreadPoolExecutor(max_workers=12) as executor:
            ids = list(executor.map(create_one, range(12)))

        assert set(ids) == {f"te-{i}" for i in range(1, 13)}

        with closing(get_connection(db_path)) as verify_conn:
            tasks = list_tasks(verify_conn, project="test")
            assert len(tasks) == 12
            assert get_project(verify_conn, "test")["next_seq"] == 13
