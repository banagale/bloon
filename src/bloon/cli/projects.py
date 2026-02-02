"""Bloon CLI project management commands."""

import json
import sys
from pathlib import Path

import click
from rich.table import Table

from bloon.cli.common import console, get_db
from bloon.cli.main import main
from bloon.config import get_project_settings
from bloon.db import (
    create_project,
    get_distinct_projects_from_tasks,
    get_project,
    list_projects,
    list_tasks,
    prefix_exists,
    set_project_next_seq,
    update_project_path,
    update_task_id,
)


def check_hooks_installed(project_path: str | None) -> str:
    """Check if hooks are installed for a project.

    Returns:
        "installed" if hooks directory exists with hook files
        "not_installed" if hooks directory doesn't exist or is empty
        "no_path" if project path is not set
    """
    if not project_path:
        return "no_path"

    hooks_dir = Path(project_path) / ".claude" / "hooks"
    if not hooks_dir.exists():
        return "not_installed"

    # Check if directory has any .sh files (hook scripts)
    hook_files = list(hooks_dir.glob("*.sh"))
    if hook_files:
        return "installed"

    return "not_installed"


# =============================================================================
# Project Commands
# =============================================================================


@main.group()
def project():
    """Manage projects."""
    pass


@project.command("add")
@click.argument("name")
@click.option("--prefix", help="Project prefix for task IDs (default: first 2 chars)")
def project_add(name, prefix):
    """Register a new project with a prefix for task IDs.

    The prefix is used to generate memorable task IDs like pd-1, bl-2.
    Each project must have a unique prefix.
    """
    conn = get_db()
    cwd = str(Path.cwd())

    # Check if current directory is already registered as a project
    for p in list_projects(conn):
        if p.get("path") and str(Path(p["path"]).resolve()) == str(Path(cwd).resolve()):
            console.print(
                f"[yellow]This directory is already registered as project "
                f"'{p['name']}' with prefix '{p['prefix']}'.[/yellow]"
            )
            # Only suggest hooks install if not already installed
            hooks_dir = Path(cwd) / ".claude" / "hooks"
            if not hooks_dir.exists() or not any(hooks_dir.iterdir()):
                console.print("Run [cyan]bloon hooks install[/cyan] to set up hooks.")
            return

    # Check if project already exists
    existing = get_project(conn, name)
    if existing:
        console.print(
            f"[yellow]Project '{name}' already exists with prefix '{existing['prefix']}'[/yellow]"
        )
        return

    # Generate default prefix (first 2 chars)
    default_prefix = name[:2].lower()

    # If prefix not provided, prompt for it
    if not prefix:
        # Check if default is available
        if prefix_exists(conn, default_prefix):
            # Find an available alternative
            for i in range(1, 100):
                alt = f"{default_prefix[0]}{i}"
                if not prefix_exists(conn, alt):
                    default_prefix = alt
                    break

        prefix = click.prompt("Project prefix", default=default_prefix)

    prefix = prefix.lower()

    # Validate prefix not in use
    if prefix_exists(conn, prefix):
        existing_proj = None
        existing_path = None
        for p in list_projects(conn):
            if p["prefix"] == prefix:
                existing_proj = p["name"]
                existing_path = p.get("path")
                break

        # Check if the existing project might be the same as current directory
        if existing_path and str(Path(existing_path).resolve()) == str(Path(cwd).resolve()):
            console.print(
                f"[yellow]This directory is already registered as project "
                f"'{existing_proj}' with prefix '{prefix}'.[/yellow]"
            )
            # Only suggest hooks install if not already installed
            hooks_dir = Path(cwd) / ".claude" / "hooks"
            if not hooks_dir.exists() or not any(hooks_dir.iterdir()):
                console.print("Run [cyan]bloon hooks install[/cyan] to set up hooks.")
            return

        # Show helpful error with path context
        console.print(
            f"[red]Error: Prefix '{prefix}' already used by project '{existing_proj}'[/red]"
        )
        if existing_path:
            console.print(f"  Path: {existing_path}")
        else:
            console.print(
                f"  [dim](no path set - use "
                f"'bloon project set-path {existing_proj} <path>')[/dim]"
            )
        sys.exit(1)

    # Create project
    create_project(conn, name, prefix)
    console.print(f"Created project [green]{name}[/green] with prefix [cyan]{prefix}-[/cyan]")


@project.command("list")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def project_list(json_output):
    """List all registered projects."""
    conn = get_db()

    projects = list_projects(conn)

    if json_output:
        # Enhance with project settings including linear config and hooks status
        enhanced_projects = []
        for proj in projects:
            proj_data = dict(proj)
            settings = get_project_settings(proj["name"])
            # Include external config (e.g., linear team mapping) if present
            if settings.get("task", {}).get("external"):
                proj_data["external"] = settings["task"]["external"]
            # Include hooks installation status
            proj_data["hooks_installed"] = check_hooks_installed(proj.get("path"))
            enhanced_projects.append(proj_data)
        click.echo(json.dumps(enhanced_projects, indent=2))
        return

    if not projects:
        console.print("[dim]No projects registered[/dim]")
        console.print("Use 'bloon project add <name>' to register a project")
        return

    # Check if any projects have paths set
    any_paths = any(proj.get("path") for proj in projects)

    # Get task counts per project
    table = Table(show_header=True)
    table.add_column("Project", style="cyan")
    table.add_column("Prefix", style="green")
    table.add_column("Next ID")
    table.add_column("Tasks", justify="right")
    table.add_column("Hooks", justify="center")
    if any_paths:
        table.add_column("Path", style="dim")

    for proj in projects:
        # Count tasks for this project
        tasks = list_tasks(conn, project=proj["name"], include_done=True, include_archived=True)
        task_count = len(tasks)

        # Check hooks status
        hooks_status = check_hooks_installed(proj.get("path"))
        if hooks_status == "installed":
            hooks_display = "[green]\u2713[/green]"
        elif hooks_status == "no_path":
            hooks_display = "[dim]?[/dim]"
        else:
            hooks_display = "[dim]-[/dim]"

        row = [
            proj["name"],
            f"{proj['prefix']}-",
            f"{proj['prefix']}-{proj['next_seq']}",
            str(task_count),
            hooks_display,
        ]
        if any_paths:
            path = proj.get("path") or ""
            # Shorten home directory for display
            if path.startswith(str(Path.home())):
                path = "~" + path[len(str(Path.home())):]
            row.append(path)

        table.add_row(*row)

    console.print(table)


@project.command("set-path")
@click.argument("name")
@click.argument("path", type=click.Path(exists=True, file_okay=False, resolve_path=True))
def project_set_path(name, path):
    """Set the filesystem path for a project.

    PATH must be an existing directory. The command will also check for
    project-config.yaml in the directory.
    """
    conn = get_db()

    project = get_project(conn, name)
    if not project:
        console.print(f"[red]Project '{name}' not found[/red]")
        sys.exit(1)

    # Check for project-config.yaml
    config_path = Path(path) / "project-config.yaml"
    has_config = config_path.exists()

    update_project_path(conn, name, path, has_config)

    console.print(f"Set path for [cyan]{name}[/cyan]: {path}")
    if has_config:
        console.print("[dim]Found project-config.yaml[/dim]")


@project.command("detect-path")
@click.argument("name")
@click.option("--set", "do_set", is_flag=True, help="Automatically set the path if found")
def project_detect_path(name, do_set):
    """Detect the filesystem path for a project.

    Searches common locations for a directory matching the project name:
    - ~/code/projects/
    - ~/code/consulting/
    - ~/code/
    - ~/projects/
    """
    conn = get_db()

    project = get_project(conn, name)
    if not project:
        console.print(f"[red]Project '{name}' not found[/red]")
        sys.exit(1)

    # Search locations
    search_paths = [
        Path.home() / "code" / "projects",
        Path.home() / "code" / "consulting",
        Path.home() / "code",
        Path.home() / "projects",
    ]

    found_path = None
    for base in search_paths:
        candidate = base / name
        if candidate.is_dir():
            found_path = candidate
            break

    if not found_path:
        console.print(f"[yellow]Could not find directory for '{name}'[/yellow]")
        console.print("[dim]Searched: " + ", ".join(str(p) for p in search_paths) + "[/dim]")
        console.print(f"Use 'bloon project set-path {name} /path/to/project' to set manually")
        sys.exit(1)

    # Check for project-config.yaml
    config_path = found_path / "project-config.yaml"
    has_config = config_path.exists()

    console.print(f"Found: [green]{found_path}[/green]")
    if has_config:
        console.print("[dim]Has project-config.yaml[/dim]")

    if do_set:
        update_project_path(conn, name, str(found_path), has_config)
        console.print(f"[green]Path set for {name}[/green]")
    else:
        console.print("[dim]Run with --set to save, or:[/dim]")
        console.print(f"  bloon project set-path {name} {found_path}")


@project.command("migrate")
@click.option("--dry-run", is_flag=True, help="Show what would happen without making changes")
def project_migrate(dry_run):
    """Migrate existing tasks to use new sequential IDs.

    This command:
    1. Finds all projects with tasks that aren't registered
    2. Prompts for a prefix for each unregistered project
    3. Reassigns task IDs from bl-xxxx to {prefix}-N format
    4. Updates all parent_id and blocked_by references
    """
    conn = get_db()

    # Find all projects with tasks
    task_projects = get_distinct_projects_from_tasks(conn)
    registered_projects = {p["name"] for p in list_projects(conn)}

    # Find unregistered projects
    unregistered = [p for p in task_projects if p not in registered_projects]

    if not unregistered and not registered_projects:
        console.print("[dim]No tasks to migrate[/dim]")
        return

    # Step 1: Register any unregistered projects
    if unregistered:
        console.print(f"[bold]Found {len(unregistered)} unregistered project(s):[/bold]")
        for proj_name in unregistered:
            tasks = list_tasks(conn, project=proj_name, include_done=True, include_archived=True)
            console.print(f"  {proj_name}: {len(tasks)} tasks")

        console.print()

        if not dry_run:
            for proj_name in unregistered:
                default_prefix = proj_name[:2].lower()
                # Find available prefix
                if prefix_exists(conn, default_prefix):
                    for i in range(1, 100):
                        alt = f"{default_prefix[0]}{i}"
                        if not prefix_exists(conn, alt):
                            default_prefix = alt
                            break

                prefix = click.prompt(f"Prefix for '{proj_name}'", default=default_prefix)
                prefix = prefix.lower()

                if prefix_exists(conn, prefix):
                    console.print(
                        f"[red]Prefix '{prefix}' already in use, skipping {proj_name}[/red]"
                    )
                    continue

                create_project(conn, proj_name, prefix)
                console.print(
                    f"  Registered [green]{proj_name}[/green] with prefix [cyan]{prefix}-[/cyan]"
                )
        else:
            console.print("[dim]Dry run: would prompt for prefixes[/dim]")

    # Step 2: Migrate task IDs for all registered projects
    console.print()
    console.print("[bold]Migrating task IDs...[/bold]")

    # Refresh project list after registration
    all_projects = list_projects(conn)

    total_migrated = 0
    for proj in all_projects:
        proj_name = proj["name"]
        prefix = proj["prefix"]

        # Get all tasks for this project, sorted by created_at for stable ordering
        tasks = list_tasks(conn, project=proj_name, include_done=True, include_archived=True)

        # Sort by created_at to maintain chronological order
        tasks.sort(key=lambda t: t["created_at"] or "")

        # Find tasks that need migration (don't already have the new format)
        tasks_to_migrate = []
        for task in tasks:
            task_id = task["id"]
            # Check if already in new format: {prefix}-{number}
            if task_id.startswith(f"{prefix}-"):
                try:
                    int(task_id[len(prefix) + 1 :])
                    continue  # Already migrated
                except ValueError:
                    pass
            tasks_to_migrate.append(task)

        if not tasks_to_migrate:
            continue

        console.print(f"  {proj_name}: {len(tasks_to_migrate)} tasks to migrate")

        if dry_run:
            for i, task in enumerate(tasks_to_migrate[:5], 1):
                new_id = f"{prefix}-{i}"
                console.print(f"    {task['id']} -> {new_id}")
            if len(tasks_to_migrate) > 5:
                console.print(f"    ... and {len(tasks_to_migrate) - 5} more")
            continue

        # Perform migration
        # First pass: rename to temporary IDs to avoid conflicts
        temp_ids = {}
        for task in tasks_to_migrate:
            temp_id = f"__temp__{task['id']}"
            update_task_id(conn, task["id"], temp_id)
            temp_ids[temp_id] = task

        # Second pass: assign sequential IDs
        seq = 1
        for temp_id, task in temp_ids.items():
            new_id = f"{prefix}-{seq}"
            update_task_id(conn, temp_id, new_id)
            seq += 1
            total_migrated += 1

        # Update project's next_seq
        set_project_next_seq(conn, proj_name, seq)

    if dry_run:
        console.print()
        console.print("[yellow]Dry run complete. Run without --dry-run to apply changes.[/yellow]")
    else:
        console.print()
        console.print(f"[green]Migration complete. {total_migrated} tasks updated.[/green]")
