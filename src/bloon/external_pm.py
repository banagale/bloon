"""External Project Management adapter for bloon.

This module provides an abstraction layer for external PM systems (Linear, GitHub Issues, etc.)
enabling bloon to:
- Auto-sync assigned issues to shadow tasks
- Detect duplicate shadows
- Check for stale shadows (external done, bloon open)

The adapter delegates actual PM operations to skills, keeping bloon generic.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlite3 import Connection


class ExternalPMError(Exception):
    """Error from external PM adapter operations."""

    def __init__(self, message: str, error_type: str = "unknown"):
        super().__init__(message)
        self.error_type = error_type  # "cli_not_found", "timeout", "parse_error", "api_error"


@dataclass
class FetchResult:
    """Result of fetching issues from external PM.

    Distinguishes between "no issues found" and "failed to query".
    """

    issues: list[ExternalIssue] = field(default_factory=list)
    error: str | None = None
    error_type: str | None = None  # "cli_not_found", "timeout", "parse_error", "api_error"

    @property
    def success(self) -> bool:
        return self.error is None


@dataclass
class ExternalIssue:
    """Represents an issue from an external PM system."""

    id: str  # e.g., "PROJ-9007" or "owner/repo#123"
    title: str
    status: str  # normalized: "todo", "in_progress", "done"
    parent_id: str | None = None
    url: str | None = None
    priority: int | None = None
    raw: dict | None = None  # Original data from PM system


@dataclass
class ExternalPMConfig:
    """Configuration for an external PM integration."""

    pm_type: str  # "linear" or "github"
    team: str | None = None  # Linear team prefix (e.g., "PROJ")
    repo: str | None = None  # GitHub repo (e.g., "owner/repo")
    skill: str | None = None  # Skill to invoke for operations
    user_id: str | None = None  # User ID in the external system


def get_external_pm_config(project_settings: dict) -> ExternalPMConfig | None:
    """Extract external PM config from project settings.

    Args:
        project_settings: Dict from get_project_settings()

    Returns:
        ExternalPMConfig if external PM configured, None otherwise
    """
    task_config = project_settings.get("task", {})
    external = task_config.get("external", {})

    if not external:
        return None

    # Check for Linear config
    if "linear" in external:
        linear = external["linear"]
        return ExternalPMConfig(
            pm_type="linear",
            team=linear.get("team"),
            skill=linear.get("skill"),
            user_id=linear.get("user_id"),
        )

    # Check for GitHub config
    if "github" in external:
        github = external["github"]
        return ExternalPMConfig(
            pm_type="github",
            repo=github.get("repo"),
            skill=github.get("skill"),
            user_id=github.get("user_id"),
        )

    return None


def normalize_status(status: str, pm_type: str) -> str:
    """Normalize external PM status to bloon status.

    Args:
        status: Status string from external PM
        pm_type: "linear" or "github"

    Returns:
        Normalized status: "todo", "in_progress", or "done"
    """
    status_lower = status.lower().replace(" ", "_")

    # Linear status normalization
    if pm_type == "linear":
        if status_lower in ("backlog", "todo", "triage"):
            return "todo"
        if status_lower in ("in_progress", "in_review", "in_qa", "ready_for_qa"):
            return "in_progress"
        if status_lower in ("done", "released", "canceled", "cancelled", "duplicate"):
            return "done"

    # GitHub status normalization
    if pm_type == "github":
        if status_lower == "open":
            return "todo"  # Could also be in_progress, depends on labels
        if status_lower == "closed":
            return "done"

    # Default fallback
    if "progress" in status_lower:
        return "in_progress"
    if "done" in status_lower or "closed" in status_lower or "complete" in status_lower:
        return "done"

    return "todo"


def fetch_assigned_issues_linear(
    team: str, user_id: str | None = None, status_filter: str | None = "In Progress"
) -> FetchResult:
    """Fetch assigned Linear issues using linearis CLI.

    Args:
        team: Linear team prefix (e.g., "PROJ")
        user_id: User ID to filter by assignee (optional)
        status_filter: Status to filter by (e.g., "In Progress", "Todo")

    Returns:
        FetchResult with issues list or error info
    """
    cmd = ["linearis", "issues", "search", ""]
    cmd.extend(["--team", team])

    if user_id:
        cmd.extend(["--assignee", user_id])
    if status_filter:
        cmd.extend(["--status", status_filter])

    cmd.extend(["--limit", "50"])

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if result.returncode != 0:
            return FetchResult(
                error=f"linearis returned exit code {result.returncode}: {result.stderr[:200]}",
                error_type="api_error",
            )

        issues_data = json.loads(result.stdout)
        issues = []

        for item in issues_data:
            parent = item.get("parent")
            parent_id = parent.get("identifier") if parent else None
            state_name = item.get("state", {}).get("name", "")
            issues.append(
                ExternalIssue(
                    id=item.get("identifier", ""),
                    title=item.get("title", ""),
                    status=normalize_status(state_name, "linear"),
                    parent_id=parent_id,
                    url=item.get("url"),
                    priority=item.get("priority"),
                    raw=item,
                )
            )

        return FetchResult(issues=issues)

    except FileNotFoundError:
        return FetchResult(
            error="linearis CLI not found. Install with: npm install -g linearis",
            error_type="cli_not_found",
        )
    except subprocess.TimeoutExpired:
        return FetchResult(
            error="linearis command timed out after 60s",
            error_type="timeout",
        )
    except json.JSONDecodeError as e:
        return FetchResult(
            error=f"Failed to parse linearis output: {e}",
            error_type="parse_error",
        )


def fetch_assigned_issues(
    config: ExternalPMConfig, status_filter: str | None = "in_progress"
) -> FetchResult:
    """Fetch assigned issues from external PM.

    Args:
        config: External PM configuration
        status_filter: Filter by status ("todo", "in_progress", "done", or None for all)

    Returns:
        FetchResult with issues list or error info
    """
    if config.pm_type == "linear":
        # Map bloon status to Linear status
        linear_status = None
        if status_filter == "in_progress":
            linear_status = "In Progress"
        elif status_filter == "todo":
            linear_status = "Todo"
        elif status_filter == "done":
            linear_status = "Done"

        return fetch_assigned_issues_linear(
            team=config.team or "",
            user_id=config.user_id,
            status_filter=linear_status,
        )

    # TODO: Add GitHub support
    # if config.pm_type == "github":
    #     return fetch_assigned_issues_github(...)

    return FetchResult(error=f"Unsupported PM type: {config.pm_type}", error_type="unsupported")


def find_shadow_for_external_id(conn: Connection, external_id: str, pm_type: str) -> str | None:
    """Find existing shadow task for an external issue.

    Args:
        conn: Database connection
        external_id: External issue ID (e.g., "PROJ-9007")
        pm_type: "linear" or "github"

    Returns:
        Task ID if shadow exists, None otherwise
    """
    cursor = conn.execute(
        """
        SELECT task_id FROM task_refs
        WHERE ref_type = ? AND ref_value = ?
        """,
        (pm_type, external_id),
    )
    row = cursor.fetchone()
    return row[0] if row else None


def search_shadows_by_external_id(
    conn: Connection, search_term: str, pm_type: str | None = None
) -> list[tuple[str, str, str]]:
    """Search for shadows matching an external ID pattern.

    Supports partial matching - searching for "9010" will find "PROJ-9010".

    Args:
        conn: Database connection
        search_term: External ID or partial match (e.g., "PROJ-9010" or "9010")
        pm_type: Optional filter to "linear" or "github" refs

    Returns:
        List of (task_id, ref_type, ref_value) tuples
    """
    if pm_type:
        cursor = conn.execute(
            """
            SELECT task_id, ref_type, ref_value FROM task_refs
            WHERE ref_type = ? AND ref_value LIKE ?
            ORDER BY ref_value
            """,
            (pm_type, f"%{search_term}%"),
        )
    else:
        # Search across linear and github refs
        cursor = conn.execute(
            """
            SELECT task_id, ref_type, ref_value FROM task_refs
            WHERE ref_type IN ('linear', 'github') AND ref_value LIKE ?
            ORDER BY ref_type, ref_value
            """,
            (f"%{search_term}%",),
        )
    return cursor.fetchall()


@dataclass
class StaleCheckResult:
    """Result of stale shadow detection.

    Distinguishes between "no stale shadows" and "failed to check".
    """

    # Each tuple: (task_id, external_id, external_status)
    stale: list[tuple[str, str, str]] = field(default_factory=list)
    checked_count: int = 0
    skipped_count: int = 0  # Shadows not checked due to cap
    error: str | None = None
    error_type: str | None = None

    @property
    def success(self) -> bool:
        return self.error is None


# Maximum shadows to check per stale detection run (bounds latency)
STALE_CHECK_CAP = 20

# Total time budget for stale check pass (seconds) - bounds wall-clock time
STALE_CHECK_BUDGET_SECONDS = 30

# Per-issue timeout for status checks (seconds) - shorter than bulk fetches
STALE_STATUS_TIMEOUT_SECONDS = 5


def find_stale_shadows(
    conn: Connection, config: ExternalPMConfig, project: str | None = None
) -> StaleCheckResult:
    """Find shadows where external issue is done but shadow is still open.

    Args:
        conn: Database connection
        config: External PM configuration
        project: Project to scope check to (required for bounded operation)

    Returns:
        StaleCheckResult with stale shadows or error info

    Note:
        To bound latency, only checks up to STALE_CHECK_CAP shadows per run.
        If more exist, skipped_count indicates how many were not checked.
    """
    # Build query with optional project filter
    query = """
        SELECT tr.task_id, tr.ref_value, t.status
        FROM task_refs tr
        JOIN tasks t ON tr.task_id = t.id
        WHERE tr.ref_type = ?
        AND t.status NOT IN ('done', 'archived')
    """
    params: list = [config.pm_type]

    if project:
        query += " AND t.project = ?"
        params.append(project)

    cursor = conn.execute(query, params)
    shadows = cursor.fetchall()

    import time

    total_count = len(shadows)
    shadows_to_check = shadows[:STALE_CHECK_CAP]
    skipped = max(0, total_count - STALE_CHECK_CAP)

    stale = []
    checked = 0
    first_error = None
    first_error_type = None
    budget_exceeded = False
    start_time = time.monotonic()

    # Check each shadow against external status (with time budget)
    for task_id, external_id, bloon_status in shadows_to_check:
        # Check time budget before each request
        elapsed = time.monotonic() - start_time
        if elapsed >= STALE_CHECK_BUDGET_SECONDS:
            budget_exceeded = True
            skipped += len(shadows_to_check) - checked
            break

        external_status = get_external_issue_status(config, external_id)
        checked += 1

        if external_status is None:
            # Record first error but continue checking others
            if first_error is None:
                first_error = f"Failed to fetch status for {external_id}"
                first_error_type = "status_fetch_failed"
            continue

        if external_status == "done":
            stale.append((task_id, external_id, external_status))

    # Note if budget was exceeded in error
    if budget_exceeded and first_error is None:
        first_error = f"Time budget exceeded after {checked} checks"
        first_error_type = "budget_exceeded"

    return StaleCheckResult(
        stale=stale,
        checked_count=checked,
        skipped_count=skipped,
        error=first_error,
        error_type=first_error_type,
    )


def get_external_issue_status(config: ExternalPMConfig, external_id: str) -> str | None:
    """Get current status of an external issue.

    Args:
        config: External PM configuration
        external_id: External issue ID

    Returns:
        Normalized status or None if not found

    Note:
        Uses STALE_STATUS_TIMEOUT_SECONDS (5s) for bounded latency.
    """
    if config.pm_type == "linear":
        try:
            result = subprocess.run(
                ["linearis", "issues", "read", external_id],
                capture_output=True,
                text=True,
                timeout=STALE_STATUS_TIMEOUT_SECONDS,
            )
            if result.returncode == 0:
                data = json.loads(result.stdout)
                status_name = data.get("state", {}).get("name", "")
                return normalize_status(status_name, "linear")
        except (subprocess.TimeoutExpired, FileNotFoundError, json.JSONDecodeError):
            pass

    return None


@dataclass
class UnshadowedResult:
    """Result of finding unshadowed issues.

    Distinguishes between "no unshadowed issues" and "failed to query".
    """

    issues: list[ExternalIssue] = field(default_factory=list)
    error: str | None = None
    error_type: str | None = None

    @property
    def success(self) -> bool:
        return self.error is None


def get_unshadowed_issues(
    conn: Connection, config: ExternalPMConfig, status_filter: str | None = "in_progress"
) -> UnshadowedResult:
    """Get assigned issues that don't have shadows yet.

    Args:
        conn: Database connection
        config: External PM configuration
        status_filter: Filter by status

    Returns:
        UnshadowedResult with issues list or error info
    """
    fetch_result = fetch_assigned_issues(config, status_filter)

    if not fetch_result.success:
        return UnshadowedResult(error=fetch_result.error, error_type=fetch_result.error_type)

    unshadowed = []
    for issue in fetch_result.issues:
        existing = find_shadow_for_external_id(conn, issue.id, config.pm_type)
        if not existing:
            unshadowed.append(issue)

    return UnshadowedResult(issues=unshadowed)
