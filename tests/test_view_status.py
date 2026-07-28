"""Tests for :mod:`bloon.view.status`.

The status column is not an enum. These tests pin the full 16-value domain
measured against the production database, the mandatory unknown fallback, and
the rule that the raw string always survives normalization.
"""

import sqlite3
import tempfile
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.view.status import (
    ACTIVE_BUCKETS,
    BUCKET_GLYPHS,
    BUCKET_LABELS,
    STATUS_BUCKETS,
    TERMINAL_BUCKETS,
    UNKNOWN_PRIORITY_LABEL,
    PriorityDisplay,
    StatusBucket,
    bucket_for_status,
    normalize_priority,
    normalize_status,
)

# Every distinct value in the live tasks.status column, with the bucket the
# design assigns it. Sixteen values, measured, not guessed.
MEASURED_STATUS_DOMAIN = [
    ("done", StatusBucket.DONE),
    ("open", StatusBucket.OPEN),
    ("in_progress", StatusBucket.IN_PROGRESS),
    ("deleted", StatusBucket.DROPPED),
    ("archived", StatusBucket.DROPPED),
    ("closed", StatusBucket.DONE),
    ("wontfix", StatusBucket.DROPPED),
    ("active", StatusBucket.OPEN),
    ("blocked", StatusBucket.BLOCKED),
    ("cancelled", StatusBucket.DROPPED),
    ("canceled", StatusBucket.DROPPED),
    ("deferred", StatusBucket.BLOCKED),
    ("paused", StatusBucket.IN_PROGRESS),
    ("todo", StatusBucket.OPEN),
    ("in-progress", StatusBucket.IN_PROGRESS),
    ("wont_fix", StatusBucket.DROPPED),
]

# A value no bucket table has seen. The point of the unknown bucket is that
# adding a status elsewhere in bloon never requires a change in view/status.py.
INVENTED_STATUS = "escalated_to_orbit"


@pytest.fixture(autouse=True)
def _never_touch_the_real_database(tmp_path, monkeypatch):
    """Belt and braces: nothing in this module can reach the user's DB."""
    monkeypatch.setenv("BLOON_DB_PATH", str(tmp_path / "guard.db"))


def _extract_task_id(output: str) -> str:
    """Extract a task ID from ``bloon add`` output."""
    for line in output.splitlines():
        if "Created" in line:
            return line.split()[1].rstrip(":")
    return output.split()[1].rstrip(":")


# ---------------------------------------------------------------------------
# Status bucketing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("raw", "expected"), MEASURED_STATUS_DOMAIN)
def test_every_measured_status_value_buckets(raw, expected):
    assert bucket_for_status(raw) is expected
    assert normalize_status(raw).bucket is expected


def test_measured_domain_covers_sixteen_values():
    assert len({raw for raw, _ in MEASURED_STATUS_DOMAIN}) == 16


def test_unknown_status_falls_back_to_the_unknown_bucket():
    display = normalize_status(INVENTED_STATUS)
    assert display.bucket is StatusBucket.UNKNOWN
    assert display.is_known is False
    assert display.glyph == BUCKET_GLYPHS[StatusBucket.UNKNOWN]
    assert display.label == BUCKET_LABELS[StatusBucket.UNKNOWN]


def test_unknown_status_still_shows_the_raw_text():
    """A legible state indicator plus the raw status text, never a blank."""
    display = normalize_status(INVENTED_STATUS)
    assert display.raw == INVENTED_STATUS
    assert display.text == INVENTED_STATUS
    assert display.glyph


@pytest.mark.parametrize("raw", [raw for raw, _ in MEASURED_STATUS_DOMAIN] + [INVENTED_STATUS])
def test_raw_status_string_is_always_preserved(raw):
    assert normalize_status(raw).raw == raw


@pytest.mark.parametrize(
    "variants",
    [
        ("in_progress", "in-progress"),
        ("wontfix", "wont_fix"),
        ("cancelled", "canceled"),
        ("open", "todo", "active"),
        ("done", "closed"),
        ("blocked", "deferred"),
    ],
)
def test_variants_of_one_state_share_a_bucket(variants):
    buckets = {bucket_for_status(v) for v in variants}
    assert len(buckets) == 1
    assert StatusBucket.UNKNOWN not in buckets


@pytest.mark.parametrize(
    "raw", ["In Progress", "IN_PROGRESS", " in-progress ", "In-Progress", "in progress"]
)
def test_case_and_separator_folding(raw):
    assert bucket_for_status(raw) is StatusBucket.IN_PROGRESS
    assert normalize_status(raw).raw == raw


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_missing_status_is_unknown_without_raising(raw):
    display = normalize_status(raw)
    assert display.bucket is StatusBucket.UNKNOWN
    assert display.text == "unknown"


def test_every_bucket_has_a_distinct_glyph_and_label():
    assert set(BUCKET_GLYPHS) == set(StatusBucket)
    assert set(BUCKET_LABELS) == set(StatusBucket)
    assert len(set(BUCKET_GLYPHS.values())) == len(StatusBucket)


def test_terminal_and_active_buckets_partition_the_work_states():
    assert normalize_status("done").is_terminal
    assert normalize_status("wontfix").is_terminal
    assert not normalize_status("open").is_terminal
    assert normalize_status("blocked").is_active
    assert not normalize_status("archived").is_active
    assert TERMINAL_BUCKETS.isdisjoint(ACTIVE_BUCKETS)


def test_css_class_is_stable_per_bucket():
    assert normalize_status("in-progress").css_class == "status-in-progress"
    assert normalize_status(INVENTED_STATUS).css_class == "status-unknown"


def test_bucket_table_only_contains_known_buckets():
    assert set(STATUS_BUCKETS.values()) <= set(StatusBucket)
    assert StatusBucket.UNKNOWN not in STATUS_BUCKETS.values()


# ---------------------------------------------------------------------------
# Priority
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("raw", "label"), [(0, "P0"), (1, "P1"), (2, "P2"), (3, "P3")])
def test_priority_maps_to_p0_through_p3(raw, label):
    display = normalize_priority(raw)
    assert display.label == label
    assert display.value == raw
    assert display.is_known


@pytest.mark.parametrize("raw", [None, -1, 4, 99, "high", ""])
def test_priority_outside_the_measured_domain_is_unknown(raw):
    display = normalize_priority(raw)
    assert display.is_known is False
    assert display.label == UNKNOWN_PRIORITY_LABEL


def test_priority_accepts_digit_strings_from_sqlite_affinity():
    assert normalize_priority("1") == PriorityDisplay(raw="1", value=1, label="P1", is_known=True)


def test_priority_css_class():
    assert normalize_priority(1).css_class == "priority-p1"
    assert normalize_priority("nonsense").css_class == "priority-unknown"


# ---------------------------------------------------------------------------
# Against statuses actually stored in a database
# ---------------------------------------------------------------------------


def test_statuses_round_tripped_through_a_database_bucket_correctly():
    """Values written to the status column normalize the same as literals."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        created: dict[str, str] = {}
        for index, (raw, _) in enumerate(MEASURED_STATUS_DOMAIN):
            result = runner.invoke(
                main, ["add", f"Status probe {index}", "-p", "viewstat", "--prefix", "vs"]
            )
            assert result.exit_code == 0, result.output
            created[raw] = _extract_task_id(result.output)

        # The CLI validates status on the way in, so the exotic values are
        # written directly. This is what the live database actually holds.
        conn = sqlite3.connect(db_path)
        for raw, task_id in created.items():
            conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (raw, task_id))
        conn.commit()

        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, status FROM tasks WHERE project = 'viewstat'"
        ).fetchall()
        conn.close()

        by_id = {row["id"]: row["status"] for row in rows}
        for raw, expected in MEASURED_STATUS_DOMAIN:
            stored = by_id[created[raw]]
            assert stored == raw
            assert normalize_status(stored).bucket is expected
