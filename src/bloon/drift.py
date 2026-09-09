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
from datetime import datetime

from bloon.cli.common import (
    get_session_state,
    update_session_state,
)

logger = logging.getLogger(__name__)


def check_drift(
    focus_task_id: str | None,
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
                    signals.append(
                        {
                            "type": "idle",
                            "message": f"No checkpoint for {int(minutes_since_cp)} min",
                            "severity": "warning" if minutes_since_cp > 60 else "info",
                            "minutes": int(minutes_since_cp),
                        }
                    )
            elif minutes_elapsed > max_idle_minutes:
                signals.append(
                    {
                        "type": "idle",
                        "message": f"Focused for {int(minutes_elapsed)} min, no checkpoints",
                        "severity": "warning" if minutes_elapsed > 60 else "info",
                        "minutes": int(minutes_elapsed),
                    }
                )
        except (ValueError, TypeError):
            pass

    # Signal 2: Check recent git commits for task reference
    # Only check commits from the last 60 minutes to avoid false positives
    # from old commits that predate the current focus session.
    if focus_task_id:
        try:
            result_git = subprocess.run(
                ["git", "log", "--oneline", "-3", "--since=60 minutes ago", "--format=%s"],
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
                        focus_task_id.lower() in commit.lower() for commit in recent_commits
                    )
                    if not task_mentioned:
                        signals.append(
                            {
                                "type": "git_unrelated",
                                "message": f"Recent commits don't mention {focus_task_id}",
                                "severity": "info",
                            }
                        )
                # If no commits in the last hour, skip this signal entirely
        except (subprocess.TimeoutExpired, FileNotFoundError):
            pass

    # Signal 3: Check for activity on different tasks (requires db_conn)
    # Note: Cross-task activity is downgraded to info level (bl-143) since a
    # single event isn't necessarily drift - it only triggers drift when
    # combined with idle signals.
    if db_conn:
        try:
            from bloon.db import get_recent_activity

            recent = get_recent_activity(db_conn, limit=5)
            for activity in recent:
                if activity.get("task_id") and activity["task_id"] != focus_task_id:
                    event_type = activity.get("event_type", "")
                    # Significant activity on other tasks
                    if event_type in ("checkpoint", "started", "completed", "closed"):
                        signals.append(
                            {
                                "type": "cross_task",
                                "message": f"Activity on {activity['task_id']} ({event_type})",
                                "severity": "info",  # Downgraded from warning
                            }
                        )
                        break  # One signal is enough
        except Exception as e:
            logger.debug(f"Error checking recent activity: {e}")

    # Determine alignment based on signals
    # Require compound signals to avoid false positives (bl-143):
    # - Single warning is not enough (could be normal workflow)
    # - Need 2+ warnings, OR idle + another non-idle signal
    # - Exception: very long idle (>120 min) can drift on its own
    result["signals"] = signals

    warning_signals = [s for s in signals if s.get("severity") == "warning"]
    warning_count = len(warning_signals)

    # Separate idle and non-idle signals for compound logic
    idle_signals = [s for s in signals if s.get("type") == "idle"]
    non_idle_signals = [s for s in signals if s.get("type") != "idle"]
    has_idle = len(idle_signals) > 0
    has_non_idle = len(non_idle_signals) > 0

    # Check for very long idle (>480 min / 8 hours) which can drift on its own.
    # 120 min was too aggressive - fires after normal breaks, meetings, and
    # overnight gaps. 8 hours better represents a genuinely stale session.
    very_long_idle = False
    if has_idle:
        for sig in idle_signals:
            # Use numeric minutes field for robustness (avoids text parsing)
            minutes = sig.get("minutes", 0)
            if minutes > 480:
                very_long_idle = True
                break

    if warning_count >= 2:
        # Two or more warnings = definitely drifting
        result["alignment"] = "drifting"
        result["reason"] = "; ".join(s["message"] for s in warning_signals[:2])
    elif very_long_idle:
        # Very long idle (>120 min) can drift on its own
        result["alignment"] = "drifting"
        result["reason"] = idle_signals[0]["message"]
    elif has_idle and has_non_idle:
        # Idle + another non-idle signal = compound indicator of drift
        result["alignment"] = "drifting"
        result["reason"] = f"{idle_signals[0]['message']}; {non_idle_signals[0]['message']}"
    elif warning_count == 1:
        # Single warning without compound signal = soft alert, not drifting yet
        result["alignment"] = "on_track"
    else:
        result["alignment"] = "on_track"

    # Set drifting boolean based on alignment (fixes nudge gating mismatch)
    result["drifting"] = result["alignment"] == "drifting"

    return result


def update_drift_state(
    focus_task_id: str | None,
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


def format_drift_nudge(drift_result: dict) -> str | None:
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
        return (
            f"Drift detected: {reason}\n"
            "Consider running checkpoint to capture progress, or confirm we're still on this task."
        )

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
