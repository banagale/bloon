"""A new peer adopts history without queuing a bulk overwrite."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from bloon.cli import cloud, main
from bloon.db import create_project, create_task_with_next_id, get_connection, init_db


@pytest.mark.parametrize("existing", [False, True])
def test_initial_pull_only_baselines_empty_peer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing: bool
) -> None:
    db_path = tmp_path / "peer.db"
    conn = get_connection(db_path)
    init_db(conn)
    create_project(conn, "project", "pd")
    local = create_task_with_next_id(conn, "Local work", "project") if existing else None
    clock = datetime.now()
    remote = SimpleNamespace(
        source_id="00000000-0000-4000-8000-000000000001",
        is_deleted=False,
        content=json.dumps(
            {
                "id": "pd-20",
                "title": "Remote work",
                "project": "project",
                "created_at": (clock - timedelta(days=2)).isoformat(),
                "updated_at": (clock - timedelta(days=1)).isoformat(),
            }
        ),
    )

    class Client:
        def __init__(self) -> None:
            self.sync = self

        def __enter__(self) -> "Client":
            return self

        def __exit__(self, *args: object) -> bool:
            return False

        def pull_all(self, **kwargs: object) -> tuple[list[SimpleNamespace], int]:
            # A different process can create work while the pull is in flight.
            other = get_connection(db_path)
            create_task_with_next_id(other, "Concurrent work", "project")
            other.close()
            return [remote], 1

        def pull(self, **kwargs: object) -> SimpleNamespace:
            # Content streams: nothing remote yet.
            return SimpleNamespace(entries=[], next_cursor=0, has_more=False)

    monkeypatch.setattr(cloud, "_get_valt_client", Client)
    monkeypatch.setattr(cloud, "_auto_now", lambda: clock)
    runner = CliRunner(env={"BLOON_DB_PATH": str(db_path), "BLOON_AUTO_SYNC": "0"})
    result = runner.invoke(main, ["cloud", "pull"])
    assert result.exit_code == 0, result.output
    watermark = cloud._get_cloud_state(conn, "push_watermark")
    if existing:
        assert watermark is None
        assert conn.execute("SELECT 1 FROM tasks WHERE uuid = ?", (local["uuid"],)).fetchone()
    else:
        cloud._ensure_remote_applied(conn)
        pending = conn.execute(
            "SELECT title FROM tasks WHERE bloon_at_or_after(updated_at, ?)", (watermark,)
        ).fetchall()
        assert [row["title"] for row in pending] == ["Concurrent work"]
        assert cloud._get_cloud_state(conn, "last_push_at") is None
    conn.close()


def test_dry_run_does_not_baseline_empty_peer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "peer.db"
    conn = get_connection(db_path)
    init_db(conn)

    class Client:
        def __init__(self) -> None:
            self.sync = self

        def __enter__(self) -> "Client":
            return self

        def __exit__(self, *args: object) -> bool:
            return False

        def pull_all(self, **kwargs: object) -> tuple[list[SimpleNamespace], int]:
            return [
                SimpleNamespace(source_id="example", content='{"title":"Remote"}', is_deleted=False)
            ], 1

    monkeypatch.setattr(cloud, "_get_valt_client", Client)
    result = CliRunner(env={"BLOON_DB_PATH": str(db_path), "BLOON_AUTO_SYNC": "0"}).invoke(
        main, ["cloud", "pull", "--dry-run"]
    )
    assert result.exit_code == 0, result.output
    assert cloud._get_cloud_state(conn, "push_watermark") is None
    conn.close()
