"""Bloon CLI project management commands."""

import json
import sys
from pathlib import Path

import click
from rich.table import Table

from bloon.cli.common import (
    PROJECT_PREFIX,
    confirm_or_fail,
    console,
    get_db,
    resolve_project_prefix,
    stdin_is_interactive,
)
from bloon.cli.main import main
from bloon.config import find_project_config, get_project_settings, load_project_config
from bloon.db import (
    count_tasks_for_project,
    create_project,
    delete_project,
    get_distinct_projects_from_tasks,
    get_project,
    list_projects,
    list_tasks,
    prefix_exists,
    rename_project,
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
@click.option(
    "--prefix", type=PROJECT_PREFIX, help="Project prefix for task IDs (default: first 2 chars)"
)
@click.option("--force", is_flag=True, help="Register even if project-config.yaml points elsewhere")
def project_add(name, prefix, force):
    """Register a new project with a prefix for task IDs.

    The prefix is used to generate memorable task IDs like pd-1, bl-2.
    Each project must have a unique prefix.
    """
    conn = get_db()
    cwd = str(Path.cwd())

    # Check for task.project override in project-config.yaml (hard block)
    config_path = find_project_config(Path(cwd))
    if config_path:
        project_config = load_project_config(config_path)
        task_config = project_config.get("task", {})
        routed_project = task_config.get("project") if isinstance(task_config, dict) else None
        if routed_project:
            console.print(
                f"[yellow]Skipped: project-config.yaml routes tasks to "
                f"'[cyan]{routed_project}[/cyan][yellow]' (task.project override).[/yellow]"
            )
            console.print("No new project registration needed.")
            console.print()
            console.print(
                f'  To add tasks:  [cyan]bloon add "Task title"[/cyan]'
                f"  (auto-routes to {routed_project})"
            )
            console.print("  To list tasks: [cyan]bloon list[/cyan]")
            return

        # Check if repo field matches an existing bloon project (soft warn)
        repo = project_config.get("repo")
        if repo and repo != name and not force:
            existing = get_project(conn, repo)
            if existing:
                console.print(
                    f"[yellow]Warning: project-config.yaml repo '[cyan]{repo}[/cyan][yellow]' "
                    f"matches existing bloon project.[/yellow]"
                )
                console.print(f"Did you mean to route tasks there instead of creating '{name}'?")
                console.print()
                console.print(
                    f"  To route to existing project: add [cyan]task.project: {repo}[/cyan] "
                    f"to project-config.yaml"
                )
                console.print(
                    f"  To register anyway:           [cyan]bloon project add {name} --force[/cyan]"
                )
                return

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

    prefix = resolve_project_prefix(conn, name, prefix)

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
                f"  [dim](no path set - use 'bloon project set-path {existing_proj} <path>')[/dim]"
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
            # Convert SQLite integer to JSON boolean
            if "has_project_config" in proj_data:
                proj_data["has_project_config"] = proj_data["has_project_config"] == 1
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
                path = "~" + path[len(str(Path.home())) :]
            row.append(path)

        table.add_row(*row)

    console.print(table)


@project.command("set-path")
@click.argument("name")
@click.argument("path", type=click.Path(exists=True, file_okay=False, resolve_path=True))
def project_set_path(name, path):
    """Set the filesystem path for a project.

    PATH must be an existing directory. The command will also check for
    project-config.yaml in the directory. Setting a path does not make
    commands detect the project from that directory; that needs a
    project-config.yaml there (`bloon init` creates one and reuses this
    project when the path matches).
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
    else:
        console.print(
            "[dim]Commands detect the current project from project-config.yaml, "
            "not from this path. Run `bloon init` in that directory to create it.[/dim]"
        )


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
            if not stdin_is_interactive():
                raise click.UsageError(
                    "migrate asks for a prefix per project and stdin is not a terminal. "
                    "Register each with: bloon project add NAME --prefix XX, "
                    "or preview with --dry-run."
                )
            for proj_name in unregistered:
                default_prefix = proj_name[:2].lower()
                # Find available prefix
                if prefix_exists(conn, default_prefix):
                    for i in range(1, 100):
                        alt = f"{default_prefix[0]}{i}"
                        if not prefix_exists(conn, alt):
                            default_prefix = alt
                            break

                prefix = click.prompt(
                    f"Prefix for '{proj_name}'", default=default_prefix, type=PROJECT_PREFIX
                )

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


@project.command("delete")
@click.argument("name")
@click.option("--force", is_flag=True, help="Delete even if project has tasks")
@click.option("--yes", "-y", is_flag=True, help="Skip confirmation prompt")
def project_delete(name, force, yes):
    """Delete a registered project.

    This removes the project from the registry. Tasks in the project are NOT
    deleted but will become orphaned (no longer associated with a registered project).

    Use --force to delete a project that still has tasks.
    """
    conn = get_db()

    proj = get_project(conn, name)
    if not proj:
        console.print(f"[red]Project '{name}' not found[/red]")
        sys.exit(1)

    # Check for existing tasks
    task_count = count_tasks_for_project(conn, name)

    if task_count > 0 and not force:
        console.print(f"[yellow]Project '{name}' has {task_count} task(s).[/yellow]")
        console.print("Use [cyan]--force[/cyan] to delete anyway (tasks will be orphaned).")
        sys.exit(1)

    # Confirm deletion
    if not yes:
        if task_count > 0:
            msg = f"Delete project '{name}' with {task_count} task(s)? Tasks will be orphaned."
        else:
            msg = f"Delete project '{name}'?"

        if not confirm_or_fail(msg, "--yes"):
            console.print("[dim]Cancelled[/dim]")
            return

    # Delete the project
    delete_project(conn, name)
    console.print(f"Deleted project [green]{name}[/green]")
    if task_count > 0:
        console.print(f"[dim]{task_count} task(s) are now orphaned[/dim]")


@project.command("rename")
@click.argument("old_name")
@click.argument("new_name")
@click.option(
    "--prefix",
    type=PROJECT_PREFIX,
    help="New prefix for task IDs (default: first 2 chars of new name)",
)
@click.option("--force", is_flag=True, help="Skip confirmation prompt")
@click.option("--json", "json_output", is_flag=True, help="Output results as JSON")
def project_rename(old_name, new_name, prefix, force, json_output):
    """Rename a project and migrate all task IDs.

    This command renames a project and updates all task IDs to use the new prefix.
    For example, renaming 'bloon' (prefix 'bl') to 'balloon' (prefix 'ba') would
    change task bl-1 to ba-1, bl-2 to ba-2, etc.

    All references to tasks (parent_id, blocked_by, links, etc.) are updated.

    This operation is destructive and cannot be undone. Use --force to skip
    the confirmation prompt.
    """
    conn = get_db()

    # Get old project
    old_project = get_project(conn, old_name)
    if not old_project:
        if json_output:
            click.echo(json.dumps({"error": f"Project '{old_name}' not found"}))
        else:
            console.print(f"[red]Project '{old_name}' not found[/red]")
        sys.exit(1)

    old_prefix = old_project["prefix"]

    # Determine new prefix
    if prefix is None:
        prefix = new_name[:2].lower()

    prefix = PROJECT_PREFIX.convert(prefix, None, None)

    # Validate prefix is at least 2 chars
    if len(prefix) < 2:
        if json_output:
            click.echo(json.dumps({"error": "Prefix must be at least 2 characters"}))
        else:
            console.print("[red]Prefix must be at least 2 characters[/red]")
        sys.exit(1)

    # Check if new name already exists (unless same as old)
    if new_name != old_name:
        existing = get_project(conn, new_name)
        if existing:
            if json_output:
                click.echo(json.dumps({"error": f"Project '{new_name}' already exists"}))
            else:
                console.print(f"[red]Project '{new_name}' already exists[/red]")
            sys.exit(1)

    # Check if new prefix already exists (unless same as old)
    if prefix != old_prefix:
        if prefix_exists(conn, prefix):
            for p in list_projects(conn):
                if p["prefix"] == prefix:
                    if json_output:
                        msg = f"Prefix '{prefix}' already used by project '{p['name']}'"
                        click.echo(json.dumps({"error": msg}))
                    else:
                        console.print(
                            f"[red]Prefix '{prefix}' already used by project '{p['name']}'[/red]"
                        )
                    sys.exit(1)

    # Count tasks to migrate
    task_count = count_tasks_for_project(conn, old_name)

    # Show what will happen
    if not json_output and not force:
        console.print("[bold]Rename project:[/bold]")
        console.print(f"  Name: [cyan]{old_name}[/cyan] -> [green]{new_name}[/green]")
        console.print(f"  Prefix: [cyan]{old_prefix}-[/cyan] -> [green]{prefix}-[/green]")
        console.print(f"  Tasks to migrate: [yellow]{task_count}[/yellow]")
        console.print()

        if task_count > 0:
            console.print(
                "[yellow]Warning:[/yellow] This will update all task IDs "
                f"from {old_prefix}-* to {prefix}-*"
            )
            console.print("This operation cannot be undone.")
            console.print()

        if not confirm_or_fail("Proceed with rename?", "--force"):
            console.print("[dim]Cancelled[/dim]")
            return

    # Perform the rename
    try:
        id_mapping = rename_project(conn, old_name, new_name, prefix)

        if json_output:
            result = {
                "old_name": old_name,
                "new_name": new_name,
                "old_prefix": old_prefix,
                "new_prefix": prefix,
                "tasks_migrated": len(id_mapping),
                "id_mapping": [{"old": old, "new": new} for old, new in id_mapping],
            }
            click.echo(json.dumps(result, indent=2))
        else:
            console.print(f"Renamed project [cyan]{old_name}[/cyan] -> [green]{new_name}[/green]")
            console.print(f"Updated prefix [cyan]{old_prefix}-[/cyan] -> [green]{prefix}-[/green]")
            if id_mapping:
                console.print(f"Migrated [yellow]{len(id_mapping)}[/yellow] task ID(s)")
                # Show first few mappings
                for old_id, new_id in id_mapping[:5]:
                    console.print(f"  {old_id} -> {new_id}")
                if len(id_mapping) > 5:
                    console.print(f"  ... and {len(id_mapping) - 5} more")

    except ValueError as e:
        if json_output:
            click.echo(json.dumps({"error": str(e)}))
        else:
            console.print(f"[red]Error: {e}[/red]")
        sys.exit(1)
