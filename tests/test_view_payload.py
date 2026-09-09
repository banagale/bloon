"""Tests for :mod:`bloon.view.payload`.

Covers the four things payload assembly adds over ``bloon show --json``
(ancestors, inbound links, subtask rollups, latest substantive comment) and
the two invariants that are enforced rather than promised: read-only
connections and single-snapshot assembly.
"""

import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.view.model import CHECKPOINT_PREFIX, is_checkpoint_body
from bloon.view.payload import (
    ViewDatabaseError,
    build_task_view,
    load_task_view,
    open_readonly,
    read_snapshot,
    readonly_snapshot,
    select_latest_update,
)
from bloon.view.status import StatusBucket

PROJECT = "viewpay"
PREFIX = "vp"


@pytest.fixture(autouse=True)
def _never_touch_the_real_database(tmp_path, monkeypatch):
    """Belt and braces: nothing in this module can reach the user's DB."""
    monkeypatch.setenv("BLOON_DB_PATH", str(tmp_path / "guard.db"))


@contextmanager
def workspace():
    """The mandated isolation pattern: a temp dir plus BLOON_DB_PATH."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}
        yield runner, db_path


def _extract_task_id(output: str) -> str:
    for line in output.splitlines():
        if "Created" in line:
            return line.split()[1].rstrip(":")
    return output.split()[1].rstrip(":")


def _add(runner: CliRunner, title: str, *args: str) -> str:
    result = runner.invoke(main, ["add", title, "-p", PROJECT, "--prefix", PREFIX, *args])
    assert result.exit_code == 0, result.output
    return _extract_task_id(result.output)


def _run(runner: CliRunner, *args: str) -> None:
    result = runner.invoke(main, list(args))
    assert result.exit_code == 0, result.output


def _set_status(db_path: Path, task_id: str, status: str) -> None:
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, task_id))
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------


def test_view_carries_identity_status_priority_and_dates():
    with workspace() as (runner, db_path):
        task_id = _add(
            runner,
            "Async DB read cancellation",
            "--priority",
            "1",
            "--tags",
            "behavioral,wb3",
            "--description",
            "The async read path hangs.",
            "--done-when",
            "- FTS5 cancellation throws without hang",
        )
        view = load_task_view(task_id, db_path)

        assert view is not None
        assert view.id == task_id
        assert view.title == "Async DB read cancellation"
        assert view.project == PROJECT
        assert view.status.bucket is StatusBucket.OPEN
        assert view.priority.label == "P1"
        assert view.tags == ("behavioral", "wb3")
        assert view.description == "The async read path hangs."
        assert "FTS5" in view.done_when
        assert view.phase == "defined"
        assert view.created_at is not None
        assert view.updated_at is not None
        assert view.snapshot_at is not None


def test_displayed_dates_carry_the_year():
    with workspace() as (runner, db_path):
        task_id = _add(runner, "Dated task")
        view = load_task_view(task_id, db_path)
        assert str(view.created_at.year) in view.created_display
        assert str(view.updated_at.year) in view.updated_display
        assert str(view.snapshot_at.year) in view.snapshot_display


def test_missing_task_returns_none_rather_than_raising():
    with workspace() as (runner, db_path):
        _add(runner, "Exists")
        assert load_task_view("vp-9999", db_path) is None


def test_alias_redirect_is_reported_not_hidden():
    with workspace() as (runner, db_path):
        task_id = _add(runner, "Task that moves")
        _run(runner, "project", "add", "elsewhere", "--prefix", "el")
        _run(runner, "move", task_id, "elsewhere", "--yes")

        view = load_task_view(task_id, db_path)
        assert view is not None
        assert view.id != task_id
        assert view.redirected_from == task_id


# ---------------------------------------------------------------------------
# Ancestors
# ---------------------------------------------------------------------------


def test_ancestor_chain_is_root_first():
    with workspace() as (runner, db_path):
        root = _add(runner, "Root")
        mid = _add(runner, "Middle", "--parent", root)
        leaf = _add(runner, "Leaf", "--parent", mid)

        view = load_task_view(leaf, db_path)
        assert [a.id for a in view.ancestors] == [root, mid]
        assert view.parent.id == mid
        assert view.root.id == root
        assert view.depth == 2


def test_top_level_task_has_no_ancestors():
    with workspace() as (runner, db_path):
        task_id = _add(runner, "Top level")
        view = load_task_view(task_id, db_path)
        assert view.ancestors == ()
        assert view.parent is None
        assert view.root is None


def test_parent_cycle_does_not_hang_assembly():
    """Depth maxes out at 4 in the corpus, but a bad write must not hang."""
    with workspace() as (runner, db_path):
        first = _add(runner, "Cycle A")
        second = _add(runner, "Cycle B", "--parent", first)

        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE tasks SET parent_id = ? WHERE id = ?", (second, first))
        conn.commit()
        conn.close()

        view = load_task_view(second, db_path)
        assert view is not None
        assert len(view.ancestors) <= 2


# ---------------------------------------------------------------------------
# Links
# ---------------------------------------------------------------------------


def test_inbound_links_are_separated_from_outbound():
    with workspace() as (runner, db_path):
        blocker = _add(runner, "The blocker")
        blocked = _add(runner, "The blocked task")
        other = _add(runner, "Something else")
        _run(runner, "link", blocker, "blocks", blocked)
        _run(runner, "link", blocked, "relates-to", other)

        blocked_view = load_task_view(blocked, db_path)
        inbound = {(link.link_type, link.other_id) for link in blocked_view.inbound_links}
        outbound = {(link.link_type, link.other_id) for link in blocked_view.outbound_links}

        assert ("blocks", blocker) in inbound
        assert ("blocks", blocker) not in outbound
        assert len(blocked_view.outbound_links) + len(blocked_view.inbound_links) == 2

        blocker_view = load_task_view(blocker, db_path)
        assert ("blocks", blocked) in {
            (link.link_type, link.other_id) for link in blocker_view.outbound_links
        }
        assert blocker_view.inbound_links == ()


def test_inbound_blockers_are_promoted_and_labelled():
    with workspace() as (runner, db_path):
        blocker = _add(runner, "Upstream fix")
        blocked = _add(runner, "Downstream work")
        _run(runner, "link", blocker, "blocks", blocked)

        view = load_task_view(blocked, db_path)
        assert [link.other_id for link in view.blockers] == [blocker]
        assert view.blockers[0].label == "blocked by"
        assert view.blockers[0].other_title == "Upstream fix"
        assert view.blockers[0].other_status.bucket is StatusBucket.OPEN

        assert load_task_view(blocker, db_path).blockers == ()


# ---------------------------------------------------------------------------
# Subtasks and rollups
# ---------------------------------------------------------------------------


def test_rollup_counts_direct_children_by_bucket():
    with workspace() as (runner, db_path):
        parent = _add(runner, "Umbrella")
        children = {
            "open": _add(runner, "Still open", "--parent", parent),
            "in-progress": _add(runner, "Underway", "--parent", parent),
            "blocked": _add(runner, "Stuck", "--parent", parent),
            "done": _add(runner, "Finished", "--parent", parent),
            "wontfix": _add(runner, "Abandoned", "--parent", parent),
            "escalated_to_orbit": _add(runner, "Mystery state", "--parent", parent),
        }
        for status, task_id in children.items():
            _set_status(db_path, task_id, status)

        view = load_task_view(parent, db_path)
        assert view.rollup.total == 6
        assert view.rollup.open == 1
        assert view.rollup.in_progress == 1
        assert view.rollup.blocked == 1
        assert view.rollup.done == 1
        assert view.rollup.dropped == 1
        assert view.rollup.unknown == 1
        assert view.rollup.remaining == 4
        assert view.rollup.percent_done == 16
        assert len(view.subtasks) == 6
        assert view.phase == "decomposed"


def test_subtasks_flag_their_own_children():
    with workspace() as (runner, db_path):
        parent = _add(runner, "Umbrella")
        child = _add(runner, "Child with children", "--parent", parent)
        leaf = _add(runner, "Childless", "--parent", parent)
        _add(runner, "Grandchild", "--parent", child)

        view = load_task_view(parent, db_path)
        flags = {s.id: s.has_children for s in view.subtasks}
        assert flags[child] is True
        assert flags[leaf] is False


def test_progress_counts_nested_subtasks():
    with workspace() as (runner, db_path):
        parent = _add(runner, "Umbrella")
        child = _add(runner, "Child", "--parent", parent)
        grandchild = _add(runner, "Grandchild", "--parent", child)
        _set_status(db_path, grandchild, "done")

        view = load_task_view(parent, db_path)
        assert view.progress_total == 2
        assert view.progress_done == 1
        assert view.progress_percent == 50


# ---------------------------------------------------------------------------
# Comments, checkpoints, and the latest update
# ---------------------------------------------------------------------------


def test_comments_are_ascending_and_never_truncated():
    with workspace() as (runner, db_path):
        task_id = _add(runner, "Chatty task")
        long_body = "x" * 5000
        _run(runner, "comment", task_id, "first")
        _run(runner, "comment", task_id, long_body)
        _run(runner, "comment", task_id, "third")

        view = load_task_view(task_id, db_path)
        assert [c.body for c in view.comments] == ["first", long_body, "third"]
        assert view.comment_count == 3
        assert view.comments[0].anchor == f"c{view.comments[0].id}"


@pytest.mark.parametrize(
    "body",
    [
        "[Checkpoint] Completed task: vp-1",
        "[Checkpoint] Git commit: abc123",
        "[Checkpoint] Git commit: $(cat /tmp/msg)",
        "[Checkpoint] Task state changed to in_progress",
        "  [Checkpoint] leading whitespace tolerated",
        "[checkpoint] lowercase writer",
    ],
)
def test_measured_checkpoint_prefixes_classify_as_machine_generated(body):
    assert is_checkpoint_body(body) is True


@pytest.mark.parametrize(
    "body",
    [
        "Confirmed the hang reproduces on the non-FTS5 path.",
        "See [Checkpoint] mentioned mid-sentence",
        "",
        None,
    ],
)
def test_authored_comments_are_not_classified_as_checkpoints(body):
    assert is_checkpoint_body(body) is False


def test_latest_update_skips_checkpoint_comments():
    """The failure this exists to prevent: showing 'Git commit' as the state."""
    with workspace() as (runner, db_path):
        task_id = _add(runner, "Task under work")
        _run(runner, "comment", task_id, "Older authored note")
        _run(runner, "comment", task_id, "Confirmed the hang reproduces.")
        _run(runner, "comment", task_id, f"{CHECKPOINT_PREFIX} Git commit: abc123")
        _run(runner, "comment", task_id, f"{CHECKPOINT_PREFIX} Completed task: {task_id}")

        view = load_task_view(task_id, db_path)
        assert view.comments[-1].is_checkpoint is True
        assert view.latest_update is not None
        assert view.latest_update.body == "Confirmed the hang reproduces."
        assert view.latest_update.is_checkpoint is False
        assert view.checkpoint_count == 2
        assert len(view.authored_comments) == 2


def test_task_whose_comments_are_all_checkpoints_has_no_latest_update():
    with workspace() as (runner, db_path):
        task_id = _add(runner, "Only bookkeeping")
        _run(runner, "comment", task_id, f"{CHECKPOINT_PREFIX} Git commit: aaa")
        _run(runner, "comment", task_id, f"{CHECKPOINT_PREFIX} Completed task: x")

        view = load_task_view(task_id, db_path)
        assert view.comment_count == 2
        assert view.checkpoint_count == 2
        assert view.latest_update is None


def test_task_with_no_comments_has_no_latest_update():
    with workspace() as (runner, db_path):
        task_id = _add(runner, "Silent task")
        view = load_task_view(task_id, db_path)
        assert view.comments == ()
        assert view.latest_update is None


def test_select_latest_update_is_pure_and_order_aware():
    with workspace() as (runner, db_path):
        task_id = _add(runner, "Ordering probe")
        _run(runner, "comment", task_id, "authored one")
        _run(runner, "comment", task_id, "authored two")
        view = load_task_view(task_id, db_path)
        assert select_latest_update(list(view.comments)).body == "authored two"
        assert select_latest_update([]) is None


# ---------------------------------------------------------------------------
# Attachments and refs
# ---------------------------------------------------------------------------


def test_primary_attachment_is_identified_and_sized():
    with workspace() as (runner, db_path):
        task_id = _add(runner, "Task with a brief")
        brief = db_path.parent / "brief.md"
        brief.write_text("# Technical Briefing\n\nBody.\n")
        other = db_path.parent / "notes.md"
        other.write_text("notes\n")
        _run(runner, "attach", task_id, str(brief), "--primary")
        _run(runner, "attach", task_id, str(other))

        view = load_task_view(task_id, db_path)
        assert len(view.attachments) == 2
        assert view.primary_attachment is not None
        assert view.primary_attachment.filename == "brief.md"
        assert view.primary_attachment.is_primary is True
        assert view.primary_attachment.size > 0
        assert view.primary_attachment.size_display
        assert sum(1 for a in view.attachments if a.is_primary) == 1


def test_task_without_a_primary_attachment_reports_none():
    with workspace() as (runner, db_path):
        task_id = _add(runner, "No attachments")
        view = load_task_view(task_id, db_path)
        assert view.attachments == ()
        assert view.primary_attachment is None


def test_refs_are_carried_through():
    with workspace() as (runner, db_path):
        task_id = _add(runner, "Task with a ref", "--ref", "pr:https://example.com/pr/1")
        view = load_task_view(task_id, db_path)
        assert [r.ref_type for r in view.refs] == ["pr"]
        assert view.refs[0].display


# ---------------------------------------------------------------------------
# Read-only enforcement
# ---------------------------------------------------------------------------


def test_readonly_connection_rejects_writes():
    with workspace() as (runner, db_path):
        task_id = _add(runner, "Protected task")
        conn = open_readonly(db_path)
        try:
            with pytest.raises(sqlite3.OperationalError) as excinfo:
                conn.execute("UPDATE tasks SET title = 'hijacked' WHERE id = ?", (task_id,))
            assert "readonly database" in str(excinfo.value)
            with pytest.raises(sqlite3.OperationalError):
                conn.execute(
                    "INSERT INTO task_comments (task_id, body) VALUES (?, ?)",
                    (task_id, "nope"),
                )
            with pytest.raises(sqlite3.OperationalError):
                conn.execute("CREATE TABLE intruder (id INTEGER)")
            with pytest.raises(sqlite3.OperationalError):
                conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        finally:
            conn.close()

        # The task survived every attempt.
        assert load_task_view(task_id, db_path).title == "Protected task"


def test_readonly_connection_sets_query_only():
    with workspace() as (runner, db_path):
        _add(runner, "Any task")
        conn = open_readonly(db_path)
        try:
            assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
        finally:
            conn.close()


def test_readonly_connection_is_not_immutable():
    """A live viewer must observe writes committed after it opened.

    ``immutable=1`` would be the alternative way to get a read-only handle,
    and it is prohibited precisely because the database keeps changing.
    """
    with workspace() as (runner, db_path):
        task_id = _add(runner, "Evolving task")
        conn = open_readonly(db_path)
        try:
            with read_snapshot(conn):
                before = build_task_view(conn, task_id, db_path)
            assert before.comment_count == 0

            _run(runner, "comment", task_id, "committed after the reader opened")

            with read_snapshot(conn):
                after = build_task_view(conn, task_id, db_path)
            assert after.comment_count == 1
            assert after.latest_update.body == "committed after the reader opened"
        finally:
            conn.close()


def test_missing_database_raises_a_readable_error():
    with tempfile.TemporaryDirectory() as tmpdir:
        with pytest.raises(ViewDatabaseError) as excinfo:
            open_readonly(Path(tmpdir) / "absent.db")
        assert "not found" in str(excinfo.value).lower()


def test_journal_mode_is_untouched_by_reading():
    with workspace() as (runner, db_path):
        _add(runner, "Any task")
        probe = sqlite3.connect(db_path)
        before = probe.execute("PRAGMA journal_mode").fetchone()[0]
        probe.close()

        with readonly_snapshot(db_path) as conn:
            conn.execute("SELECT 1").fetchone()

        probe = sqlite3.connect(db_path)
        after = probe.execute("PRAGMA journal_mode").fetchone()[0]
        probe.close()
        assert after == before


# ---------------------------------------------------------------------------
# Single-snapshot assembly
# ---------------------------------------------------------------------------


def test_payload_is_assembled_from_one_consistent_snapshot():
    """A concurrent write cannot land in the middle of one page assembly."""
    with workspace() as (runner, db_path):
        task_id = _add(runner, "Snapshot subject")
        _run(runner, "comment", task_id, "the only comment at snapshot time")

        writer = sqlite3.connect(db_path, isolation_level=None)
        writer.execute("PRAGMA busy_timeout = 200")
        try:
            with readonly_snapshot(db_path) as conn:
                before = build_task_view(conn, task_id, db_path)
                assert before.comment_count == 1

                with pytest.raises(sqlite3.OperationalError) as excinfo:
                    writer.execute("BEGIN IMMEDIATE")
                    writer.execute(
                        "INSERT INTO task_comments (task_id, body) VALUES (?, ?)",
                        (task_id, "written mid-snapshot"),
                    )
                    writer.execute("COMMIT")
                assert "locked" in str(excinfo.value)

                after = build_task_view(conn, task_id, db_path)
                assert after.comment_count == before.comment_count
        finally:
            try:
                writer.execute("ROLLBACK")
            except sqlite3.OperationalError:
                pass
            writer.close()


def test_read_snapshot_leaves_no_transaction_open():
    with workspace() as (runner, db_path):
        task_id = _add(runner, "Transaction hygiene")
        conn = open_readonly(db_path)
        try:
            with read_snapshot(conn):
                build_task_view(conn, task_id, db_path)
            assert conn.in_transaction is False
        finally:
            conn.close()
