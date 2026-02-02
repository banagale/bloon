"""Bloon drift detection module.

Implements RFC Principle 3: Drift is signal, not failure.

V1 Heuristics:
- No checkpoint on focused task for >30 min
- Activity on different task while focused elsewhere
- Git commits not referencing focused task

Nudge delivery:
- Updates session-state.json alignment field
- Statusline reads alignment for visual feedback
"""

import logging
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# Import session state utilities from common to avoid duplication
from bloon.cli.common import (
    get_session_state,
    update_session_state,
)


def check_drift(
    focus_task_id: Optional[str],
    db_conn=None,
    max_idle_minutes: int = 30,
) -> dict:
    """Check for drift signals relative to the focused task.

    Args:
        focus_task_id: Currently focused task ID (or None if no focus)
        db_conn: Optional database connection for activity queries
        max_idle_minutes: Minutes of inactivity before considering "idle drift"

    Returns:
        dict with:
            - drifting: bool
            - reason: str or None
            - alignment: "on_track" | "drifting" | "idle" | "unknown"
            - signals: list of signal dicts
    """
    result = {
        "drifting": False,
        "reason": None,
        "alignment": "unknown",
        "signals": [],
    }

    if not focus_task_id:
        result["alignment"] = "unknown"
        result["reason"] = "No task focused"
        return result

    # Read session state
    state = get_session_state() or {}
    focus_info = state.get("focus", {})

    # Use per-task checkpoint if available, fall back to global
    checkpoints_by_task = state.get("last_checkpoint_by_task", {})
    last_checkpoint = checkpoints_by_task.get(focus_task_id) or state.get("last_checkpoint")

    signals = []

    # Signal 1: Time since focus started without checkpoint
    if focus_info.get("started_at"):
        try:
            started = datetime.fromisoformat(focus_info["started_at"])
            elapsed = datetime.now() - started
            minutes_elapsed = elapsed.total_seconds() / 60

            if last_checkpoint:
                # Time since last checkpoint for THIS task
                last_cp = datetime.fromisoformat(last_checkpoint)
                since_checkpoint = datetime.now() - last_cp
                minutes_since_cp = since_checkpoint.total_seconds() / 60

                if minutes_since_cp > max_idle_minutes:
                    signals.append({
                        "type": "idle",
                        "message": f"No checkpoint for {int(minutes_since_cp)} min",
                        "severity": "warning" if minutes_since_cp > 60 else "info",
                    })
            elif minutes_elapsed > max_idle_minutes:
                signals.append({
                    "type": "idle",
                    "message": f"Focused for {int(minutes_elapsed)} min, no checkpoints",
                    "severity": "warning" if minutes_elapsed > 60 else "info",
                })
        except (ValueError, TypeError):
            pass

    # Signal 2: Check recent git commits for task reference
    if focus_task_id:
        try:
            # Get last 3 commits
            result_git = subprocess.run(
                ["git", "log", "--oneline", "-3", "--format=%s"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if result_git.returncode == 0:
                commits = result_git.stdout.strip().split("\n")
                recent_commits = [c for c in commits if c]

                if recent_commits:
                    # Check if any recent commits reference the focused task
                    task_mentioned = any(
                        focus_task_id.lower() in commit.lower()
                        for commit in recent_commits
                    )
                    if not task_mentioned:
                        signals.append({
                            "type": "git_unrelated",
                            "message": f"Recent commits don't mention {focus_task_id}",
                            "severity": "info",
                        })
        except (subprocess.TimeoutExpired, FileNotFoundError):
            pass

    # Signal 3: Check for activity on different tasks (requires db_conn)
    if db_conn:
        try:
            from bloon.db import get_recent_activity

            recent = get_recent_activity(db_conn, limit=5)
            for activity in recent:
                if activity.get("task_id") and activity["task_id"] != focus_task_id:
                    event_type = activity.get("event_type", "")
                    # Significant activity on other tasks
                    if event_type in ("checkpoint", "started", "completed", "closed"):
                        signals.append({
                            "type": "cross_task",
                            "message": f"Activity on {activity['task_id']} ({event_type})",
                            "severity": "warning",
                        })
                        break  # One signal is enough
        except Exception as e:
            logger.debug(f"Error checking recent activity: {e}")

    # Determine alignment based on signals
    result["signals"] = signals

    warning_count = sum(1 for s in signals if s.get("severity") == "warning")
    info_count = sum(1 for s in signals if s.get("severity") == "info")

    if warning_count >= 2:
        result["alignment"] = "drifting"
        result["reason"] = "; ".join(s["message"] for s in signals[:2])
    elif warning_count >= 1:
        result["alignment"] = "drifting"
        result["reason"] = signals[0]["message"]
    elif info_count >= 2:
        result["alignment"] = "on_track"  # Minor signals, still OK
    else:
        result["alignment"] = "on_track"

    # Set drifting boolean based on alignment (fixes nudge gating mismatch)
    result["drifting"] = result["alignment"] == "drifting"

    return result


def update_drift_state(
    focus_task_id: Optional[str],
    db_conn=None,
    max_idle_minutes: int = 30,
) -> dict:
    """Check for drift and update session state.

    Returns the drift check result.
    """
    drift_result = check_drift(focus_task_id, db_conn, max_idle_minutes)

    # Update session state with alignment
    update_session_state(
        alignment=drift_result["alignment"],
        drift_signals=drift_result["signals"],
        last_drift_check=datetime.now().isoformat(),
    )

    return drift_result


def format_drift_nudge(drift_result: dict) -> Optional[str]:
    """Format a drift nudge message for additionalContext.

    Returns None if no nudge needed.

    RFC Principle: Zero manual overhead - user should not need to run commands.
    Suggest checkpoint or confirm the current focus rather than asking user to act.
    """
    if not drift_result.get("drifting"):
        return None

    alignment = drift_result.get("alignment", "unknown")
    reason = drift_result.get("reason", "")

    if alignment == "drifting":
        # Suggest checkpoint (AI action) rather than asking user to run commands
        return f"Drift detected: {reason}\nConsider running checkpoint to capture progress, or confirm we're still on this task."

    return None


def log_checkpoint(task_id: str) -> None:
    """Log a checkpoint event and reset drift timers.

    Called when user runs checkpoint commands.
    Stores checkpoint timestamp per-task to avoid incorrectly resetting
    the idle timer when checkpointing a different task.
    """
    now = datetime.now().isoformat()
    state = get_session_state() or {}

    # Store last_checkpoint per task
    checkpoints_by_task = state.get("last_checkpoint_by_task", {})
    checkpoints_by_task[task_id] = now

    update_session_state(
        last_checkpoint=now,  # Keep global for backward compat
        last_checkpoint_by_task=checkpoints_by_task,
        alignment="on_track",
        drift_signals=[],
    )
