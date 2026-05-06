"""Tests for serialized friendly-ID allocation."""

import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from bloon.db import (
    create_project,
    create_task,
    create_task_with_next_id,
    get_connection,
    get_project,
    init_db,
    list_tasks,
)


def test_create_task_with_next_id_repairs_stale_counter():
    """Allocator skips existing task IDs even if projects.next_seq is stale."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)
        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Existing task", "test")
        conn.execute("UPDATE projects SET next_seq = 1 WHERE name = 'test'")
        conn.commit()

        task = create_task_with_next_id(conn, "New task", "test")

        assert task["id"] == "te-2"
        assert get_project(conn, "test")["next_seq"] == 3
        conn.close()


def test_create_task_with_next_id_retries_candidate_conflict():
    """Allocator retries inside the transaction when the chosen ID conflicts."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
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
        conn.close()


def test_create_task_with_next_id_serializes_parallel_connections():
    """Parallel creators using separate SQLite connections get unique IDs."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)
        create_project(conn, "test", "te")
        conn.close()

        def create_one(index: int) -> str:
            worker_conn = get_connection(db_path)
            try:
                task = create_task_with_next_id(
                    worker_conn,
                    title=f"Concurrent task {index}",
                    project="test",
                )
                return task["id"]
            finally:
                worker_conn.close()

        with ThreadPoolExecutor(max_workers=12) as executor:
            ids = list(executor.map(create_one, range(12)))

        assert set(ids) == {f"te-{i}" for i in range(1, 13)}

        verify_conn = get_connection(db_path)
        try:
            tasks = list_tasks(verify_conn, project="test")
            assert len(tasks) == 12
            assert get_project(verify_conn, "test")["next_seq"] == 13
        finally:
            verify_conn.close()
