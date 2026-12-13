"""Bloon CLI shared utilities and types."""

import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import NoReturn

import click
from rich.console import Console
from rich.markup import escape

from bloon.config import get_db_path
from bloon.db import (
    UnsupportedSchemaVersionError,
    alias_reason,
    clear_focus,
    create_project,
    get_connection,
    get_focus,
    get_project,
    infer_project_prefix,
    init_db,
    prefix_exists,
    prefix_unavailable_reason,
    resolve_task_alias,
    set_focus,
)
from bloon.identity import CLAIM_FIELDS, format_claim, machine_name
from bloon.identity import detect_session_info as detect_session_info
from bloon.ids import normalize_prefix

_SQLITE_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")


def _format_tags(tags) -> str:
    """Tags for display, ", " separated (same as bloon.cli.history.format_tags)."""
    parts = tags if isinstance(tags, list) else str(tags).split(",")
    return ", ".join(t.strip() for t in parts if t.strip())


def normalize_datetime(dt_str: str | None) -> str | None:
    """Normalize a datetime string to ISO 8601 format with T separator.

    SQLite CURRENT_TIMESTAMP produces 'YYYY-MM-DD HH:MM:SS' while Python
    datetime.isoformat() produces 'YYYY-MM-DDTHH:MM:SS.ffffff'. This function
    ensures consistent ISO 8601 output for JSON APIs.
    """
    if dt_str is None:
        return None
    # Only replace if the string looks like a SQLite datetime
    if _SQLITE_DATETIME_RE.match(dt_str):
        return dt_str.replace(" ", "T", 1)
    return dt_str


# =============================================================================
# Console instances
# =============================================================================

console = Console()
error_console = Console(stderr=True)


def fail(
    message: str,
    *,
    json_output: bool = False,
    exit_code: int = 1,
    style: str = "red",
    hint: str | None = None,
    extra: dict | None = None,
) -> NoReturn:
    """Single CLI failure path: emit an error to stderr and exit nonzero.

    This is the one place command errors are rendered, so the json-stderr
    contract lives here rather than being re-implemented per command. Under
    ``--json`` it writes exactly one JSON error document
    (``{"error": message, **extra}``) to stderr, keeping stdout clean for
    machine parsing. Otherwise it writes a styled message (and an optional
    dim hint line) to stderr. It always exits with ``exit_code`` (nonzero by
    default).

    Args:
        message: Human-readable error text (no rich markup).
        json_output: When True, emit a JSON error document instead of styled text.
        exit_code: Process exit code (must be nonzero to signal failure).
        style: Rich style for the non-JSON message.
        hint: Optional follow-up guidance shown dimmed in non-JSON mode.
        extra: Additional keys merged into the JSON error document.
    """
    if not json_output:
        # Commands that take --json get the JSON error shape without having
        # to thread the flag through every failure site.
        ctx = click.get_current_context(silent=True)
        json_output = bool(ctx and (ctx.params.get("json_output") or ctx.params.get("as_json")))
    if json_output:
        doc: dict = {"error": message}
        if extra:
            doc.update(extra)
        click.echo(json.dumps(doc), err=True)
    else:
        # message and hint are plain text that often quotes user input (titles,
        # tags), so brackets in them must print literally, not as Rich markup.
        error_console.print(f"[{style}]{escape(message)}[/{style}]")
        if hint:
            error_console.print(f"[dim]{escape(hint)}[/dim]")
    sys.exit(exit_code)


# =============================================================================
# Custom Click types
# =============================================================================


class PriorityType(click.ParamType):
    """Custom Click type that accepts flexible priority formats.

    Accepts: 0-3, p0-p3, P0-P3, high/medium/low/lowest, urgent/normal
    Normalizes to integer 0-3 (0=highest priority).
    """

    name = "priority"

    PRIORITY_MAP = {
        # Direct integers
        "0": 0,
        "1": 1,
        "2": 2,
        "3": 3,
        # P-prefixed (common AI pattern)
        "p0": 0,
        "p1": 1,
        "p2": 2,
        "p3": 3,
        # Word forms
        "urgent": 0,
        "high": 1,
        "medium": 2,
        "normal": 2,
        "low": 3,
        "lowest": 3,
        "none": 3,
        "backlog": 3,
    }

    def convert(self, value, param, ctx):
        if value is None:
            return None
        if isinstance(value, int):
            if 0 <= value <= 3:
                return value
            self.fail(f"Priority must be 0-3, got {value}", param, ctx)

        normalized = str(value).lower().strip()
        if normalized in self.PRIORITY_MAP:
            return self.PRIORITY_MAP[normalized]

        # Try parsing as int directly
        try:
            int_val = int(normalized)
            if 0 <= int_val <= 3:
                return int_val
            self.fail(f"Priority must be 0-3, got {int_val}", param, ctx)
        except ValueError:
            pass

        valid = "0-3, p0-p3, high, medium, low, urgent"
        self.fail(f"Invalid priority '{value}'. Valid: {valid}", param, ctx)


PRIORITY = PriorityType()


TASK_REDIRECTS_META = "bloon.task_redirects"
CLI_ARGV_META = "bloon.argv"


def _lookup_task_redirect(task_id: str) -> tuple[str, str] | None:
    """(new id, "renamed" | "moved") when ``task_id`` is only an alias.

    Opens the database read-only: parsing an argument must never write, and
    a missing database or a pre-alias schema simply means no redirect.
    """
    if "-" not in task_id:
        return None
    try:
        db_path = get_db_path()
        if not db_path.exists():
            return None
        conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    except (OSError, sqlite3.Error, ValueError):
        return None
    conn.row_factory = sqlite3.Row
    try:
        if conn.execute("SELECT 1 FROM tasks WHERE id = ?", (task_id,)).fetchone():
            return None
        new_id = resolve_task_alias(conn, task_id)
        if not new_id or not conn.execute("SELECT 1 FROM tasks WHERE id = ?", (new_id,)).fetchone():
            return None
        try:
            reason = alias_reason(conn, task_id, new_id)
        except sqlite3.Error:
            reason = "moved"
        return new_id, reason
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def redirect_note(old_id: str, new_id: str, reason: str) -> str:
    """One line saying an old id was followed, the way `bloon move` aliases read."""
    if reason == "renamed":
        old_prefix = old_id.rsplit("-", 1)[0]
        new_prefix = new_id.rsplit("-", 1)[0]
        return (
            f"{old_id} redirected to {new_id} (renamed: prefix {old_prefix}- is now {new_prefix}-)"
        )
    return f"{old_id} redirected to {new_id} (moved)"


def requested_task_id(task_id: str) -> str:
    """The id the user typed for ``task_id``, before TASK_ID followed an alias."""
    ctx = click.get_current_context(silent=True)
    if ctx is None:
        return task_id
    for old_id, new_id in ctx.meta.get(TASK_REDIRECTS_META, []):
        if new_id == task_id:
            return old_id
    return task_id


class TaskIdType(click.ParamType):
    """Custom Click type that normalizes task IDs and follows aliases.

    Task IDs are stored lowercase (e.g., bl-53) but users may type
    BL-53, Bl-53, etc. This accepts any case.

    An id that is no longer a task but redirects to one (after `bloon move`
    or `bloon project rename --reserve-alias`) converts to the current id, so
    every command acts on the task it names. A note goes to stderr unless the
    command was given --json, whose output already carries the resolved id.
    """

    name = "task_id"

    def convert(self, value, param, ctx):
        if value is None:
            return None
        task_id = str(value).lower().strip()
        redirect = _lookup_task_redirect(task_id)
        if redirect is None:
            return task_id
        new_id, reason = redirect
        if ctx is not None:
            ctx.meta.setdefault(TASK_REDIRECTS_META, []).append((task_id, new_id))
            argv = ctx.meta.get(CLI_ARGV_META, [])
        else:
            argv = []
        if "--json" not in argv:
            note = escape(redirect_note(task_id, new_id, reason))
            error_console.print(f"[yellow]Note: {note}[/yellow]")
        return new_id


TASK_ID = TaskIdType()


class ProjectPrefixType(click.ParamType):
    """Validate prefixes at CLI boundaries, including interactive prompts."""

    name = "prefix"

    def convert(self, value: str, param: click.Parameter | None, ctx: click.Context | None) -> str:
        try:
            return normalize_prefix(value)
        except ValueError as exc:
            self.fail(str(exc), param, ctx)


PROJECT_PREFIX = ProjectPrefixType()


# =============================================================================
# Database helper
# =============================================================================


def get_db():
    """Get database connection, initializing if needed."""
    db_path = get_db_path()
    conn = get_connection(db_path)
    try:
        init_db(conn)
    except UnsupportedSchemaVersionError as exc:
        conn.close()
        raise click.ClickException(str(exc)) from exc
    return conn


# =============================================================================
# Date utilities
# =============================================================================


def parse_date(date_str: str) -> str | None:
    """Parse date string to ISO format.

    Supports:
    - ISO format: 2026-01-15
    - Relative: +7d, +2w
    - Keywords: today, tomorrow, monday, next monday
    """
    if not date_str:
        return None

    date_str = date_str.lower().strip()

    # Relative dates
    if date_str.startswith("+"):
        num = int(date_str[1:-1])
        unit = date_str[-1]
        if unit == "d":
            delta = timedelta(days=num)
        elif unit == "w":
            delta = timedelta(weeks=num)
        else:
            raise click.BadParameter(f"Unknown time unit: {unit}")
        return (datetime.now() + delta).strftime("%Y-%m-%d")

    # Keywords
    today = datetime.now()
    if date_str == "today":
        return today.strftime("%Y-%m-%d")
    elif date_str == "tomorrow":
        return (today + timedelta(days=1)).strftime("%Y-%m-%d")

    # Try ISO format
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
        return date_str
    except ValueError:
        pass

    raise click.BadParameter(f"Cannot parse date: {date_str}")


def parse_due_within(due_within: str) -> int:
    """Parse due-within string to days."""
    if due_within.endswith("d"):
        return int(due_within[:-1])
    elif due_within.endswith("w"):
        return int(due_within[:-1]) * 7
    else:
        return int(due_within)


def format_date(date_str: str | None) -> str:
    """Format date for display."""
    if not date_str:
        return "-"
    try:
        dt = datetime.strptime(date_str[:10], "%Y-%m-%d")
        return dt.strftime("%b %d")
    except (ValueError, TypeError):
        return date_str[:10] if date_str else "-"


def format_duration(seconds: int) -> str:
    """Format seconds into human-readable duration."""
    if seconds < 60:
        return f"{seconds}s"
    elif seconds < 3600:
        minutes = seconds // 60
        return f"{minutes}m"
    else:
        hours = seconds // 3600
        minutes = (seconds % 3600) // 60
        if minutes:
            return f"{hours}h {minutes}m"
        return f"{hours}h"


# =============================================================================
# Task utilities
# =============================================================================


PROJECT_NAME_PATTERN = r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}"

# Reference types accepted by `ref`, `add --ref` and `--add`.
KNOWN_REF_TYPES = (
    "linear",
    "github",
    "gh",
    "url",
    "pr",
    "branch",
    "commit",
    "file",
    "doc",
    "markdown",
    "md",
)


def validate_project_name(name: str) -> str:
    """Reject empty or oddly-shaped project names with the allowed pattern."""
    if not re.fullmatch(PROJECT_NAME_PATTERN, name or ""):
        raise click.UsageError(
            f"Invalid project name {name!r}: use 1-64 letters, digits, '.', '_' or '-', "
            f"starting with a letter or digit (pattern {PROJECT_NAME_PATTERN})."
        )
    return name


def parse_ref(ref_str: str) -> tuple[str, str]:
    """Parse ref string into (type, value). Auto-detects type when no prefix given.

    Explicit prefix examples:
        linear:PROJ-123  -> ("linear", "PROJ-123")
        url:https://x.com -> ("url", "https://x.com")

    Auto-detection (no prefix):
        https://example.com -> ("url", "https://example.com")
        PROJ-123           -> ("linear", "PROJ-123")
        #456                -> ("gh", "456")
        456                 -> ("gh", "456")
    """
    # URLs contain colons, so check for http prefix before splitting on colon
    if ":" in ref_str and not ref_str.startswith("http"):
        ref_type, ref_value = ref_str.split(":", 1)
        ref_type = ref_type.strip().lower()
        ref_value = ref_value.strip()
        if ref_type not in KNOWN_REF_TYPES:
            raise click.BadParameter(
                f"Unknown reference type {ref_type!r}. Known types: {', '.join(KNOWN_REF_TYPES)}"
            )
        if not ref_value:
            raise click.BadParameter(f"Reference {ref_type}: needs a value")
        return ref_type, ref_value

    # Auto-detection for common patterns
    if ref_str.startswith("http"):
        return "url", ref_str
    upper = ref_str.upper()
    if re.match(r"^[A-Z]+-\d+$", upper):
        # Linear-style issue ID: PROJ-123, PROJ-456
        return "linear", ref_str
    if ref_str.startswith("#"):
        return "gh", ref_str.lstrip("#")
    if ref_str.isdigit():
        return "gh", ref_str

    raise click.BadParameter(
        f"Cannot auto-detect ref type for: {ref_str}\n"
        f"Use explicit prefix (linear:PROJ-123, gh:123, url:https://...)"
    )


def get_all_descendants(conn, parent_id: str, all_tasks: list[dict]) -> list[dict]:
    """Get all descendant tasks of a parent (recursive).

    Uses the all_tasks list to find descendants efficiently.
    """
    # Build a lookup by parent_id
    children_by_parent = {}
    for task in all_tasks:
        pid = task.get("parent_id")
        if pid:
            if pid not in children_by_parent:
                children_by_parent[pid] = []
            children_by_parent[pid].append(task)

    # Recursively collect all descendants
    result = []
    to_process = [parent_id]

    while to_process:
        current_parent = to_process.pop()
        children = children_by_parent.get(current_parent, [])
        for child in children:
            result.append(child)
            to_process.append(child["id"])

    return result


def infer_phase(task: dict, has_subtasks: bool = False) -> str:
    """Infer lifecycle phase from task state.

    Phases (in priority order):
        done        - status is done or archived
        in_progress - status is in_progress
        decomposed  - has subtasks
        defined     - has done_when criteria
        research    - has description but no done_when
        captured    - just a title
    """
    status = task.get("status", "open")
    if status in ("done", "archived"):
        return "done"
    if status == "in_progress":
        return "in_progress"
    if has_subtasks:
        return "decomposed"
    if task.get("done_when"):
        return "defined"
    if task.get("description"):
        return "research"
    return "captured"


LIFECYCLE_PHASES = ("captured", "research", "defined", "decomposed", "in_progress", "done")


def task_to_dict(
    task: dict,
    refs: list | None = None,
    attachments: list | None = None,
    comments: list | None = None,
    phase: str | None = None,
) -> dict:
    """Convert task to JSON-serializable dict."""
    result = {
        "id": task["id"],
        "title": task["title"],
        "project": task["project"],
        "status": task["status"],
        "priority": task["priority"],
        "due": task["due"],
        "defer": task["defer"],
        "owner": task["owner"],
        "tags": task["tags"].split(",") if task["tags"] else [],
        "blocked_by": task["blocked_by"].split(",") if task["blocked_by"] else [],
        "parent_id": task["parent_id"],
        "description": task["description"],
        "done_when": task.get("done_when"),
        "created_in_session": task.get("created_in_session"),
        "created_at": task["created_at"],
        "updated_at": task["updated_at"],
        "completed_at": task["completed_at"],
    }
    result.update({key: task.get(key) for key in CLAIM_FIELDS})
    if phase is not None:
        result["phase"] = phase
    if refs is not None:
        result["refs"] = [
            {
                "type": r["ref_type"],
                "value": r["ref_value"],
                "label": r["label"],
                "description": r.get("description"),
            }
            for r in refs
        ]
    if attachments is not None:
        result["attachments"] = [
            {
                "hash": a["hash"],
                "filename": a.get("filename") or a.get("original_name"),
                "label": a.get("label"),
                "size": a["size"],
                "mime_type": a.get("mime_type"),
                "storage": a.get("storage", "unknown"),
                "status": a.get("status", "unknown"),
                "added_at": normalize_datetime(a.get("added_at")),
            }
            for a in attachments
        ]
    if comments is not None:
        result["comments"] = [
            {
                "id": c["id"],
                "body": c["body"],
                "created_at": normalize_datetime(c["created_at"]),
            }
            for c in comments
        ]
    return result


def format_size(size_bytes: int) -> str:
    """Format file size in human-readable format."""
    if size_bytes < 1024:
        return f"{size_bytes}B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f}KB"
    elif size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f}MB"
    else:
        return f"{size_bytes / (1024 * 1024 * 1024):.1f}GB"


def format_tasks_markdown(tasks: list[dict], project: str | None = None) -> str:
    """Format tasks as GitHub-flavored markdown with checkboxes.

    Groups tasks by status (Open, In Progress, Done, Archived).
    """
    if not tasks:
        if project:
            return f"# Tasks: {project}\n\nNo tasks found.\n"
        return "# Tasks\n\nNo tasks found.\n"

    lines = []

    # Header
    if project:
        lines.append(f"# Tasks: {project}")
    else:
        lines.append("# Tasks")
    lines.append("")

    # Group tasks by status
    status_order = ["open", "in_progress", "done", "archived"]
    status_labels = {
        "open": "Open",
        "in_progress": "In Progress",
        "done": "Done",
        "archived": "Archived",
    }

    tasks_by_status = {}
    for task in tasks:
        status = task.get("status", "open")
        if status not in tasks_by_status:
            tasks_by_status[status] = []
        tasks_by_status[status].append(task)

    for status in status_order:
        if status not in tasks_by_status:
            continue

        status_tasks = tasks_by_status[status]
        label = status_labels.get(status, status.title())
        lines.append(f"## {label} ({len(status_tasks)})")
        lines.append("")

        for task in status_tasks:
            # Checkbox based on status
            checkbox = "[x]" if status in ("done", "archived") else "[ ]"

            # Build metadata inline
            meta_parts = []
            if task.get("priority") is not None:
                meta_parts.append(f"P{task['priority']}")
            if task.get("due"):
                meta_parts.append(f"due: {task['due'][:10]}")
            if task.get("completed_at"):
                meta_parts.append(f"completed: {task['completed_at'][:10]}")

            meta_str = f" ({', '.join(meta_parts)})" if meta_parts else ""

            # Title (use as-is, titles shouldn't break markdown)
            title = task.get("title", "")

            lines.append(f"- {checkbox} **{task['id']}** {title}{meta_str}")

            if claim := format_claim(task):
                lines.append(f"  - Claim: {claim}")

            # Add tags as sub-item
            tags = task.get("tags")
            if tags:
                lines.append(f"  - Tags: {_format_tags(tags)}")

            # Add blocked_by as sub-item
            blocked_by = task.get("blocked_by")
            if blocked_by:
                lines.append(f"  - Blocked by: {blocked_by}")

            # Add refs as sub-item (if present in task dict)
            refs = task.get("refs", [])
            if refs:
                ref_strs = [f"[{r['type']}] {r['value']}" for r in refs]
                lines.append(f"  - Refs: {', '.join(ref_strs)}")

            # Add description as sub-item (truncated)
            description = task.get("description")
            if description:
                desc_preview = description.replace("\n", " ")
                if len(desc_preview) > 100:
                    desc_preview = desc_preview[:100] + "..."
                lines.append(f"  - Description: {desc_preview}")

        lines.append("")

    return "\n".join(lines)


def format_tasks_csv(tasks: list[dict]) -> str:
    """Format tasks as CSV with header row.

    Uses csv.DictWriter with QUOTE_MINIMAL for proper escaping.
    """
    fieldnames = [
        "id",
        "title",
        "project",
        "status",
        "priority",
        "due",
        "defer",
        "owner",
        "tags",
        "blocked_by",
        "parent_id",
        "description",
        "created_at",
        "updated_at",
        "completed_at",
        *CLAIM_FIELDS,
    ]

    output = io.StringIO()
    writer = csv.DictWriter(
        output,
        fieldnames=fieldnames,
        quoting=csv.QUOTE_MINIMAL,
        extrasaction="ignore",
    )
    writer.writeheader()

    for task in tasks:
        # Convert task dict to row, handling list fields
        row = {
            "id": task.get("id", ""),
            "title": task.get("title", ""),
            "project": task.get("project", ""),
            "status": task.get("status", ""),
            "priority": task.get("priority", ""),
            "due": task.get("due") or "",
            "defer": task.get("defer") or "",
            "owner": task.get("owner") or "",
            "tags": task.get("tags") or "",
            "blocked_by": task.get("blocked_by") or "",
            "parent_id": task.get("parent_id") or "",
            "description": task.get("description") or "",
            "created_at": task.get("created_at") or "",
            "updated_at": task.get("updated_at") or "",
            "completed_at": task.get("completed_at") or "",
        }
        row.update({key: task.get(key) or "" for key in CLAIM_FIELDS})
        writer.writerow(row)

    return output.getvalue()


# =============================================================================
# Git utilities
# =============================================================================


def get_git_context() -> dict | None:
    """Get current git commit and branch, or None if not in git repo."""
    try:
        commit = (
            subprocess.check_output(
                ["git", "rev-parse", "--short", "HEAD"], stderr=subprocess.DEVNULL
            )
            .decode()
            .strip()
        )
        branch = (
            subprocess.check_output(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"], stderr=subprocess.DEVNULL
            )
            .decode()
            .strip()
        )
        return {"commit": commit, "branch": branch}
    except Exception:
        return None


# =============================================================================
# Project utilities
# =============================================================================


def stdin_is_interactive() -> bool:
    """True when stdin is a terminal a person can answer prompts on."""
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def confirm_or_fail(message: str, skip_flag: str, *, default: bool = False) -> bool:
    """Ask for confirmation, or fail fast naming the flag that skips it.

    Without a TTY a prompt can only hang or abort, so say how to proceed.
    """
    if not stdin_is_interactive():
        raise click.UsageError(
            f"Confirmation required ({message.strip()}). Re-run with {skip_flag}."
        )
    return click.confirm(message, default=default)


_PRIORITY_WORDS = {
    "0",
    "1",
    "2",
    "3",
    "p0",
    "p1",
    "p2",
    "p3",
    "high",
    "urgent",
    "critical",
    "low",
    "medium",
    "normal",
}


def looks_like_priority(value: str) -> bool:
    """True when a value passed as a project name is probably a priority."""
    return value.strip().lower() in _PRIORITY_WORDS


def resolve_project_prefix(
    conn: sqlite3.Connection,
    project_name: str,
    prefix: str | None = None,
    *,
    allow_prompt: bool = True,
) -> str:
    """Resolve registration without writes; stdin consumers must forbid prompts."""
    if prefix is not None:
        prefix = PROJECT_PREFIX.convert(prefix, None, None)
    existing = get_project(conn, project_name)
    if existing:
        return PROJECT_PREFIX.convert(existing["prefix"], None, None)

    validate_project_name(project_name)

    if prefix is None:
        try:
            prefix = infer_project_prefix(conn, project_name)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc

    if prefix is not None:
        return prefix

    if looks_like_priority(project_name):
        raise click.UsageError(
            f"'{project_name}' looks like a priority, not a project name. "
            f"Use --priority {project_name} to set priority "
            "(-p is the project). To create a project with this name, "
            "register it first with: bloon project add NAME --prefix XX"
        )

    if not allow_prompt:
        raise click.UsageError(
            f"Project '{project_name}' needs a prefix. Specify --prefix; "
            "stdin is reserved for task data."
        )

    if not stdin_is_interactive():
        raise click.UsageError(
            f"Project '{project_name}' is not registered and stdin is not a terminal. "
            f"Specify --prefix to create it (e.g. --prefix {project_name[:2].lower()}), "
            "or register it with: bloon project add NAME --prefix XX"
        )

    # Generate default prefix (first 2 chars)
    default_prefix = project_name[:2].lower()
    try:
        default_prefix = normalize_prefix(default_prefix)
    except ValueError:
        default_prefix = "pr"

    # Check if default is available, find alternative if not
    if prefix_exists(conn, default_prefix):
        for i in range(1, 100):
            alt = f"{default_prefix[0]}{i}"
            if not prefix_exists(conn, alt):
                default_prefix = alt
                break

    return click.prompt(
        f"New project '{project_name}'. Choose prefix",
        default=default_prefix,
        type=PROJECT_PREFIX,
    )


def ensure_project_exists(
    conn: sqlite3.Connection,
    project_name: str,
    prefix: str | None = None,
    *,
    allow_prompt: bool = True,
) -> None:
    """Register locally, recovering synced IDs before considering a prompt."""
    use_prefix = resolve_project_prefix(conn, project_name, prefix, allow_prompt=allow_prompt)
    if get_project(conn, project_name):
        return

    # Validate prefix not in use
    if prefix_exists(conn, use_prefix):
        reason = prefix_unavailable_reason(conn, use_prefix)
        console.print(f"[red]Error: {escape(reason or f'Prefix {use_prefix!r} is in use')}[/red]")
        console.print("Specify --prefix with an unused value.")
        sys.exit(1)

    # Create project
    create_project(conn, project_name, use_prefix)
    console.print(f"[dim]Registered project '{project_name}' with prefix '{use_prefix}-'[/dim]")


# =============================================================================
# Session utilities
# =============================================================================


def focus_root(cwd: Path | str | None = None) -> Path:
    """Canonical focus scope, mirrored exactly by ``bloon-focus-lib.sh``.

    The nearest ancestor holding ``project-config.yaml``, else the nearest
    ancestor holding ``.git`` (a directory, or the file a linked worktree
    uses), else the directory itself. A plain filesystem walk, not
    ``git rev-parse``, so the statusline's shell copy needs no subprocess.
    """
    directory = Path(cwd).expanduser().resolve() if cwd is not None else Path.cwd().resolve()
    if not directory.is_dir():
        raise ValueError(f"Not a directory: {directory}")
    git_root: Path | None = None
    for probe in (directory, *directory.parents):
        if (probe / "project-config.yaml").is_file():
            return probe
        if git_root is None and (probe / ".git").exists():
            git_root = probe
    return git_root or directory


def focus_cache_dir() -> Path:
    """Private derived cache directory, shared with the shell hooks."""
    xdg = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "state"
    return base / "bloon" / "focus"


def focus_cache_path(root: Path | str) -> Path:
    digest = hashlib.sha256(f"{machine_name()}\0{root}".encode()).hexdigest()
    return focus_cache_dir() / digest


def write_focus_cache(root: Path | str, task_id: str, title: str) -> None:
    """Atomically replace the two-line cache with restricted permissions."""
    directory = focus_cache_dir()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory.chmod(0o700)
    safe_title = " ".join("".join(c if c.isprintable() else " " for c in title).split())[:80]
    fd, temporary = tempfile.mkstemp(prefix=".focus-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(f"{task_id}\n{safe_title}\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, focus_cache_path(root))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def remove_focus_cache(root: Path | str) -> None:
    focus_cache_path(root).unlink(missing_ok=True)


def refresh_focus_cache(conn: sqlite3.Connection, root: Path | str) -> None:
    """Reflect committed DB focus into the best-effort shell cache."""
    try:
        row = get_focus(conn, root)
        if row and row["title"] is not None:
            write_focus_cache(root, row["task_id"], row["title"])
        else:
            remove_focus_cache(root)
    except OSError as exc:
        print(f"Bloon focus cache update failed: {exc}", file=sys.stderr)


def focused_task_id(conn: sqlite3.Connection, cwd: Path | str | None = None) -> str | None:
    row = get_focus(conn, focus_root(cwd))
    return row["task_id"] if row else None


def set_focus_for_cwd(
    conn: sqlite3.Connection,
    task_id: str,
    cwd: Path | str | None = None,
    *,
    commit: bool = True,
    session_id: str | None = None,
    takeover: bool = False,
) -> dict:
    root = focus_root(cwd)
    task = set_focus(conn, root, task_id, session_id, takeover=takeover)
    if commit:
        conn.commit()
        refresh_focus_cache(conn, root)
    return task


def clear_focus_for_cwd(
    conn: sqlite3.Connection, cwd: Path | str | None = None, *, commit: bool = True
) -> None:
    root = focus_root(cwd)
    clear_focus(conn, root)
    if commit:
        conn.commit()
        refresh_focus_cache(conn, root)


# =============================================================================
# Session state file utilities
# =============================================================================

# fcntl is POSIX-only; guard for Windows compatibility
try:
    import fcntl

    HAS_FCNTL = True
except ImportError:
    HAS_FCNTL = False


def get_session_state_dir() -> Path:
    """Directory that holds ``session-state.json``.

    Resolution order (first match wins):

    1. ``BLOON_STATE_DIR`` used verbatim. This is the explicit override the test
       suite sets so the full run never touches the operator's real state.
    2. ``$XDG_STATE_HOME/bloon`` when ``XDG_STATE_HOME`` is set.
    3. ``~/.bloon`` (historical default).
    """
    override = os.environ.get("BLOON_STATE_DIR")
    if override:
        return Path(override)
    xdg = os.environ.get("XDG_STATE_HOME")
    if xdg:
        return Path(xdg) / "bloon"
    return Path.home() / ".bloon"


def get_session_state_file() -> Path:
    """Get path to the session-state.json file (see :func:`get_session_state_dir`)."""
    return get_session_state_dir() / "session-state.json"


def get_session_state() -> dict | None:
    """Read session state from ~/.bloon/session-state.json."""
    state_file = get_session_state_file()
    if state_file.exists():
        try:
            return json.loads(state_file.read_text())
        except (OSError, json.JSONDecodeError):
            return None
    return None


def _atomic_write_state(state_file: Path, state: dict) -> None:
    """Write state to file atomically using temp file + rename."""
    fd, temp_path = tempfile.mkstemp(
        dir=state_file.parent,
        prefix=".session-state-",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(state, f, indent=2)
        os.replace(temp_path, state_file)
    except Exception:
        # Clean up temp file on error
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


def update_session_state(**updates) -> dict:
    """Update session state file atomically, merging with existing state.

    Uses file locking (POSIX) to prevent concurrent write corruption and
    atomic rename to prevent partial writes. On Windows, uses atomic rename
    only (best-effort concurrent safety).

    Args:
        **updates: Key-value pairs to merge into state

    Returns:
        The updated state dict
    """
    state_file = get_session_state_file()
    state_file.parent.mkdir(parents=True, exist_ok=True)

    def do_update() -> dict:
        """Read, merge, and write state."""
        state = get_session_state() or {}

        for key, value in updates.items():
            if value is None:
                state.pop(key, None)
            elif isinstance(value, dict) and isinstance(state.get(key), dict):
                state[key] = {**state[key], **value}
            else:
                state[key] = value

        _atomic_write_state(state_file, state)
        return state

    if HAS_FCNTL:
        # POSIX: use file locking for concurrent safety
        lock_file = state_file.parent / "session-state.lock"
        with open(lock_file, "w") as lock:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                return do_update()
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
    else:
        # Windows/fallback: atomic write only (no locking)
        return do_update()


def clear_session_state() -> None:
    """Clear the session state file."""
    state_file = get_session_state_file()
    if state_file.exists():
        state_file.unlink()


# =============================================================================
# External integrations
# =============================================================================


def fetch_linear_issue(identifier: str) -> dict:
    """Fetch a Linear issue using the linearis CLI.

    Returns a dict with issue data or error information.
    """
    try:
        result = subprocess.run(
            ["linearis", "issues", "read", identifier],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode == 0:
            return json.loads(result.stdout)
        else:
            return {
                "error": result.stderr.strip() or f"linearis exited with code {result.returncode}"
            }
    except subprocess.TimeoutExpired:
        return {"error": "linearis command timed out"}
    except FileNotFoundError:
        return {"error": "linearis CLI not found"}
    except json.JSONDecodeError as e:
        return {"error": f"Failed to parse linearis output: {e}"}
    except Exception as e:
        return {"error": str(e)}


# =============================================================================
# Error logging
# =============================================================================

MAX_LOG_ENTRIES = 1000
_SENSITIVE_FLAGS = {"--token", "--api-key", "--key", "--password", "--secret"}


def redact_command(command: str) -> str:
    """Redact values for known-sensitive flags in a command string."""
    parts = command.split()
    redacted = []
    skip_next = False
    for part in parts:
        if skip_next:
            redacted.append("[REDACTED]")
            skip_next = False
        elif part.lower() in _SENSITIVE_FLAGS:
            redacted.append(part)
            skip_next = True
        elif "=" in part:
            flag, _, _ = part.partition("=")
            if flag.lower() in _SENSITIVE_FLAGS:
                redacted.append(f"{flag}=[REDACTED]")
            else:
                redacted.append(part)
        else:
            redacted.append(part)
    return " ".join(redacted)


def get_log_path() -> Path:
    """Get error log file path.

    Respects BLOON_LOG_PATH environment variable for test isolation.
    Default: ~/.local/share/bloon/errors.log (same dir as the database).
    """
    env_path = os.environ.get("BLOON_LOG_PATH")
    if env_path:
        return Path(env_path)

    # Use same parent directory as the database
    db_path = get_db_path()
    return db_path.parent / "errors.log"


def log_error(
    command: str,
    error_message: str,
    exit_code: int = 1,
    extra: dict | None = None,
    exception_type: str | None = None,
) -> None:
    """Append an error entry to the JSON Lines log file.

    Each entry is a single JSON object on its own line with:
    - timestamp (ISO 8601)
    - command attempted (sensitive flags redacted)
    - error message
    - exit code
    - exception_type (optional, e.g. "UsageError")
    - optional extra context

    The log file is capped at MAX_LOG_ENTRIES (1000). When the cap is
    exceeded, the oldest entries are trimmed.
    """
    log_path = get_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)

    entry = {
        "timestamp": datetime.now().isoformat(),
        "command": redact_command(command),
        "error": error_message[:2000],  # Cap error length
        "exit_code": exit_code,
    }
    if exception_type:
        entry["exception_type"] = exception_type
    if extra:
        entry["extra"] = extra

    # Append the new entry with restricted permissions
    try:
        is_new = not log_path.exists()
        with open(log_path, "a") as f:
            f.write(json.dumps(entry) + "\n")
        if is_new:
            log_path.chmod(0o600)
    except OSError:
        return  # Silently fail if we cannot write logs

    # Enforce rotation cap
    try:
        _rotate_log(log_path)
    except OSError:
        pass


def _rotate_log(log_path: Path) -> None:
    """Trim log file to MAX_LOG_ENTRIES if it exceeds the cap."""
    try:
        with open(log_path) as f:
            lines = f.readlines()
    except OSError:
        return

    if len(lines) <= MAX_LOG_ENTRIES:
        return

    # Keep only the most recent entries
    trimmed = lines[-MAX_LOG_ENTRIES:]
    with open(log_path, "w") as f:
        f.writelines(trimmed)


def read_log_entries(limit: int | None = None) -> list[dict]:
    """Read log entries from the error log file.

    Args:
        limit: If set, return only the last N entries.

    Returns:
        List of log entry dicts, ordered oldest to newest.
    """
    log_path = get_log_path()
    if not log_path.exists():
        return []

    entries = []
    try:
        with open(log_path) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []

    if limit is not None:
        entries = entries[-limit:]

    return entries


def clear_log() -> bool:
    """Clear the error log file.

    Returns True if the file was cleared, False if it didn't exist.
    """
    log_path = get_log_path()
    if log_path.exists():
        log_path.write_text("")
        return True
    return False


# =============================================================================
# File reference utilities (@path support)
# =============================================================================


def resolve_file_reference(value: str | None) -> str | None:
    """Resolve @path file references in option values.

    If value starts with @, read the file at that path and return its contents.
    Otherwise return value as-is. Used by CLI options that accept long text
    (--desc, --done-when, --note) to sidestep shell quoting issues.

    Examples:
        resolve_file_reference("@/tmp/desc.md")  -> contents of /tmp/desc.md
        resolve_file_reference("inline text")     -> "inline text"
        resolve_file_reference(None)              -> None
    """
    if value is None or not value.startswith("@"):
        return value

    path = value[1:]
    if not path:
        raise click.BadParameter("@ requires a file path (e.g. @/tmp/desc.md)")

    path_obj = Path(path).expanduser()
    if not path_obj.exists():
        raise click.BadParameter(f"File not found: {path}")

    try:
        return path_obj.read_text().strip()
    except (PermissionError, OSError) as e:
        raise click.BadParameter(f"Cannot read {path}: {e}")


def _check_shell_quoting(value: str | None, param_name: str) -> None:
    """Warn if value looks like it was mangled by shell quoting.

    When shell quoting breaks, the value often starts with $(, <<, or `
    because the shell didn't expand the subshell/heredoc properly.
    """
    if value is None:
        return
    if value.startswith("$(") or value.startswith("<<") or value.startswith("`"):
        click.echo(
            f"Tip: Use @path to pass {param_name} from a file, "
            f"e.g. --{param_name} @/tmp/content.md",
            err=True,
        )


def file_reference_callback(ctx, param, value):
    """Click callback: resolve @path file references and warn on quoting issues."""
    if value is None:
        return None
    _check_shell_quoting(value, param.name.replace("_", "-"))
    return resolve_file_reference(value)


# =============================================================================
# Exports
# =============================================================================

__all__ = [
    # Console
    "console",
    "error_console",
    "fail",
    # Click types
    "PriorityType",
    "TaskIdType",
    "PRIORITY",
    "PROJECT_PREFIX",
    "TASK_ID",
    # Database
    "get_db",
    # Date utilities
    "parse_date",
    "parse_due_within",
    "format_date",
    "format_duration",
    # Task utilities
    "parse_ref",
    "get_all_descendants",
    "task_to_dict",
    "format_size",
    "format_tasks_markdown",
    "format_tasks_csv",
    # Git utilities
    "get_git_context",
    # Project utilities
    "ensure_project_exists",
    "resolve_project_prefix",
    # Session utilities
    "detect_session_info",
    "focus_root",
    "focus_cache_path",
    "focused_task_id",
    "set_focus_for_cwd",
    "clear_focus_for_cwd",
    "refresh_focus_cache",
    # Session state file
    "get_session_state_dir",
    "get_session_state_file",
    "get_session_state",
    "update_session_state",
    "clear_session_state",
    # External integrations
    "fetch_linear_issue",
    # Error logging
    "get_log_path",
    "log_error",
    "read_log_entries",
    "clear_log",
    "MAX_LOG_ENTRIES",
    # File reference utilities
    "resolve_file_reference",
    "file_reference_callback",
]
