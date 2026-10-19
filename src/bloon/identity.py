"""Caller identity shared by local focus and advisory task claims."""

import os
import socket
import subprocess
import sys
from datetime import UTC, datetime

CLAIM_FIELDS = ("claimed_machine", "claimed_session", "claimed_agent", "claimed_at")


def machine_name() -> str:
    """Match the shell: env label, macOS ComputerName, then OS hostname."""
    if name := os.environ.get("MACHINE_NAME"):
        return name
    if sys.platform == "darwin":
        try:
            result = subprocess.run(
                ["/usr/sbin/scutil", "--get", "ComputerName"],
                capture_output=True,
                text=True,
                check=True,
            )
            if name := result.stdout.rstrip("\n"):
                return name
        except (OSError, subprocess.CalledProcessError):
            pass
    return socket.gethostname()


def detect_session_info() -> tuple[str | None, str | None]:
    """Detect the calling runtime without requiring a local sessions row."""
    for variable, runtime in (
        ("CLAUDE_SESSION_ID", "claude"),
        ("CODEX_SESSION_ID", "codex"),
        ("CODEX_THREAD_ID", "codex"),
        ("GEMINI_SESSION_ID", "gemini"),
        ("CURSOR_SESSION_ID", "cursor"),
        ("COPILOT_SESSION_ID", "copilot"),
        ("BLOON_SESSION_ID", "claude"),
    ):
        if session := os.environ.get(variable):
            return session, runtime
    if os.environ.get("CLAUDECODE"):
        return None, "claude"
    return None, None


def claim_values(session_id: str | None = None) -> dict[str, str | None]:
    """Capture attribution; absent session/runtime stay unknown."""
    session, agent = detect_session_info()
    return {
        "claimed_machine": machine_name(),
        "claimed_session": session_id or session,
        "claimed_agent": agent,
        "claimed_at": datetime.now(UTC).isoformat(),
    }


def _claim_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return None


def format_claim_time(value: str | None) -> str:
    """Human-readable local time for the detailed task display."""
    stamp = _claim_time(value)
    return stamp.strftime("%b %d, %Y %H:%M %Z") if stamp else (value or "")


def format_claim(task: dict) -> str:
    """Single-line machine, runtime and age; full session details stay in show."""
    parts = [str(task[key]) for key in ("claimed_machine", "claimed_agent") if task.get(key)]
    if stamp := _claim_time(task.get("claimed_at")):
        seconds = max(0, int((datetime.now(UTC) - stamp).total_seconds()))
        if seconds < 60:
            parts.append("just now")
        elif seconds < 3600:
            parts.append(f"{seconds // 60}m ago")
        elif seconds < 86400:
            parts.append(f"{seconds // 3600}h ago")
        else:
            parts.append(f"{seconds // 86400}d ago")
    return " / ".join(" ".join(part.split()) for part in parts)
