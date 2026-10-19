"""Caller identity shared by local focus and advisory task claims."""

import os
import socket
from datetime import UTC, datetime

CLAIM_FIELDS = ("claimed_machine", "claimed_session", "claimed_agent", "claimed_at")


def machine_name() -> str:
    """Use the operator's machine label, falling back to the OS hostname."""
    return os.environ.get("MACHINE_NAME") or socket.gethostname()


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


def format_claim(task: dict) -> str:
    """Compact attribution for task tables and dashboards."""
    return " / ".join(str(task[key]) for key in CLAIM_FIELDS if task.get(key))
