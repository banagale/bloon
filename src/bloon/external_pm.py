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
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlite3 import Connection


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
) -> list[ExternalIssue]:
    """Fetch assigned Linear issues using linearis CLI.

    Args:
        team: Linear team prefix (e.g., "PROJ")
        user_id: User ID to filter by assignee (optional)
        status_filter: Status to filter by (e.g., "In Progress", "Todo")

    Returns:
        List of ExternalIssue objects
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
            return []

        issues_data = json.loads(result.stdout)
        issues = []

        for item in issues_data:
            issues.append(
                ExternalIssue(
                    id=item.get("identifier", ""),
                    title=item.get("title", ""),
                    status=normalize_status(item.get("state", {}).get("name", ""), "linear"),
                    parent_id=item.get("parent", {}).get("identifier") if item.get("parent") else None,
                    url=item.get("url"),
                    priority=item.get("priority"),
                    raw=item,
                )
            )

        return issues

    except (subprocess.TimeoutExpired, FileNotFoundError, json.JSONDecodeError):
        return []


def fetch_assigned_issues(config: ExternalPMConfig, status_filter: str | None = "in_progress") -> list[ExternalIssue]:
    """Fetch assigned issues from external PM.

    Args:
        config: External PM configuration
        status_filter: Filter by status ("todo", "in_progress", "done", or None for all)

    Returns:
        List of ExternalIssue objects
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

    return []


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


def find_stale_shadows(conn: Connection, config: ExternalPMConfig) -> list[tuple[str, str, str]]:
    """Find shadows where external issue is done but shadow is still open.

    Args:
        conn: Database connection
        config: External PM configuration

    Returns:
        List of (task_id, external_id, external_status) tuples
    """
    # Get all shadows for this PM type
    cursor = conn.execute(
        """
        SELECT tr.task_id, tr.ref_value, t.status
        FROM task_refs tr
        JOIN tasks t ON tr.task_id = t.id
        WHERE tr.ref_type = ?
        AND t.status NOT IN ('done', 'archived')
        """,
        (config.pm_type,),
    )

    shadows = cursor.fetchall()
    stale = []

    # Check each shadow against external status
    for task_id, external_id, bloon_status in shadows:
        external_status = get_external_issue_status(config, external_id)
        if external_status == "done":
            stale.append((task_id, external_id, external_status))

    return stale


def get_external_issue_status(config: ExternalPMConfig, external_id: str) -> str | None:
    """Get current status of an external issue.

    Args:
        config: External PM configuration
        external_id: External issue ID

    Returns:
        Normalized status or None if not found
    """
    if config.pm_type == "linear":
        try:
            result = subprocess.run(
                ["linearis", "issues", "read", external_id],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if result.returncode == 0:
                data = json.loads(result.stdout)
                status_name = data.get("state", {}).get("name", "")
                return normalize_status(status_name, "linear")
        except (subprocess.TimeoutExpired, FileNotFoundError, json.JSONDecodeError):
            pass

    return None


def get_unshadowed_issues(
    conn: Connection, config: ExternalPMConfig, status_filter: str | None = "in_progress"
) -> list[ExternalIssue]:
    """Get assigned issues that don't have shadows yet.

    Args:
        conn: Database connection
        config: External PM configuration
        status_filter: Filter by status

    Returns:
        List of ExternalIssue objects without shadows
    """
    assigned = fetch_assigned_issues(config, status_filter)
    unshadowed = []

    for issue in assigned:
        existing = find_shadow_for_external_id(conn, issue.id, config.pm_type)
        if not existing:
            unshadowed.append(issue)

    return unshadowed
