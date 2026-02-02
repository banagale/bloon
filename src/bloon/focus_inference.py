"""Bloon focus inference module.

RFC Section 3.1 "Focus Inference Engine" - Detect focus beyond explicit task IDs.

This module provides infrastructure for:
1. State transition logging (focus acquired, shifted, lost)
2. Time-on-task calculations
3. Extended unfocused detection
4. Weak signal collection for future LLM classification

The actual LLM-based classification is deferred to bl-140 (async pulse analysis).
This module provides the foundation and heuristic signals.
"""

import json
import logging
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


def get_session_state_file() -> Path:
    """Get path to ~/.bloon/session-state.json file."""
    return Path.home() / ".bloon" / "session-state.json"


def get_session_state() -> Optional[dict]:
    """Read session state from ~/.bloon/session-state.json."""
    state_file = get_session_state_file()
    if state_file.exists():
        try:
            return json.loads(state_file.read_text())
        except (json.JSONDecodeError, IOError):
            return None
    return None


def update_session_state(**updates) -> dict:
    """Update session state file, merging with existing state."""
    state_file = get_session_state_file()
    state_file.parent.mkdir(parents=True, exist_ok=True)

    state = get_session_state() or {}

    for key, value in updates.items():
        if value is None:
            state.pop(key, None)
        elif isinstance(value, dict) and isinstance(state.get(key), dict):
            state[key] = {**state[key], **value}
        else:
            state[key] = value

    state_file.write_text(json.dumps(state, indent=2))
    return state


# =============================================================================
# State Transition Types
# =============================================================================

TRANSITION_ACQUIRED = "acquired"      # None -> bl-XX
TRANSITION_SHIFTED = "shifted"        # bl-XX -> bl-YY
TRANSITION_LOST = "lost"              # bl-XX -> None
TRANSITION_MAINTAINED = "maintained"  # bl-XX -> bl-XX (no change)


def log_focus_transition(
    old_focus: Optional[str],
    new_focus: Optional[str],
    source: str = "manual",
    note: Optional[str] = None,
) -> dict:
    """Log a focus state transition.

    Args:
        old_focus: Previous focused task ID (or None)
        new_focus: New focused task ID (or None)
        source: How the transition was triggered (manual, hook, inference)
        note: Optional note about the transition

    Returns:
        Transition record dict
    """
    now = datetime.now()

    # Determine transition type
    if old_focus is None and new_focus is not None:
        transition_type = TRANSITION_ACQUIRED
    elif old_focus is not None and new_focus is None:
        transition_type = TRANSITION_LOST
    elif old_focus is not None and new_focus is not None and old_focus != new_focus:
        transition_type = TRANSITION_SHIFTED
    elif old_focus == new_focus:
        transition_type = TRANSITION_MAINTAINED
    else:
        transition_type = "unknown"

    # Calculate duration on previous focus
    duration_seconds = None
    state = get_session_state() or {}
    focus_info = state.get("focus", {})

    if old_focus and focus_info.get("started_at"):
        try:
            started = datetime.fromisoformat(focus_info["started_at"])
            duration = now - started
            duration_seconds = int(duration.total_seconds())
        except (ValueError, TypeError):
            pass

    # Build transition record
    transition = {
        "timestamp": now.isoformat(),
        "type": transition_type,
        "from": old_focus,
        "to": new_focus,
        "source": source,
        "duration_seconds": duration_seconds,
    }
    if note:
        transition["note"] = note

    # Append to transitions log
    transitions = state.get("transitions", [])
    transitions.append(transition)
    # Keep last 50 transitions
    if len(transitions) > 50:
        transitions = transitions[-50:]

    # Update session state
    update_session_state(
        transitions=transitions,
        last_transition=transition,
    )

    return transition


def get_time_on_task(task_id: str) -> int:
    """Get total seconds spent on a task from transition log.

    Sums all periods where this task was focused.
    """
    state = get_session_state() or {}
    transitions = state.get("transitions", [])

    total_seconds = 0
    for t in transitions:
        if t.get("from") == task_id and t.get("duration_seconds"):
            total_seconds += t["duration_seconds"]

    # Add current period if still focused
    focus_info = state.get("focus", {})
    if focus_info.get("issue") == task_id and focus_info.get("started_at"):
        try:
            started = datetime.fromisoformat(focus_info["started_at"])
            current_duration = (datetime.now() - started).total_seconds()
            total_seconds += int(current_duration)
        except (ValueError, TypeError):
            pass

    return total_seconds


# =============================================================================
# Focus Detection Signals
# =============================================================================

def extract_task_ids_from_text(text: str) -> list[str]:
    """Extract potential task IDs from text.

    Pattern: 2-4 letter prefix, dash, 1-4 digits (e.g., bl-75, pd-123)
    """
    # Normalize dashes
    text = text.replace("–", "-").replace("—", "-")
    # Add missing dashes (bl85 -> bl-85)
    text = re.sub(r'\b([a-zA-Z]{2,4})([0-9]{1,4})\b', r'\1-\2', text)

    pattern = r'[a-zA-Z]{2,4}-[0-9]{1,4}'
    matches = re.findall(pattern, text, re.IGNORECASE)

    # Deduplicate while preserving order
    seen = set()
    result = []
    for m in matches:
        m_lower = m.lower()
        if m_lower not in seen:
            seen.add(m_lower)
            result.append(m_lower)

    return result


def get_weak_focus_signals(
    recent_files: Optional[list[str]] = None,
    recent_commands: Optional[list[str]] = None,
) -> list[dict]:
    """Collect weak signals for focus inference.

    These signals are used by async pulse analysis (bl-140) for
    LLM-based focus classification when explicit task IDs aren't mentioned.

    Args:
        recent_files: List of recently accessed file paths
        recent_commands: List of recently run commands

    Returns:
        List of signal dicts with type, value, and confidence
    """
    signals = []

    # Signal: Recent files matching project patterns
    if recent_files:
        for filepath in recent_files[:10]:
            # Extract project-like patterns from path
            parts = Path(filepath).parts
            for part in parts:
                if part.startswith("contextify"):
                    signals.append({
                        "type": "file_path",
                        "value": "contextify",
                        "confidence": 0.6,
                    })
                elif part.startswith("bloon"):
                    signals.append({
                        "type": "file_path",
                        "value": "bloon",
                        "confidence": 0.6,
                    })

    # Signal: Recent bloon commands
    if recent_commands:
        for cmd in recent_commands[:5]:
            task_ids = extract_task_ids_from_text(cmd)
            for tid in task_ids:
                signals.append({
                    "type": "command_mention",
                    "value": tid,
                    "confidence": 0.9,
                })

    return signals


# =============================================================================
# Extended Unfocused Detection
# =============================================================================

def check_extended_unfocused(
    unfocused_threshold_minutes: int = 10,
) -> Optional[str]:
    """Check if the session has been unfocused for too long.

    Returns a gentle prompt message if unfocused time exceeds threshold,
    otherwise returns None.
    """
    state = get_session_state() or {}
    focus_info = state.get("focus")

    # If we have focus, not unfocused
    if focus_info and focus_info.get("issue"):
        return None

    # Check when focus was last cleared
    last_transition = state.get("last_transition", {})
    if last_transition.get("type") == TRANSITION_LOST:
        try:
            lost_at = datetime.fromisoformat(last_transition["timestamp"])
            unfocused_duration = datetime.now() - lost_at
            minutes_unfocused = unfocused_duration.total_seconds() / 60

            if minutes_unfocused >= unfocused_threshold_minutes:
                return (
                    f"I'm not sure what issue you're working on "
                    f"(unfocused for {int(minutes_unfocused)} min). "
                    "Should I track this as a new task?"
                )
        except (ValueError, TypeError, KeyError):
            pass

    # Check session start without focus
    last_focus_change = state.get("last_focus_change")
    if not focus_info and last_focus_change:
        try:
            changed_at = datetime.fromisoformat(last_focus_change)
            duration = datetime.now() - changed_at
            minutes = duration.total_seconds() / 60

            if minutes >= unfocused_threshold_minutes:
                return (
                    f"No task has been focused for {int(minutes)} minutes. "
                    "What would you like to work on?"
                )
        except (ValueError, TypeError):
            pass

    return None


def format_focus_summary() -> str:
    """Format a summary of recent focus activity for display."""
    state = get_session_state() or {}
    focus_info = state.get("focus", {})
    transitions = state.get("transitions", [])[-5:]  # Last 5

    lines = []

    # Current focus
    if focus_info.get("issue"):
        task_id = focus_info["issue"]
        title = focus_info.get("title", "")
        time_on_task = get_time_on_task(task_id)
        minutes = time_on_task // 60

        if title:
            lines.append(f"Current: {task_id} - {title} ({minutes}min)")
        else:
            lines.append(f"Current: {task_id} ({minutes}min)")
    else:
        lines.append("Current: No focus")

    # Recent transitions
    if transitions:
        lines.append("")
        lines.append("Recent transitions:")
        for t in transitions[-3:]:
            t_type = t.get("type", "?")
            from_task = t.get("from", "none")
            to_task = t.get("to", "none")
            duration = t.get("duration_seconds")

            if t_type == TRANSITION_SHIFTED:
                dur_str = f" ({duration // 60}min)" if duration else ""
                lines.append(f"  {from_task} -> {to_task}{dur_str}")
            elif t_type == TRANSITION_ACQUIRED:
                lines.append(f"  -> {to_task} (acquired)")
            elif t_type == TRANSITION_LOST:
                dur_str = f" ({duration // 60}min)" if duration else ""
                lines.append(f"  {from_task} -> (unfocused){dur_str}")

    return "\n".join(lines)
