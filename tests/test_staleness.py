"""Tests for bloon staleness detection module."""

from datetime import datetime, timedelta
from unittest.mock import patch

from bloon.staleness import (
    PRIORITY_STALENESS_HOURS,
    WORKTREE_STALENESS_HOURS,
    is_stale,
    is_worktree_stale,
    previous_workday_start,
    staleness_label,
    staleness_threshold_hours,
)


class TestStalenessThresholds:
    def test_p0_threshold(self):
        assert staleness_threshold_hours(0) == 24

    def test_p1_threshold(self):
        assert staleness_threshold_hours(1) == 48

    def test_p2_threshold(self):
        assert staleness_threshold_hours(2) == 168  # 7 days

    def test_p3_threshold(self):
        assert staleness_threshold_hours(3) == 336  # 14 days

    def test_unknown_priority_uses_default(self):
        assert staleness_threshold_hours(99) == 168  # 7 days default


class TestStalenessLabel:
    def test_p0_label(self):
        assert staleness_label(0) == "24h"

    def test_p1_label(self):
        assert staleness_label(1) == "2d"

    def test_p2_label(self):
        assert staleness_label(2) == "7d"

    def test_p3_label(self):
        assert staleness_label(3) == "14d"


class TestPreviousWorkdayStart:
    def test_tuesday_returns_monday(self):
        # Tuesday -> previous workday is Monday
        with patch("bloon.staleness.datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 2, 17, 10, 0)  # Tuesday
            mock_dt.side_effect = lambda *args, **kw: datetime(*args, **kw)
            result = previous_workday_start()
            assert result.weekday() == 0  # Monday
            assert result.hour == 9

    def test_monday_returns_friday(self):
        with patch("bloon.staleness.datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 2, 16, 10, 0)  # Monday
            mock_dt.side_effect = lambda *args, **kw: datetime(*args, **kw)
            result = previous_workday_start()
            assert result.weekday() == 4  # Friday
            assert result.day == 13

    def test_saturday_returns_friday(self):
        with patch("bloon.staleness.datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 2, 21, 10, 0)  # Saturday
            mock_dt.side_effect = lambda *args, **kw: datetime(*args, **kw)
            result = previous_workday_start()
            assert result.weekday() == 4  # Friday

    def test_sunday_returns_friday(self):
        with patch("bloon.staleness.datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 2, 22, 10, 0)  # Sunday
            mock_dt.side_effect = lambda *args, **kw: datetime(*args, **kw)
            result = previous_workday_start()
            assert result.weekday() == 4  # Friday


class TestIsStale:
    def test_none_activity_is_stale(self):
        assert is_stale(None, priority=2) is True

    def test_recent_activity_not_stale(self):
        recent = (datetime.now() - timedelta(hours=1)).isoformat()
        assert is_stale(recent, priority=0) is False

    def test_p0_stale_after_24h(self):
        old = (datetime.now() - timedelta(hours=25)).isoformat()
        assert is_stale(old, priority=0) is True

    def test_p0_not_stale_within_24h(self):
        recent = (datetime.now() - timedelta(hours=23)).isoformat()
        assert is_stale(recent, priority=0) is False

    def test_p2_not_stale_within_7_days(self):
        recent = (datetime.now() - timedelta(days=5)).isoformat()
        assert is_stale(recent, priority=2) is False

    def test_p2_stale_after_7_days(self):
        old = (datetime.now() - timedelta(days=8)).isoformat()
        assert is_stale(old, priority=2) is True

    def test_p3_not_stale_within_14_days(self):
        recent = (datetime.now() - timedelta(days=12)).isoformat()
        assert is_stale(recent, priority=3) is False

    def test_p3_stale_after_14_days(self):
        old = (datetime.now() - timedelta(days=15)).isoformat()
        assert is_stale(old, priority=3) is True

    def test_handles_iso_string(self):
        recent = (datetime.now() - timedelta(hours=1)).isoformat()
        assert is_stale(recent, priority=0) is False

    def test_handles_datetime_object(self):
        recent = datetime.now() - timedelta(hours=1)
        assert is_stale(recent, priority=0) is False

    def test_invalid_string_is_stale(self):
        assert is_stale("not-a-date", priority=2) is True

    def test_workday_awareness_skips_weekends_for_p1(self):
        """P1 task worked on Friday should not be stale on Monday morning."""
        # Simulate Monday 9am, task last touched Friday 5pm
        monday_9am = datetime(2026, 2, 16, 9, 0)  # Monday
        friday_5pm = datetime(2026, 2, 13, 17, 0)  # Friday

        with patch("bloon.staleness.datetime") as mock_dt:
            mock_dt.now.return_value = monday_9am
            mock_dt.side_effect = lambda *args, **kw: datetime(*args, **kw)
            mock_dt.fromisoformat = datetime.fromisoformat
            # Friday 5pm is AFTER previous_workday_start (Friday 9am)
            # so it should NOT be stale
            assert is_stale(friday_5pm.isoformat(), priority=1) is False

    def test_no_workday_awareness_flag(self):
        """Without workday awareness, use raw hours."""
        old = (datetime.now() - timedelta(hours=49)).isoformat()
        assert is_stale(old, priority=1, use_workday_awareness=False) is True


class TestIsWorktreeStale:
    def test_none_not_stale(self):
        assert is_worktree_stale(None) is False

    def test_recent_not_stale(self):
        recent = datetime.now() - timedelta(hours=2)
        assert is_worktree_stale(recent) is False

    def test_old_is_stale(self):
        old = datetime.now() - timedelta(hours=9)
        assert is_worktree_stale(old) is True

    def test_threshold_boundary(self):
        # Just under the threshold should not be stale
        just_under = datetime.now() - timedelta(hours=WORKTREE_STALENESS_HOURS - 0.1)
        assert is_worktree_stale(just_under) is False
