"""Initialize work alignment for current project."""

import json
import sqlite3
from pathlib import Path

import click
import yaml

from bloon.cli.common import (
    PROJECT_PREFIX,
    console,
    ensure_project_exists,
    fail,
    focused_task_id,
    get_db,
    get_git_context,
    set_focus_for_cwd,
    stdin_is_interactive,
)
from bloon.cli.hooks import is_bloon_hook_command
from bloon.cli.main import main
from bloon.config import (
    create_comprehensive_project_config,
    detect_project_settings,
    find_project_config,
    get_db_path,
    get_default_owner,
    get_default_priority,
    get_project_settings,
    load_project_config,
    register_project_in_config,
    suggest_project_prefix,
)
from bloon.db import (
    add_ref,
    create_task_with_next_id,
    get_project,
    infer_project_prefix,
    list_projects,
)
from bloon.external_pm import (
    find_stale_shadows,
    get_external_pm_config,
    get_unshadowed_issues,
)


def _settings_has_bloon_hooks(settings_path: Path) -> bool:
    """Check if a settings.json file contains bloon hook configuration.

    Args:
        settings_path: Path to the settings.json file to check

    Returns True if at least one bloon hook is found in the settings.
    """
    if not settings_path.exists():
        return False

    try:
        with open(settings_path) as f:
            settings = json.load(f)
    except (json.JSONDecodeError, OSError):
        return False

    hooks = settings.get("hooks", {})
    if not hooks:
        return False

    # Check all hook types for bloon hook commands
    for hook_type, hook_entries in hooks.items():
        if not isinstance(hook_entries, list):
            continue
        for entry in hook_entries:
            for hook in entry.get("hooks", []):
                command = hook.get("command", "")
                if is_bloon_hook_command(command):
                    return True

    return False


def _check_hooks_configured() -> bool:
    """Check if bloon hooks are configured in settings.json.

    Checks both global (~/.claude/settings.json) and project-local
    (.claude/settings.json) settings files.

    Returns True if at least one bloon hook is found in either location.
    """
    # Check global settings first
    global_settings = Path.home() / ".claude" / "settings.json"
    if _settings_has_bloon_hooks(global_settings):
        return True

    # Fall back to project-local settings
    project_settings = Path.cwd() / ".claude" / "settings.json"
    if _settings_has_bloon_hooks(project_settings):
        return True

    return False


def _open_preview_db() -> sqlite3.Connection | None:
    """Open the database read-only, or return None when it does not exist yet.

    Previews and detection must not create, migrate or write the database, so
    they never go through ``get_db()``.
    """
    db_path = get_db_path(create_parent=False)
    if not db_path.exists():
        return None
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


@main.command()
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("--yes", is_flag=True, help="Skip confirmation prompts")
@click.option("--no-focus", is_flag=True, help="Don't auto-set focus")
@click.option("--status", default="in_progress", help="Filter external issues by status")
@click.option("--dry-run", is_flag=True, help="Show what would be created without creating")
def init(json_output: bool, yes: bool, no_focus: bool, status: str, dry_run: bool):
    """Initialize work alignment for current project.

    Auto-detects project type and performs appropriate initialization:
    - New project: Guide through project-config.yaml creation
    - External PM: Query assigned Linear issues and create local shadows
    - Bloon-only: Report task counts and optionally fill empty focus

    Use --dry-run to preview what initialization would do. A preview writes
    no file, database row, focus or cache, runs no automatic sync and sends no
    tracker request. Creating external shadows needs the consent prompt or
    --yes; --json alone does not authorize it.

    An existing project-config.yaml must contain a YAML mapping for a preview.
    In JSON mode, initialization failures are reported on stderr with a nonzero exit.
    """
    try:
        result = _init_impl(json_output, yes, no_focus, status, dry_run)
    except (click.Abort, click.exceptions.Exit):
        raise
    except Exception as e:
        # Preview and consent failures must leave the local files untouched.
        fail(
            str(e) or type(e).__name__,
            json_output=json_output,
            extra={"ok": False},
            log_failure=False,
        )
    if not result.get("ok", True):
        message = result.pop("error")
        fail(message, json_output=json_output, extra=result, log_failure=False)
    if json_output:
        click.echo(json.dumps(result, indent=2))


def _init_impl(
    json_output: bool, yes: bool, no_focus: bool, status: str, dry_run: bool = False
) -> dict:
    """Core implementation logic."""
    # Check if bloon hooks are configured (informational only)
    if not json_output and not _check_hooks_configured():
        console.print("[yellow]Hooks not configured.[/yellow] Run: bloon hooks install")
        console.print()

    # Detect project type
    config_path = find_project_config(Path.cwd())

    if config_path is None:
        return _handle_new_project(json_output, yes, dry_run)

    # Load existing project config
    if dry_run:
        try:
            project_config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        except (yaml.YAMLError, UnicodeError) as e:
            raise ValueError("Unable to parse project-config.yaml as YAML.") from e
        if project_config is None:
            project_config = {}
        if not isinstance(project_config, dict):
            raise ValueError("project-config.yaml must contain a YAML mapping.")
    else:
        project_config = load_project_config(config_path)
    project_name = project_config.get("repo")

    if not project_name:
        # Config exists but no repo name - treat as invalid
        if not json_output:
            console.print("[yellow]project-config.yaml exists but has no 'repo' field[/yellow]")
        return _handle_new_project(json_output, yes, dry_run)

    # Check for external PM configuration
    # Need to get full project settings to check external PM
    project_settings = get_project_settings(project_name)
    pm_config = get_external_pm_config(project_settings)

    if pm_config:
        if dry_run:
            return _preview_external_pm_project(
                project_name, pm_config, project_config, json_output, no_focus
            )
        return _handle_external_pm_project(
            project_name, pm_config, project_config, json_output, yes, no_focus, status
        )
    return _handle_bloon_only_project(project_name, project_config, json_output, no_focus, dry_run)


def _handle_new_project(json_output: bool, yes: bool, dry_run: bool = False) -> dict:
    """Handle new/unconfigured project with auto-detection and preview."""

    cwd = Path.cwd()

    # Auto-detect comprehensive settings
    settings = detect_project_settings(cwd)

    # Discovery only reads. Previews and JSON detection never create the
    # database; only an interactive or --yes setup goes on to register.
    creating = not dry_run and not json_output
    conn = get_db() if creating else _open_preview_db()
    try:
        # A project already registered at this path keeps its name and prefix.
        bound = _find_project_at_path(conn, cwd)
        if bound:
            settings["repo"] = bound["name"]

        # Suggest prefix
        existing_prefixes = _get_existing_prefixes(conn)
        suggested_prefix = _suggest_registration_prefix(conn, settings["repo"], existing_prefixes)
    finally:
        if conn is not None:
            conn.close()

    # Check AGENTS.md status (needed for both dry-run and creation flows)
    agents_md_status = _check_agents_md_status(cwd)

    # Dry-run mode: show what would be created and exit
    if dry_run:
        if json_output:
            return {
                "ok": True,
                "project_type": "new",
                "action": "dry_run",
                "settings": settings,
                "suggested_prefix": suggested_prefix,
                "path": str(cwd),
                "agents_md": agents_md_status,
            }

        console.print("[bold]Detected settings:[/bold]")
        console.print()
        _display_settings_summary(settings, suggested_prefix)
        console.print()
        console.print("[dim]Run without --dry-run to create project-config.yaml[/dim]")
        return {
            "ok": True,
            "project_type": "new",
            "action": "dry_run",
            "settings": settings,
            "suggested_prefix": suggested_prefix,
            "agents_md": agents_md_status,
        }

    if json_output:
        # In JSON mode without dry-run, return detection info
        return {
            "ok": True,
            "project_type": "new",
            "action": "detected",
            "settings": settings,
            "suggested_prefix": suggested_prefix,
            "path": str(cwd),
        }

    # Interactive setup: show detected settings and confirm
    console.print("[bold]Detected project settings:[/bold]")
    console.print()
    _display_settings_summary(settings, suggested_prefix)
    console.print()

    if not yes:
        if not stdin_is_interactive():
            raise click.UsageError(
                "init needs confirmation and stdin is not a terminal. Re-run with --yes."
            )
        choice = click.prompt(
            "Create project-config.yaml with these settings?",
            type=click.Choice(["Y", "n", "edit"], case_sensitive=False),
            default="Y",
        )

        if choice.lower() == "n":
            return {"ok": False, "project_type": "new", "error": "User cancelled"}

        if choice.lower() == "edit":
            # Fall back to per-field prompts
            settings["repo"] = click.prompt("  Repository name", default=settings["repo"])
            settings["description"] = click.prompt("  Description", default=settings["description"])
            settings["canonical_branch"] = click.prompt(
                "  Canonical branch", default=settings["canonical_branch"]
            )
            while True:
                conn = get_db()
                try:
                    suggested_prefix = _suggest_registration_prefix(
                        conn, settings["repo"], existing_prefixes
                    )
                finally:
                    conn.close()
                prefix_input = click.prompt(
                    "  Task prefix", default=suggested_prefix, type=PROJECT_PREFIX
                )
                if prefix_input not in existing_prefixes:
                    suggested_prefix = prefix_input
                    break
                console.print(f"  [red]Prefix '{prefix_input}' already in use. Try another.[/red]")

            console.print()

    suggested_prefix = PROJECT_PREFIX.convert(suggested_prefix, None, None)

    # Create comprehensive config file
    config_path = create_comprehensive_project_config(cwd, settings)
    console.print(f"[green]Created:[/green] {config_path}")

    # Register in global config
    register_project_in_config(settings["repo"], str(cwd), suggested_prefix)

    # Ensure project exists in database
    conn = get_db()
    ensure_project_exists(conn, settings["repo"], suggested_prefix)
    conn.commit()

    console.print(f"[green]Registered:[/green] {settings['repo']} (prefix: {suggested_prefix})")

    console.print()
    console.print(
        "[bold]Next:[/bold] open this repo in Claude Code, Codex, or "
        "Cursor and run [cyan]/start[/cyan]."
    )
    console.print("  [dim]/start will:[/dim]")
    console.print("    [dim]- verify bloon can see this project[/dim]")
    if agents_md_status == "needs_section":
        console.print(
            "    [dim]- offer to add a Task Management section to AGENTS.md "
            "in your existing doc style[/dim]"
        )
    console.print("    [dim]- suggest or resume a task[/dim]")
    console.print()
    console.print("[dim]If /start is not visible, run:[/dim] [cyan]bloon skills status[/cyan]")
    console.print()
    console.print(
        f'Or create a first task directly: [cyan]bloon add "Your task" -p {settings["repo"]}[/cyan]'
    )

    return {
        "ok": True,
        "project_type": "new",
        "action": "created",
        "project": {
            "name": settings["repo"],
            "prefix": suggested_prefix,
            "path": str(cwd),
        },
        "config_path": str(config_path),
        "agents_md": agents_md_status,
    }


def _display_settings_summary(settings: dict, prefix: str) -> None:
    """Display a summary table of detected project settings."""
    console.print(f"  repo:             {settings['repo']}")
    console.print(f"  description:      {settings['description']}")
    console.print(f"  prefix:           {prefix}")
    console.print(f"  canonical_branch: {settings['canonical_branch']}")
    console.print(f"  remote:           {settings['remote']}")
    if settings.get("worktrees"):
        console.print(f"  path:             {settings['worktrees'][0]['path']}")


def _suggest_registration_prefix(
    conn: sqlite3.Connection | None, project: str, existing_prefixes: list[str]
) -> str:
    """Keep imported or registered identity ahead of a name-based suggestion."""
    if conn is not None:
        existing = get_project(conn, project)
        if existing:
            return existing["prefix"]
        inferred = infer_project_prefix(conn, project)
        if inferred:
            return inferred
    return suggest_project_prefix(project, existing_prefixes)


def _find_project_at_path(conn: sqlite3.Connection | None, path: Path) -> dict | None:
    """Return the registered project whose stored path is this directory."""
    if conn is None:
        return None
    target = path.resolve()
    for proj in list_projects(conn):
        stored = proj.get("path")
        if not stored:
            continue
        try:
            if Path(stored).expanduser().resolve() == target:
                return proj
        except OSError:
            continue
    return None


def _get_existing_prefixes(conn: sqlite3.Connection | None) -> list[str]:
    """Get list of existing project prefixes from database."""
    if conn is None:
        return []
    projects = list_projects(conn)
    return [p["prefix"] for p in projects if p.get("prefix")]


def _check_agents_md_status(cwd: Path) -> str:
    """Check AGENTS.md status for task management section.

    Returns:
        "needs_section" - AGENTS.md exists but has no Task Management section
        "has_section" - AGENTS.md exists and already has the section
        "no_file" - neither AGENTS.md nor CLAUDE.md exists
    """
    for name in ("AGENTS.md", "CLAUDE.md"):
        candidate = cwd / name
        if candidate.exists():
            content = candidate.resolve().read_text()
            if "task management" in content.lower():
                return "has_section"
            return "needs_section"
    return "no_file"


def _get_autofocus_from_config(project_config: dict) -> bool:
    """Get autofocus setting from project config, defaulting to True.

    Args:
        project_config: Dict loaded from project-config.yaml

    Returns:
        True if autofocus is enabled (default), False if disabled
    """
    task_config = project_config.get("task", {})
    if not isinstance(task_config, dict):
        return True
    return task_config.get("autofocus", True)


def _handle_external_pm_project(
    project_name: str,
    pm_config,
    project_config: dict,
    json_output: bool,
    yes: bool,
    no_focus: bool,
    status: str,
) -> dict:
    """Handle project with external PM integration."""
    pm_type = pm_config.pm_type

    # Creating shadows needs consent: the prompt, or --yes. JSON output only
    # chooses the format, so it cannot stand in for the prompt.
    if not yes:
        if json_output:
            raise click.UsageError(
                f"init creates local shadow tasks from {pm_type} issues. "
                "Re-run with --yes to authorize, or with --dry-run to preview."
            )
        if not _show_external_pm_consent(project_name, pm_type):
            return {
                "ok": False,
                "project_type": "external_pm",
                "project": project_name,
                "error": "User cancelled",
            }

    conn = get_db()

    # Get git context
    git_info = get_git_context() or {}

    # Query unshadowed issues
    if not json_output:
        console.print(f"\n[cyan]Syncing with {pm_type}...[/cyan]")

    # Map status filter
    status_filter = None if status == "all" else status

    unshadowed_result = get_unshadowed_issues(conn, pm_config, status_filter)
    stale_result = find_stale_shadows(conn, pm_config, project_name)

    # Create shadows for unshadowed issues
    shadows_created = []
    if unshadowed_result.success and unshadowed_result.issues:
        for issue in unshadowed_result.issues:
            task_id = _create_shadow_task(conn, project_name, issue, pm_config)
            shadows_created.append(
                {"task_id": task_id, "external_id": issue.id, "title": issue.title}
            )

            if not json_output:
                console.print(f"  [green]+[/green] {task_id}: Shadow: {issue.title} ({issue.id})")

        conn.commit()

    # Show stale shadows
    stale_list = []
    if stale_result.success and stale_result.stale:
        if not json_output:
            console.print("\n[yellow]Stale shadows detected:[/yellow]")

        for task_id, external_id, external_status in stale_result.stale:
            stale_list.append(
                {"task_id": task_id, "external_id": external_id, "external_status": external_status}
            )
            if not json_output:
                console.print(f"  {task_id} -> {external_id} (external: {external_status})")

        if not json_output:
            console.print("\n  Consider closing with: [cyan]bloon done <task-id>[/cyan]")

    focus_task, should_focus = _plan_autofocus(conn, project_name, project_config, no_focus)

    # Set focus if appropriate
    focus_info = None
    if should_focus:
        set_focus_for_cwd(conn, focus_task["id"])
        focus_info = {
            "task_id": focus_task["id"],
            "title": focus_task["title"],
            "reason": "highest_priority_in_progress",
        }

        if not json_output:
            console.print(f"\n[green]Focus set to:[/green] {focus_task['id']}")

    # Build result
    errors = []
    if not unshadowed_result.success:
        errors.append(unshadowed_result.error_type)
    if not stale_result.success:
        errors.append(stale_result.error_type)

    result = {
        "ok": True,
        "project_type": "external_pm",
        "pm_type": pm_type,
        "project": project_name,
        "git": git_info if git_info else None,
        "sync_result": {
            "unshadowed_found": len(unshadowed_result.issues) if unshadowed_result.success else 0,
            "shadows_created": shadows_created,
            "stale": stale_list,
            "errors": [e for e in errors if e],
        },
        "focus": focus_info,
    }
    if not unshadowed_result.success or not stale_result.success:
        result["ok"] = False
        result["error"] = unshadowed_result.error or stale_result.error
    return result


def _plan_autofocus(
    conn: sqlite3.Connection | None, project_name: str, project_config: dict, no_focus: bool
) -> tuple[dict | None, bool]:
    """Return the suggested focus task and whether autofocus would set it.

    Never overwrite an explicit focus already set by the user; autofocus only
    fills an empty focus. project_config was loaded from cwd.
    """
    focus_task = _select_focus_task(conn, project_name)
    autofocus_enabled = _get_autofocus_from_config(project_config)
    existing_focus = focused_task_id(conn) if conn is not None else None
    should_focus = bool(focus_task and not no_focus and autofocus_enabled and not existing_focus)
    return focus_task, should_focus


def _focus_reason(focus_task: dict) -> str:
    if focus_task["status"] == "in_progress":
        return "highest_priority_in_progress"
    return "highest_priority_open"


def _preview_external_pm_project(
    project_name: str, pm_config, project_config: dict, json_output: bool, no_focus: bool
) -> dict:
    """Describe external PM initialization without querying the tracker or writing."""
    pm_type = pm_config.pm_type
    git_info = get_git_context() or {}
    conn = _open_preview_db()
    try:
        focus_task, should_focus = _plan_autofocus(conn, project_name, project_config, no_focus)
    finally:
        if conn is not None:
            conn.close()

    suggested = (
        {
            "task_id": focus_task["id"],
            "title": focus_task["title"],
            "reason": _focus_reason(focus_task),
        }
        if focus_task
        else None
    )

    if not json_output:
        console.print(f"[cyan]Project:[/cyan] {project_name} ({pm_type})")
        console.print()
        console.print("Initialization would:")
        console.print(f"  - Query your assigned issues from {pm_type}")
        console.print("  - Create local shadow tasks for unshadowed issues")
        console.print("  - Report stale shadows")
        if should_focus and focus_task:
            console.print(f"  - Set focus to {focus_task['id']}: {focus_task['title']}")
        console.print()
        console.print(
            f"[dim]Preview only: {pm_type} was not queried and nothing was changed. "
            "Run without --dry-run to proceed.[/dim]"
        )

    return {
        "ok": True,
        "project_type": "external_pm",
        "action": "dry_run",
        "pm_type": pm_type,
        "project": project_name,
        "git": git_info if git_info else None,
        "focus": None,
        "suggested_focus": suggested,
        "would_set_focus": should_focus,
    }


def _show_external_pm_consent(project_name: str, pm_type: str) -> bool:
    """Show consent prompt for external PM operations."""
    console.print(f"[cyan]Project:[/cyan] {project_name} ({pm_type})")
    console.print()
    console.print("Work alignment will:")
    console.print(f"  - Query your assigned issues from {pm_type}")
    console.print("  - Create local shadow tasks for tracking")
    console.print(f"  - [bold]NOT[/bold] modify any {pm_type} issues")
    console.print()

    if not stdin_is_interactive():
        raise click.UsageError(
            "Confirmation required (external PM sync) and stdin is not a terminal. "
            "Re-run with --yes."
        )
    response = click.prompt(
        "Proceed?", type=click.Choice(["Y", "n"], case_sensitive=False), default="Y"
    )
    return response.upper() == "Y"


def _create_shadow_task(conn, project: str, issue, pm_config) -> str:
    """Create a shadow task for an external issue."""
    # Map external priority to bloon priority (default to P2)
    priority = get_default_priority()
    if issue.priority is not None:
        # Linear uses 0-4, map to 0-3
        priority = min(issue.priority, 3) if issue.priority <= 4 else 2

    task = create_task_with_next_id(
        conn,
        title=f"Shadow: {issue.title}",
        project=project,
        priority=priority,
        owner=get_default_owner(),
    )
    task_id = task["id"]

    # Add external reference
    add_ref(conn, task_id, pm_config.pm_type, issue.id)

    return task_id


def _handle_bloon_only_project(
    project_name: str,
    project_config: dict,
    json_output: bool,
    no_focus: bool,
    dry_run: bool = False,
) -> dict:
    """Handle bloon-only project (no external PM)."""
    conn = _open_preview_db() if dry_run else get_db()
    try:
        # Get git context
        git_info = get_git_context() or {}

        # Get task statistics by priority
        task_stats = _get_task_statistics(conn, project_name)

        focus_task, should_focus = _plan_autofocus(conn, project_name, project_config, no_focus)

        # Set focus if appropriate; a preview only reports it
        focus_info = None
        if should_focus and not dry_run:
            set_focus_for_cwd(conn, focus_task["id"])
            focus_info = {
                "task_id": focus_task["id"],
                "title": focus_task["title"],
                "reason": _focus_reason(focus_task),
            }

        # Build result
        result = {
            "ok": True,
            "project_type": "bloon_only",
            "project": project_name,
            "git": git_info if git_info else None,
            "open_tasks": task_stats,
            "focus": focus_info,
        }
        if dry_run:
            result["action"] = "dry_run"
            result["suggested_focus"] = (
                {
                    "task_id": focus_task["id"],
                    "title": focus_task["title"],
                    "reason": _focus_reason(focus_task),
                }
                if focus_task
                else None
            )
            result["would_set_focus"] = should_focus

        # Display human-readable output
        if not json_output:
            _display_bloon_only_output(
                conn, project_name, git_info, task_stats, focus_task, should_focus, dry_run
            )
    finally:
        if conn is not None:
            conn.close()

    return result


def _get_task_statistics(conn, project: str) -> dict:
    """Get task counts by priority."""
    stats = {"p0": 0, "p1": 0, "p2": 0, "p3": 0, "total": 0}
    if conn is None:
        return stats

    cursor = conn.execute(
        """
        SELECT priority, COUNT(*) as count
        FROM tasks
        WHERE project = ? AND status IN ('open', 'in_progress')
        GROUP BY priority
        """,
        (project,),
    )

    for row in cursor:
        priority = row[0]
        count = row[1]
        if 0 <= priority <= 3:
            stats[f"p{priority}"] = count
        stats["total"] += count

    return stats


def _select_focus_task(conn, project: str) -> dict | None:
    """Select highest priority task for focus.

    Priority order:
    1. In-progress tasks (P0 > P1 > P2 > P3)
    2. Open tasks (P0 > P1 > P2 > P3)
    """
    if conn is None:
        return None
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
                (project, status, priority),
            )
            row = cursor.fetchone()
            if row:
                return {"id": row[0], "title": row[1], "priority": row[2], "status": row[3]}

    return None


def _display_bloon_only_output(
    conn: sqlite3.Connection | None,
    project_name: str,
    git_info: dict,
    stats: dict,
    focus_task: dict | None,
    focused: bool,
    dry_run: bool = False,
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

    # Work queue status
    from bloon.db import queue_count, queue_next

    q_count = queue_count(conn) if conn is not None else 0
    if q_count > 0:
        q_next = queue_next(conn)
        if q_next:
            console.print(
                f"  Work queue: {q_count} items (next: {q_next['id']} - {q_next['title']})"
            )
        else:
            console.print(f"  Work queue: {q_count} items")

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

        if focused and dry_run:
            console.print(f"Would set focus to: {focus_task['id']} (run without --dry-run)")
        elif focused:
            console.print(f"[green]Focus set to:[/green] {focus_task['id']}")
        else:
            console.print(f"Run [cyan]bloon focus {focus_task['id']}[/cyan] to set focus")
