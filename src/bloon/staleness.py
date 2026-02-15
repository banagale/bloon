"""Bloon staleness detection module.

Centralized staleness thresholds and logic used by status, skills, and audit.

Priority-aware thresholds:
    P0: 24 hours  - Urgent items should be touched daily
    P1: 48 hours  - High priority allows overnight/meetings
    P2: 7 days    - Standard priority, normal backlog cadence
    P3: 14 days   - Low priority, fine to sit in backlog

Workday-aware: Weekends don't count against you (holidays not modeled yet).
A task worked on Friday afternoon is NOT stale on Monday morning.
"""

from datetime import datetime, timedelta

# Priority -> hours before considered stale
PRIORITY_STALENESS_HOURS = {
    0: 24,   # P0: urgent, should be touched daily
    1: 48,   # P1: high, allow overnight + meetings
    2: 168,  # P2: standard, 7 days
    3: 336,  # P3: low priority, 14 days
}

# Fallback for unknown priorities
DEFAULT_STALENESS_HOURS = 168  # 7 days

# Worktree focus staleness (separate from task priority)
# "Is this worktree actively being used?"
WORKTREE_STALENESS_HOURS = 8  # One workday


def staleness_threshold_hours(priority: int) -> int:
    """Get staleness threshold in hours for a given priority level."""
    return PRIORITY_STALENESS_HOURS.get(priority, DEFAULT_STALENESS_HOURS)


def previous_workday_start() -> datetime:
    """Return the start of the previous business day (9:00 AM).

    On Monday, returns Friday 9:00 AM.
    On Tuesday-Friday, returns yesterday 9:00 AM.
    On Saturday, returns Friday 9:00 AM.
    On Sunday, returns Friday 9:00 AM.
    """
    now = datetime.now()
    weekday = now.weekday()  # 0=Monday, 6=Sunday

    if weekday == 0:  # Monday -> Friday
        prev = now - timedelta(days=3)
    elif weekday == 6:  # Sunday -> Friday
        prev = now - timedelta(days=2)
    elif weekday == 5:  # Saturday -> Friday
        prev = now - timedelta(days=1)
    else:  # Tuesday-Friday -> yesterday
        prev = now - timedelta(days=1)

    return prev.replace(hour=9, minute=0, second=0, microsecond=0)


def is_stale(
    last_activity: str | datetime | None,
    priority: int = 2,
    use_workday_awareness: bool = True,
) -> bool:
    """Check if a task is stale based on priority and last activity.

    Args:
        last_activity: ISO timestamp or datetime of last activity
        priority: Task priority (0-3)
        use_workday_awareness: If True, weekends don't count against P1/P2/P3
    """
    if last_activity is None:
        return True

    if isinstance(last_activity, str):
        try:
            if "+" in last_activity or last_activity.endswith("Z"):
                dt = datetime.fromisoformat(
                    last_activity.replace("Z", "+00:00")
                )
                # Convert to local wall-time for consistent naive comparisons
                if dt.tzinfo is not None:
                    dt = dt.astimezone().replace(tzinfo=None)
                last_activity = dt
            else:
                last_activity = datetime.fromisoformat(last_activity)
        except (ValueError, TypeError):
            return True

    now = datetime.now()
    if last_activity.tzinfo is not None:
        last_activity = last_activity.astimezone().replace(tzinfo=None)

    # For P0, always use strict hours (urgent means urgent)
    if priority == 0:
        threshold = timedelta(hours=PRIORITY_STALENESS_HOURS[0])
        return (now - last_activity) > threshold

    # For other priorities, use workday awareness if enabled
    if use_workday_awareness:
        threshold_hours = staleness_threshold_hours(priority)
        # Short thresholds (P1: 48h) benefit from workday awareness
        # to avoid false positives over weekends
        if threshold_hours <= 72:
            # "Stale if last activity was before previous workday start"
            prev_workday = previous_workday_start()
            return last_activity < prev_workday
        else:
            # Longer thresholds (P2: 7d, P3: 14d) just use raw hours
            threshold = timedelta(hours=threshold_hours)
            return (now - last_activity) > threshold
    else:
        threshold = timedelta(hours=staleness_threshold_hours(priority))
        return (now - last_activity) > threshold


def is_worktree_stale(last_activity: datetime | None) -> bool:
    """Check if a worktree's focus is stale (no recent work)."""
    if last_activity is None:
        return False

    now = datetime.now()
    if last_activity.tzinfo is not None:
        last_activity = last_activity.replace(tzinfo=None)

    delta = now - last_activity
    return delta.total_seconds() / 3600 > WORKTREE_STALENESS_HOURS


def staleness_label(priority: int) -> str:
    """Human-readable staleness threshold for a priority level."""
    hours = staleness_threshold_hours(priority)
    if hours < 48:
        return f"{hours}h"
    days = hours // 24
    return f"{days}d"
