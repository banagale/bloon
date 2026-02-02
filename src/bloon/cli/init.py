"""Initialize work alignment for current project."""

import json
import sqlite3
from pathlib import Path
from typing import Optional

import click

from bloon.cli.main import main
from bloon.cli.common import console, get_db, get_git_context, set_current_task
from bloon.config import (
    find_project_config,
    get_project_settings,
    get_task_autofocus,
    load_project_config,
)
from bloon.external_pm import get_external_pm_config


@main.command()
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("--yes", is_flag=True, help="Skip confirmation prompts")
@click.option("--no-focus", is_flag=True, help="Don't auto-set focus")
@click.option("--status", default="in_progress", help="Filter external issues by status")
def init(json_output: bool, yes: bool, no_focus: bool, status: str):
    """Initialize work alignment for current project.

    Auto-detects project type and performs appropriate initialization:
    - New project: Guide through project-config.yaml creation
    - External PM: Sync with Linear/GitHub to create shadows
    - Bloon-only: Analyze tasks and suggest focus
    """
    try:
        result = _init_impl(json_output, yes, no_focus, status)
        if json_output:
            click.echo(json.dumps(result, indent=2))
        return 0 if result.get("ok", True) else 1
    except Exception as e:
        if json_output:
            click.echo(json.dumps({"ok": False, "error": str(e)}))
        else:
            console.print(f"[red]Error:[/red] {e}")
        return 1


def _init_impl(json_output: bool, yes: bool, no_focus: bool, status: str) -> dict:
    """Core implementation logic."""
    # Detect project type
    config_path = find_project_config(Path.cwd())

    if config_path is None:
        return _handle_new_project(json_output, yes)

    # Load existing project config
    project_config = load_project_config(config_path)
    project_name = project_config.get("repo")

    if not project_name:
        # Config exists but no repo name - treat as invalid
        if not json_output:
            console.print("[yellow]project-config.yaml exists but has no 'repo' field[/yellow]")
        return _handle_new_project(json_output, yes)

    # Check for external PM configuration
    # Need to get full project settings to check external PM
    project_settings = get_project_settings(project_name)
    pm_config = get_external_pm_config(project_settings)

    if pm_config:
        return _handle_external_pm_project(
            project_name, pm_config, json_output, yes, no_focus, status
        )
    else:
        return _handle_bloon_only_project(
            project_name, json_output, yes, no_focus
        )


def _handle_new_project(json_output: bool, yes: bool) -> dict:
    """Handle new/unconfigured project."""
    if not json_output:
        console.print("[yellow]No project configuration found.[/yellow]")
        console.print("\nNew project initialization will be implemented in next step.")

    return {
        "ok": True,
        "project_type": "new",
        "action": "not_implemented_yet"
    }


def _handle_external_pm_project(
    project_name: str,
    pm_config,
    json_output: bool,
    yes: bool,
    no_focus: bool,
    status: str
) -> dict:
    """Handle project with external PM integration."""
    if not json_output:
        pm_type = pm_config.pm_type
        console.print(f"[cyan]Project:[/cyan] {project_name} ({pm_type})")
        console.print("\nExternal PM sync will be implemented in next step.")

    return {
        "ok": True,
        "project_type": "external_pm",
        "pm_type": pm_config.pm_type,
        "project": project_name,
        "action": "not_implemented_yet"
    }


def _handle_bloon_only_project(
    project_name: str,
    json_output: bool,
    yes: bool,
    no_focus: bool
) -> dict:
    """Handle bloon-only project (no external PM)."""
    conn = get_db()

    # Get git context
    git_info = get_git_context() or {}

    # Get task statistics by priority
    task_stats = _get_task_statistics(conn, project_name)

    # Get suggested focus task
    focus_task = _select_focus_task(conn, project_name)

    # Determine if we should auto-set focus
    project_settings = get_project_settings(project_name)
    autofocus_enabled = get_task_autofocus(project_settings)
    should_focus = focus_task and not no_focus and autofocus_enabled

    # Set focus if appropriate
    focus_info = None
    if should_focus:
        set_current_task(focus_task["id"])
        reason = (
            "highest_priority_in_progress"
            if focus_task["status"] == "in_progress"
            else "highest_priority_open"
        )
        focus_info = {
            "task_id": focus_task["id"],
            "title": focus_task["title"],
            "reason": reason
        }

    # Build result
    result = {
        "ok": True,
        "project_type": "bloon_only",
        "project": project_name,
        "git": git_info if git_info else None,
        "open_tasks": task_stats,
        "focus": focus_info
    }

    # Display human-readable output
    if not json_output:
        _display_bloon_only_output(
            project_name, git_info, task_stats, focus_task, should_focus
        )

    return result


def _get_task_statistics(conn, project: str) -> dict:
    """Get task counts by priority."""
    stats = {"p0": 0, "p1": 0, "p2": 0, "p3": 0, "total": 0}

    cursor = conn.execute(
        """
        SELECT priority, COUNT(*) as count
        FROM tasks
        WHERE project = ? AND status IN ('open', 'in_progress')
        GROUP BY priority
        """,
        (project,)
    )

    for row in cursor:
        priority = row[0]
        count = row[1]
        if 0 <= priority <= 3:
            stats[f"p{priority}"] = count
        stats["total"] += count

    return stats


def _select_focus_task(conn, project: str) -> Optional[dict]:
    """Select highest priority task for focus.

    Priority order:
    1. In-progress tasks (P0 > P1 > P2 > P3)
    2. Open tasks (P0 > P1 > P2 > P3)
    """
    for status in ["in_progress", "open"]:
        for priority in range(4):
            cursor = conn.execute(
                """
                SELECT id, title, priority, status
                FROM tasks
                WHERE project = ? AND status = ? AND priority = ?
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (project, status, priority)
            )
            row = cursor.fetchone()
            if row:
                return {
                    "id": row[0],
                    "title": row[1],
                    "priority": row[2],
                    "status": row[3]
                }

    return None


def _display_bloon_only_output(
    project_name: str,
    git_info: dict,
    stats: dict,
    focus_task: Optional[dict],
    focused: bool
):
    """Display human-readable output for bloon-only projects."""
    console.print(f"[cyan]Project:[/cyan] {project_name} (bloon-native)")
    console.print()

    # Git context
    if git_info.get("branch"):
        console.print(f"  Git branch: {git_info['branch']}")

    # Task statistics
    if stats["total"] > 0:
        parts = []
        for priority in range(4):
            count = stats[f"p{priority}"]
            if count > 0:
                parts.append(f"{count} P{priority}")

        console.print(f"  Open tasks: {stats['total']} ({', '.join(parts)})")
    else:
        console.print("  [yellow]No open tasks[/yellow]")

    console.print()

    # Focus suggestion
    if focus_task:
        status_display = (
            "[yellow]in progress[/yellow]"
            if focus_task["status"] == "in_progress"
            else "[blue]open[/blue]"
        )
        console.print("Suggested focus:")
        console.print(
            f"  {focus_task['id']} (P{focus_task['priority']}): "
            f"{focus_task['title']} [{status_display}]"
        )
        console.print()

        if focused:
            console.print(f"[green]Focus set to:[/green] {focus_task['id']}")
        else:
            console.print(f"Run [cyan]bloon focus {focus_task['id']}[/cyan] to set focus")
