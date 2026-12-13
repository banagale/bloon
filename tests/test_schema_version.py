import json
import os
from contextlib import closing
from uuid import UUID

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.db import SCHEMA_VERSION, get_connection, init_db


@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_cli_refuses_future_schema_without_touching_database(tmp_path, json_output):
    db_path = tmp_path / "test.db"
    future_version = SCHEMA_VERSION + 1
    with closing(get_connection(db_path)) as conn:
        init_db(conn)
        conn.execute("INSERT INTO tasks (id, title, project) VALUES ('pd-1', 'Task', 'product')")
        conn.execute("DROP TRIGGER trg_tasks_updated_at")
        conn.execute("UPDATE schema_version SET version = ?", (future_version,))
        conn.commit()

    os.utime(db_path, (1_700_000_000, 1_700_000_000))
    original_mtime = db_path.stat().st_mtime_ns
    original_content = db_path.read_bytes()

    args = ["list", "--global"]
    if json_output:
        args.append("--json")
    result = CliRunner(env={"BLOON_DB_PATH": str(db_path)}).invoke(main, args)

    assert result.exit_code == 1
    assert result.stdout == ""
    error = json.loads(result.stderr)["error"] if json_output else result.stderr
    assert f"Database schema version {future_version}" in error
    assert f"supported schema version {SCHEMA_VERSION}" in error
    assert "Upgrade Bloon" in error
    assert "Traceback" not in error
    assert db_path.read_bytes() == original_content
    assert db_path.stat().st_mtime_ns == original_mtime


def test_fresh_database_initializes_at_supported_version(tmp_path):
    with closing(get_connection(tmp_path / "test.db")) as conn:
        init_db(conn)

        assert conn.execute("SELECT version FROM schema_version").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
        assert conn.execute(
            "SELECT 1 FROM sqlite_schema WHERE type = 'trigger' AND name = 'trg_tasks_updated_at'"
        ).fetchone()


@pytest.mark.parametrize("version", [25, SCHEMA_VERSION], ids=["historical", "current"])
def test_supported_databases_initialize_and_repair_uuid_and_trigger(tmp_path, version):
    with closing(get_connection(tmp_path / "test.db")) as conn:
        init_db(conn)
        conn.execute("INSERT INTO tasks (id, title, project) VALUES ('pd-1', 'Task', 'product')")
        conn.execute("DROP TRIGGER trg_tasks_updated_at")
        conn.execute("UPDATE schema_version SET version = ?", (version,))
        conn.commit()

        init_db(conn)

        assert conn.execute("SELECT version FROM schema_version").fetchone()[0] == SCHEMA_VERSION
        assert UUID(conn.execute("SELECT uuid FROM tasks WHERE id = 'pd-1'").fetchone()[0])
        trigger = conn.execute(
            "SELECT sql FROM sqlite_schema WHERE type = 'trigger' AND name = 'trg_tasks_updated_at'"
        ).fetchone()
        assert "NOT EXISTS (SELECT 1 FROM sync_apply_guard)" in trigger[0]


@pytest.mark.parametrize(
    ("extra_version", "message"),
    [
        (SCHEMA_VERSION + 1, f"Database schema version {SCHEMA_VERSION + 1} exceeds"),
        (SCHEMA_VERSION - 1, "holds 2 versions"),
    ],
    ids=["future-second-row", "ambiguous"],
)
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_cli_reads_every_version_row_before_touching_database(
    tmp_path, extra_version, message, json_output
):
    db_path = tmp_path / "test.db"
    with closing(get_connection(db_path)) as conn:
        init_db(conn)
        conn.execute("DROP TRIGGER trg_tasks_updated_at")
        conn.execute("INSERT INTO schema_version (version) VALUES (?)", (extra_version,))
        conn.commit()

    os.utime(db_path, (1_700_000_000, 1_700_000_000))
    original_mtime = db_path.stat().st_mtime_ns
    original_content = db_path.read_bytes()

    args = ["list", "--global"] + (["--json"] if json_output else [])
    result = CliRunner(env={"BLOON_DB_PATH": str(db_path)}).invoke(main, args)

    assert result.exit_code == 1
    assert result.stdout == ""
    error = json.loads(result.stderr)["error"] if json_output else result.stderr
    assert message in error
    assert "Traceback" not in error
    assert db_path.read_bytes() == original_content
    assert db_path.stat().st_mtime_ns == original_mtime
