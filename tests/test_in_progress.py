"""Tests for in_progress status tracking: started_at and status_changed activity."""

import json
import tempfile
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.db import (
    create_project,
    create_task,
    get_activity,
    get_connection,
    get_task,
    init_db,
    queue_add,
    update_task,
)


def _make_db(tmpdir: str):
    db_path = Path(tmpdir) / "test.db"
    conn = get_connection(str(db_path))
    init_db(conn)
    create_project(conn, "test", "te")
    return conn, str(db_path)


class TestStartedAt:
    def test_started_at_none_on_create(self, tmp_path):
        conn, _ = _make_db(str(tmp_path))
        create_task(conn, "te-1", "Task", "test")
        task = get_task(conn, "te-1")
        assert task["started_at"] is None

    def test_started_at_set_on_in_progress(self, tmp_path):
        conn, _ = _make_db(str(tmp_path))
        create_task(conn, "te-1", "Task", "test")
        update_task(conn, "te-1", status="in_progress")
        task = get_task(conn, "te-1")
        assert task["started_at"] is not None

    def test_started_at_preserved_on_reopen(self, tmp_path):
        conn, _ = _make_db(str(tmp_path))
        create_task(conn, "te-1", "Task", "test")
        update_task(conn, "te-1", status="in_progress")
        original = get_task(conn, "te-1")["started_at"]
        assert original is not None

        update_task(conn, "te-1", status="open")
        update_task(conn, "te-1", status="in_progress")
        task = get_task(conn, "te-1")
        assert task["started_at"] == original, "started_at should not change on re-enter"

    def test_started_at_not_set_for_done(self, tmp_path):
        conn, _ = _make_db(str(tmp_path))
        create_task(conn, "te-1", "Task", "test")
        update_task(conn, "te-1", status="done")
        task = get_task(conn, "te-1")
        assert task["started_at"] is None

    def test_started_at_set_when_created_in_progress(self, tmp_path):
        conn, _ = _make_db(str(tmp_path))
        create_task(conn, "te-1", "Task", "test", status="in_progress")
        task = get_task(conn, "te-1")
        assert task["started_at"] is not None

    def test_started_at_not_set_on_open_create(self, tmp_path):
        conn, _ = _make_db(str(tmp_path))
        create_task(conn, "te-1", "Task", "test", status="open")
        task = get_task(conn, "te-1")
        assert task["started_at"] is None


class TestStatusChangedActivity:
    def test_status_changed_logged_on_transition(self, tmp_path):
        conn, _ = _make_db(str(tmp_path))
        create_task(conn, "te-1", "Task", "test")
        update_task(conn, "te-1", status="in_progress")
        activity = get_activity(conn, "te-1", event_types=["status_changed"])
        assert len(activity) == 1
        meta = activity[0]["metadata"]  # already deserialized by get_activity
        assert meta["from"] == "open"
        assert meta["to"] == "in_progress"

    def test_status_changed_not_logged_on_same_status(self, tmp_path):
        conn, _ = _make_db(str(tmp_path))
        create_task(conn, "te-1", "Task", "test")
        update_task(conn, "te-1", status="open")  # open -> open: no change
        activity = get_activity(conn, "te-1", event_types=["status_changed"])
        assert len(activity) == 0

    def test_full_lifecycle_logged(self, tmp_path):
        conn, _ = _make_db(str(tmp_path))
        create_task(conn, "te-1", "Task", "test")
        update_task(conn, "te-1", status="in_progress")
        update_task(conn, "te-1", status="open")
        update_task(conn, "te-1", status="in_progress")
        update_task(conn, "te-1", status="done")

        activity = get_activity(conn, "te-1", event_types=["status_changed"])
        assert len(activity) == 4
        transitions = [(a["metadata"]["from"], a["metadata"]["to"])
                       for a in reversed(activity)]
        assert transitions == [
            ("open", "in_progress"),
            ("in_progress", "open"),
            ("open", "in_progress"),
            ("in_progress", "done"),
        ]

    def test_no_duplicate_log_on_title_update(self, tmp_path):
        conn, _ = _make_db(str(tmp_path))
        create_task(conn, "te-1", "Task", "test")
        update_task(conn, "te-1", title="New Title")  # no status change
        activity = get_activity(conn, "te-1", event_types=["status_changed"])
        assert len(activity) == 0


class TestQueueNextHint:
    def test_queue_next_text_has_hint(self, tmp_path):
        conn, db_path = _make_db(str(tmp_path))
        create_task(conn, "te-1", "My task", "test")
        queue_add(conn, "te-1")

        runner = CliRunner()
        runner.env = {"BLOON_DB_PATH": db_path}
        result = runner.invoke(main, ["queue", "next", "-p", "test"])

        assert result.exit_code == 0
        assert "in_progress" in result.output
        assert "bloon edit" in result.output

    def test_queue_next_json_has_hint(self, tmp_path):
        conn, db_path = _make_db(str(tmp_path))
        create_task(conn, "te-1", "My task", "test")
        queue_add(conn, "te-1")

        runner = CliRunner()
        runner.env = {"BLOON_DB_PATH": db_path}
        result = runner.invoke(main, ["queue", "next", "-p", "test", "--json"])

        assert result.exit_code == 0
        data = json.loads(result.output)
        assert "_hint" in data
        assert "in_progress" in data["_hint"]
