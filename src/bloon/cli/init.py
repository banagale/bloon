"""Initialize work alignment for current project."""

import json
from pathlib import Path
from typing import Optional

import click

from bloon.cli.main import main
from bloon.cli.common import console
from bloon.config import (
    find_project_config,
    load_project_config,
    get_project_settings,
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
    if not json_output:
        console.print(f"[cyan]Project:[/cyan] {project_name} (bloon-native)")
        console.print("\nBloon-only initialization will be implemented in next step.")

    return {
        "ok": True,
        "project_type": "bloon_only",
        "project": project_name,
        "action": "not_implemented_yet"
    }
