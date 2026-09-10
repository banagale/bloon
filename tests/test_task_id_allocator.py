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


