"""Bloon CLI - Hooks management commands."""

import importlib.resources
import json
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import click

from bloon import __version__ as BLOON_VERSION
from bloon.cli.common import console, error_console, get_db
from bloon.cli.main import main
from bloon.db import list_projects

# =============================================================================
# Constants
# =============================================================================

HOOK_FILES = [
    "bloon-session-start.sh",
    "bloon-session-end.sh",
    "bloon-checkpoint.sh",
    "bloon-statusline.sh",
    "bloon-prompt-detect.sh",
    "bloon-artifact-watch.sh",
    "bloon-frontmatter-inject.sh",
    "bloon-subagent-start.sh",
    "bloon-subagent-stop.sh",
    "bloon-precompact.sh",
    "bloon-session-wrap.sh",
]

LAUNCHD_PLIST = "com.bloon.artifact-watcher.plist"


# =============================================================================
# Helper functions
# =============================================================================


def get_hooks_source_dir() -> Path:
    """Get the source directory for bundled hook files."""
    # Use importlib.resources to find bundled hooks
    try:
        files = importlib.resources.files("bloon") / "hooks"
        return Path(str(files))
    except Exception:
        # Development fallback - look relative to this file
        # cli/hooks.py -> cli/ -> bloon/
        cli_path = Path(__file__).parent.parent
        hooks_path = cli_path / "hooks"
        if hooks_path.exists():
            return hooks_path
        # Try repo root (cli/ -> bloon/ -> src/ -> repo/)
        repo_hooks = cli_path.parent.parent.parent / "hooks"
        if repo_hooks.exists():
            return repo_hooks
        raise click.ClickException("Could not find bundled hooks directory")


def merge_settings(target: dict, source: dict) -> dict:
    """Deep merge source into target, appending to hook arrays."""
    result = target.copy()

    # Merge statusLine (source wins if present)
    if "statusLine" in source:
        result["statusLine"] = source["statusLine"]

    # Merge hooks by appending to arrays
    if "hooks" in source:
        if "hooks" not in result:
            result["hooks"] = {}
        for hook_type, hook_list in source["hooks"].items():
            if hook_type not in result["hooks"]:
                result["hooks"][hook_type] = []
            # Append new hooks, avoiding duplicates by command
            existing_commands = set()
            for h in result["hooks"][hook_type]:
                for hh in h.get("hooks", []):
                    existing_commands.add(hh.get("command", ""))
            for hook_entry in hook_list:
                new_hooks = []
                for hh in hook_entry.get("hooks", []):
                    if hh.get("command", "") not in existing_commands:
                        new_hooks.append(hh)
                if new_hooks:
                    result["hooks"][hook_type].append(
                        {
                            **hook_entry,
                            "hooks": new_hooks,
                        }
                    )

    return result


def install_artifact_daemon(source_dir: Path, hooks_dir: Path, force: bool = False) -> dict:
    """Install the artifact watcher launchd daemon.

    Returns dict with installation status.
    """
    result = {
        "installed": False,
        "skipped": False,
        "loaded": False,
        "error": None,
    }

    launch_agents_dir = Path.home() / "Library" / "LaunchAgents"
    plist_source = source_dir / LAUNCHD_PLIST
    plist_dest = launch_agents_dir / LAUNCHD_PLIST

    # Check if source exists
    if not plist_source.exists():
        result["error"] = f"Plist template not found: {plist_source}"
        return result

    # Check if already installed
    if plist_dest.exists() and not force:
        result["skipped"] = True
        return result

    # Ensure LaunchAgents directory exists
    launch_agents_dir.mkdir(parents=True, exist_ok=True)

    # Ensure ~/.bloon directory exists for logs
    bloon_dir = Path.home() / ".bloon"
    bloon_dir.mkdir(parents=True, exist_ok=True)

    try:
        # Read and customize plist template
        with open(plist_source) as f:
            plist_content = f.read()

        # Replace placeholders
        home_dir = str(Path.home())
        plist_content = plist_content.replace("__HOME__", home_dir)
        plist_content = plist_content.replace("__HOOKS_DIR__", str(hooks_dir))

        # Unload existing daemon if running
        subprocess.run(
            ["launchctl", "unload", str(plist_dest)],
            capture_output=True,
        )

        # Write customized plist
        with open(plist_dest, "w") as f:
            f.write(plist_content)

        result["installed"] = True

        # Load the daemon
        load_result = subprocess.run(
            ["launchctl", "load", str(plist_dest)],
            capture_output=True,
            text=True,
        )

        if load_result.returncode == 0:
            result["loaded"] = True
        else:
            result["error"] = f"Failed to load daemon: {load_result.stderr}"

    except Exception as e:
        result["error"] = str(e)

    return result


def get_hook_version(hooks_dir: Path) -> str | None:
    """Extract version from installed hooks.

    Reads bloon-session-start.sh as the canonical version source.
    Returns the version string or None if not found/unreadable.
    """
    hook_file = hooks_dir / "bloon-session-start.sh"
    if not hook_file.exists():
        return None

    try:
        content = hook_file.read_text()
        match = re.search(r'^BLOON_HOOKS_VERSION="([^"]*)"', content, re.MULTILINE)
        if match:
            return match.group(1)
    except Exception:
        pass

    return None


def remove_project_local_bloon_hooks(settings_path: Path) -> dict:
    """Remove bloon hook references from a project's settings.json.

    This is called during --global install to clean up project-local
    hook references that would conflict with global hooks.

    Returns dict with:
        - cleaned: bool - whether any hooks were removed
        - hooks_removed: int - count of hook entries removed
        - error: str | None - error message if failed
    """
    result = {"cleaned": False, "hooks_removed": 0, "error": None}

    if not settings_path.exists():
        return result

    try:
        with open(settings_path) as f:
            settings = json.load(f)
    except Exception as e:
        result["error"] = f"Failed to read: {e}"
        return result

    if "hooks" not in settings:
        return result

    # Pattern to match bloon hook commands
    # e.g., "$CLAUDE_PROJECT_DIR"/.claude/hooks/bloon-session-start.sh
    bloon_hook_pattern = re.compile(r'\$CLAUDE_PROJECT_DIR["\']?/\.claude/hooks/bloon-')

    hooks_removed = 0
    modified = False

    for hook_type, hook_entries in list(settings["hooks"].items()):
        new_entries = []
        for entry in hook_entries:
            new_hooks = []
            for hook in entry.get("hooks", []):
                command = hook.get("command", "")
                if bloon_hook_pattern.search(command):
                    hooks_removed += 1
                    modified = True
                else:
                    new_hooks.append(hook)

            if new_hooks:
                new_entries.append({**entry, "hooks": new_hooks})
            elif entry.get("hooks"):
                # Entry had hooks but all were removed
                modified = True

        if new_entries:
            settings["hooks"][hook_type] = new_entries
        else:
            # All entries removed for this hook type
            del settings["hooks"][hook_type]
            modified = True

    # Clean up empty hooks dict
    if not settings["hooks"]:
        del settings["hooks"]
        modified = True

    if modified:
        try:
            with open(settings_path, "w") as f:
                json.dump(settings, f, indent=2)
                f.write("\n")
            result["cleaned"] = True
            result["hooks_removed"] = hooks_removed
        except Exception as e:
            result["error"] = f"Failed to write: {e}"

    return result


def cleanup_project_local_hooks() -> list[dict]:
    """Scan all registered projects and clean up local bloon hook references.

    Returns list of dicts describing what was cleaned up in each project.
    """
    results = []

    try:
        conn = get_db()
        projects = list_projects(conn)
    except Exception:
        return results

    for project in projects:
        project_path = project.get("path")
        if not project_path:
            continue

        settings_path = Path(project_path) / ".claude" / "settings.json"
        if not settings_path.exists():
            continue

        cleanup_result = remove_project_local_bloon_hooks(settings_path)
        if cleanup_result["cleaned"] or cleanup_result["error"]:
            results.append(
                {
                    "project": project["name"],
                    "path": str(settings_path),
                    **cleanup_result,
                }
            )

    return results


def install_git_hook(source_dir: Path, force: bool = False) -> dict:
    """Install git post-commit hook to current repo.

    Installs bloon-git-post-commit.sh to .git/hooks/post-commit.
    The hook logs commits to the currently focused task.
    """
    result = {"installed": False, "skipped": False, "not_git": False}

    # Check if we're in a git repo
    git_dir = Path.cwd() / ".git"
    if not git_dir.exists():
        # Try to find .git in parent directories
        current = Path.cwd()
        while current != current.parent:
            if (current / ".git").exists():
                git_dir = current / ".git"
                break
            current = current.parent
        else:
            result["not_git"] = True
            return result

    hooks_dir = git_dir / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)

    source_path = source_dir / "bloon-git-post-commit.sh"
    target_path = hooks_dir / "post-commit"

    if not source_path.exists():
        result["error"] = "Source hook not found: bloon-git-post-commit.sh"
        return result

    if target_path.exists() and not force:
        result["skipped"] = True
        result["path"] = str(target_path)
        return result

    try:
        shutil.copy2(source_path, target_path)
        # Make executable
        target_path.chmod(target_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        result["installed"] = True
        result["path"] = str(target_path)
    except Exception as e:
        result["error"] = str(e)

    return result


# =============================================================================
# Command group
# =============================================================================


@main.group()
def hooks():
    """Manage bloon hooks for Claude Code integration."""
    pass


# =============================================================================
# Commands
# =============================================================================


@hooks.command("install")
@click.option(
    "--global", "use_global", is_flag=True, help="Install to ~/.claude/ instead of project"
)
@click.option("--git", "use_git", is_flag=True, help="Also install git post-commit hook")
@click.option("--force", is_flag=True, help="Overwrite existing hooks")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def hooks_install(use_global, use_git, force, json_output):
    """Install bloon hooks into a project.

    Copies hook scripts to .claude/hooks/ and merges settings.json
    with the necessary hook configuration.

    By default, installs to the current project. Use --global to
    install to ~/.claude/ for all projects.

    Use --git to also install a git post-commit hook that automatically
    logs commits to the currently focused task.

    \b
    Examples:
        bloon hooks install          # Install to current project
        bloon hooks install --global # Install globally
        bloon hooks install --git    # Also install git hook
        bloon hooks install --force  # Overwrite existing hooks
    """
    # Determine target directory
    if use_global:
        target_dir = Path.home() / ".claude"
    else:
        target_dir = Path.cwd() / ".claude"

    hooks_dir = target_dir / "hooks"
    settings_file = target_dir / "settings.json"

    # Get source hooks
    source_dir = get_hooks_source_dir()

    installed = []
    skipped = []
    errors = []

    # Create hooks directory
    hooks_dir.mkdir(parents=True, exist_ok=True)

    # Copy hook files with version injection
    for hook_file in HOOK_FILES:
        source_path = source_dir / hook_file
        target_path = hooks_dir / hook_file

        if not source_path.exists():
            errors.append(f"Source hook not found: {hook_file}")
            continue

        if target_path.exists() and not force:
            skipped.append(hook_file)
            continue

        try:
            # Read source content and inject current version
            content = source_path.read_text()

            # Replace version marker with current package version
            content = re.sub(
                r'^BLOON_HOOKS_VERSION="[^"]*"',
                f'BLOON_HOOKS_VERSION="{BLOON_VERSION}"',
                content,
                flags=re.MULTILINE,
            )

            # Write modified content
            target_path.write_text(content)

            # Make executable
            mode = target_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
            target_path.chmod(mode)
            installed.append(hook_file)
        except Exception as e:
            errors.append(f"Failed to copy {hook_file}: {e}")

    # Load and merge settings
    settings_source = source_dir / "settings-template.json"
    settings_merged = False
    settings_created = False

    if settings_source.exists():
        try:
            with open(settings_source) as f:
                new_settings = json.load(f)

            if settings_file.exists():
                with open(settings_file) as f:
                    existing_settings = json.load(f)
                merged = merge_settings(existing_settings, new_settings)
                with open(settings_file, "w") as f:
                    json.dump(merged, f, indent=2)
                    f.write("\n")
                settings_merged = True
            else:
                with open(settings_file, "w") as f:
                    json.dump(new_settings, f, indent=2)
                    f.write("\n")
                settings_created = True
        except Exception as e:
            errors.append(f"Failed to update settings.json: {e}")

    # Install artifact watcher daemon (global install only, macOS only)
    daemon_result = None
    if use_global and sys.platform == "darwin":
        daemon_result = install_artifact_daemon(source_dir, hooks_dir, force)
        if daemon_result.get("error"):
            errors.append(f"Artifact daemon: {daemon_result['error']}")

    # Install git post-commit hook if requested
    git_hook_result = {"installed": False, "skipped": False}
    if use_git:
        git_hook_result = install_git_hook(source_dir, force)
        if git_hook_result.get("error"):
            errors.append(f"Git hook: {git_hook_result['error']}")

    # Clean up project-local hook references when installing globally
    # This prevents conflicts where projects have settings.json pointing to
    # non-existent local hooks (bl-172)
    cleanup_results = []
    if use_global:
        cleanup_results = cleanup_project_local_hooks()
        for cr in cleanup_results:
            if cr.get("error"):
                errors.append(f"Cleanup {cr['project']}: {cr['error']}")

    result = {
        "target_dir": str(target_dir),
        "hooks_installed": installed,
        "hooks_skipped": skipped,
        "settings_merged": settings_merged,
        "settings_created": settings_created,
        "daemon_installed": daemon_result.get("installed") if daemon_result else False,
        "daemon_loaded": daemon_result.get("loaded") if daemon_result else False,
        "git_hook_installed": git_hook_result.get("installed", False),
        "git_hook_skipped": git_hook_result.get("skipped", False),
        "projects_cleaned": [cr for cr in cleanup_results if cr.get("cleaned")],
        "errors": errors,
    }

    if json_output:
        click.echo(json.dumps(result, indent=2))
        return

    # Human-readable output
    if installed:
        console.print(f"[green]Installed {len(installed)} hook(s)[/green] to {hooks_dir}")
        for h in installed:
            console.print(f"  [dim]+ {h}[/dim]")

    if skipped:
        msg = f"[yellow]Skipped {len(skipped)} existing hook(s)[/yellow] (use --force to overwrite)"
        console.print(msg)
        for h in skipped:
            console.print(f"  [dim]~ {h}[/dim]")

    if settings_created:
        console.print(f"[green]Created[/green] {settings_file}")
    elif settings_merged:
        console.print(f"[green]Updated[/green] {settings_file}")

    # Report daemon status
    if daemon_result:
        if daemon_result.get("installed") and daemon_result.get("loaded"):
            console.print("[green]Installed artifact watcher daemon[/green]")
        elif daemon_result.get("skipped"):
            msg = "[yellow]Artifact watcher daemon already installed[/yellow] "
            msg += "(use --force to reinstall)"
            console.print(msg)
        elif daemon_result.get("installed"):
            console.print("[yellow]Installed artifact watcher daemon[/yellow] (failed to load)")

    # Report git hook status
    if use_git:
        if git_hook_result.get("installed"):
            hook_path = git_hook_result.get("path", ".git/hooks/post-commit")
            console.print(f"[green]Installed git post-commit hook[/green] to {hook_path}")
        elif git_hook_result.get("skipped"):
            console.print("[yellow]Git hook already exists[/yellow] (use --force to overwrite)")
        elif git_hook_result.get("not_git"):
            console.print("[yellow]Not a git repository[/yellow] - skipping git hook")

    # Report project cleanup (global install only)
    cleaned_projects = [cr for cr in cleanup_results if cr.get("cleaned")]
    if cleaned_projects:
        console.print()
        console.print(
            f"[green]Cleaned up local hook references[/green] in "
            f"{len(cleaned_projects)} project(s):"
        )
        for cr in cleaned_projects:
            console.print(
                f"  [dim]- {cr['project']}: removed {cr['hooks_removed']} hook ref(s)[/dim]"
            )

    if errors:
        for err in errors:
            error_console.print(f"[red]Error:[/red] {err}")
        sys.exit(1)

    if not installed and not skipped:
        console.print("[dim]No hooks to install[/dim]")
    else:
        console.print()
        console.print("[green]Done![/green] Restart Claude Code for hooks to take effect.")


@hooks.command("version")
@click.option("--bundled", is_flag=True, help="Output only bundled version (for shell consumption)")
@click.option("--json", "json_output", is_flag=True, help="Full JSON output with all version info")
def hooks_version(bundled, json_output):
    """Show hook version information.

    Reports the bundled hooks version and installed versions.

    \\b
    Examples:
        bloon hooks version           # Human-readable output
        bloon hooks version --bundled # Just the version string
        bloon hooks version --json    # Full JSON with all info
    """
    project_hooks_dir = Path.cwd() / ".claude" / "hooks"
    global_hooks_dir = Path.home() / ".claude" / "hooks"

    project_version = get_hook_version(project_hooks_dir)
    global_version = get_hook_version(global_hooks_dir)

    if bundled:
        # Shell-friendly output: just the version string
        click.echo(BLOON_VERSION)
        return

    if json_output:
        result = {
            "bundled": BLOON_VERSION,
            "project": project_version,
            "global": global_version,
            "project_stale": project_version is not None and project_version != BLOON_VERSION,
            "global_stale": global_version is not None and global_version != BLOON_VERSION,
        }
        click.echo(json.dumps(result, indent=2))
        return

    # Human-readable output
    console.print(f"Bundled hooks version: [bold]{BLOON_VERSION}[/bold]")

    if project_version:
        if project_version == BLOON_VERSION:
            console.print(f"Project hooks: [green]{project_version}[/green] (current)")
        else:
            console.print(f"Project hooks: [yellow]{project_version}[/yellow] (stale)")
    else:
        console.print("Project hooks: [dim]not installed[/dim]")

    if global_version:
        if global_version == BLOON_VERSION:
            console.print(f"Global hooks: [green]{global_version}[/green] (current)")
        else:
            console.print(f"Global hooks: [yellow]{global_version}[/yellow] (stale)")
    else:
        console.print("Global hooks: [dim]not installed[/dim]")


@hooks.command("check")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def hooks_check(json_output):
    """Check for stale hooks.

    Compares installed hook versions against the bundled version
    and provides recommendations for updating.

    \\b
    Examples:
        bloon hooks check        # Human-readable output
        bloon hooks check --json # JSON output
    """
    project_hooks_dir = Path.cwd() / ".claude" / "hooks"
    global_hooks_dir = Path.home() / ".claude" / "hooks"

    def check_hooks_dir(hooks_dir: Path) -> dict:
        """Check all hooks in a directory for version info."""
        result = {
            "path": str(hooks_dir),
            "exists": hooks_dir.exists(),
            "hooks": {},
            "any_stale": False,
            "any_missing_marker": False,
        }

        if not hooks_dir.exists():
            return result

        for hook_file in HOOK_FILES:
            hook_path = hooks_dir / hook_file
            if not hook_path.exists():
                continue

            try:
                content = hook_path.read_text()
                match = re.search(r'^BLOON_HOOKS_VERSION="([^"]*)"', content, re.MULTILINE)
                if match:
                    version = match.group(1)
                    stale = version != BLOON_VERSION
                    result["hooks"][hook_file] = {
                        "version": version,
                        "stale": stale,
                    }
                    if stale:
                        result["any_stale"] = True
                else:
                    result["hooks"][hook_file] = {
                        "version": None,
                        "stale": None,
                    }
                    result["any_missing_marker"] = True
            except Exception:
                result["hooks"][hook_file] = {
                    "version": None,
                    "stale": None,
                    "error": "unreadable",
                }

        return result

    project_result = check_hooks_dir(project_hooks_dir)
    global_result = check_hooks_dir(global_hooks_dir)

    # Determine recommendation
    recommendation = None
    if project_result["any_stale"] or project_result["any_missing_marker"]:
        recommendation = "bloon hooks install --force"
    elif global_result["any_stale"] or global_result["any_missing_marker"]:
        recommendation = "bloon hooks install --global --force"

    if json_output:
        result = {
            "bundled_version": BLOON_VERSION,
            "project": project_result,
            "global": global_result,
            "recommendation": recommendation,
        }
        click.echo(json.dumps(result, indent=2))
        return

    # Human-readable output
    console.print(f"Bundled version: [bold]{BLOON_VERSION}[/bold]")
    console.print()

    def print_hooks_status(label: str, result: dict):
        console.print(f"[bold]{label}[/bold] ({result['path']}):")
        if not result["exists"]:
            console.print("  [dim]Not installed[/dim]")
            return

        if not result["hooks"]:
            console.print("  [dim]No hooks found[/dim]")
            return

        for hook_file, info in result["hooks"].items():
            version = info.get("version")
            stale = info.get("stale")
            if version is None:
                console.print(f"  {hook_file}: [yellow](no version marker)[/yellow]")
            elif stale:
                console.print(f"  {hook_file}: [yellow]{version}[/yellow] (stale)")
            else:
                console.print(f"  {hook_file}: [green]{version}[/green] (current)")

    print_hooks_status("Project hooks", project_result)
    console.print()
    print_hooks_status("Global hooks", global_result)

    if recommendation:
        console.print()
        console.print(f"[yellow]Recommendation:[/yellow] Run '{recommendation}' to update hooks.")


@hooks.command("list")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def hooks_list(json_output):
    """List available hooks.

    Shows all hook scripts that can be installed.
    """
    source_dir = get_hooks_source_dir()

    hooks_info = []
    for hook_file in HOOK_FILES:
        source_path = source_dir / hook_file
        info = {
            "name": hook_file,
            "exists": source_path.exists(),
        }
        if source_path.exists():
            # Read first comment line for description
            with open(source_path) as f:
                lines = f.readlines()
                for line in lines[1:5]:  # Skip shebang, check next few lines
                    if line.startswith("# ") and not line.startswith("# Bloon"):
                        info["description"] = line[2:].strip()
                        break
        hooks_info.append(info)

    if json_output:
        click.echo(json.dumps(hooks_info, indent=2))
        return

    console.print("[bold]Available bloon hooks:[/bold]")
    for hook in hooks_info:
        status = "[green]\u2713[/green]" if hook["exists"] else "[red]\u2717[/red]"
        desc = hook.get("description", "")
        console.print(f"  {status} {hook['name']}")
        if desc:
            console.print(f"      [dim]{desc}[/dim]")


@hooks.command("status")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def hooks_status(json_output):
    """Check hook installation status.

    Shows which hooks are installed in the current project,
    including version information.
    """
    project_dir = Path.cwd() / ".claude"
    global_dir = Path.home() / ".claude"

    def check_dir(dir_path: Path) -> dict:
        hooks_dir = dir_path / "hooks"
        settings_file = dir_path / "settings.json"

        result = {
            "path": str(dir_path),
            "exists": dir_path.exists(),
            "hooks_dir_exists": hooks_dir.exists(),
            "settings_exists": settings_file.exists(),
            "installed_hooks": [],
            "version": None,
            "bundled_version": BLOON_VERSION,
            "stale": None,
        }

        if hooks_dir.exists():
            for hook_file in HOOK_FILES:
                hook_path = hooks_dir / hook_file
                if hook_path.exists():
                    result["installed_hooks"].append(hook_file)

            # Get version from installed hooks
            version = get_hook_version(hooks_dir)
            result["version"] = version
            if version is not None:
                result["stale"] = version != BLOON_VERSION

        return result

    project_status = check_dir(project_dir)
    global_status = check_dir(global_dir)

    if json_output:
        click.echo(
            json.dumps(
                {
                    "project": project_status,
                    "global": global_status,
                },
                indent=2,
            )
        )
        return

    def print_status(label: str, status: dict):
        console.print(f"[bold]{label}:[/bold] {status['path']}")
        if not status["exists"]:
            console.print("  [dim]Not configured[/dim]")
            return

        if status["installed_hooks"]:
            installed_count = len(status["installed_hooks"])

            # Build version suffix
            version = status.get("version")
            if version is None:
                version_suffix = " (no version marker)"
                version_color = "yellow"
            elif status.get("stale"):
                version_suffix = f" (version: {version}, stale)"
                version_color = "yellow"
            else:
                version_suffix = f" (version: {version}, current)"
                version_color = "green"

            console.print(
                f"  [{version_color}]Hooks installed:[/{version_color}] "
                f"{installed_count}/{len(HOOK_FILES)}{version_suffix}"
            )
            for h in status["installed_hooks"]:
                console.print(f"    [dim]+ {h}[/dim]")
            missing = set(HOOK_FILES) - set(status["installed_hooks"])
            for h in missing:
                console.print(f"    [yellow]- {h}[/yellow]")
        else:
            console.print("  [yellow]No hooks installed[/yellow]")

        if status["settings_exists"]:
            console.print("  [green]settings.json:[/green] configured")
        else:
            console.print("  [yellow]settings.json:[/yellow] missing")

    print_status("Project", project_status)
    console.print()
    print_status("Global", global_status)


# =============================================================================
# Daemon management commands
# =============================================================================


@main.group()
def daemon():
    """Manage the artifact watcher daemon.

    The artifact watcher runs in the background via launchd, collecting
    markdown files from /tmp/ and attaching them to relevant tasks.
    """
    pass


@daemon.command("status")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def daemon_status(json_output):
    """Check if the artifact watcher daemon is running.

    \b
    Examples:
        bloon daemon status
        bloon daemon status --json
    """
    if sys.platform != "darwin":
        if json_output:
            click.echo(json.dumps({"error": "Daemon only supported on macOS"}))
        else:
            error_console.print("[red]Daemon is only supported on macOS[/red]")
        return

    plist_path = Path.home() / "Library" / "LaunchAgents" / LAUNCHD_PLIST

    result = {
        "installed": plist_path.exists(),
        "running": False,
        "plist_path": str(plist_path),
    }

    if plist_path.exists():
        # Check if loaded and running
        try:
            check = subprocess.run(
                ["launchctl", "list", "com.bloon.artifact-watcher"],
                capture_output=True,
                text=True,
            )
            result["running"] = check.returncode == 0
            if check.returncode == 0:
                # Parse PID from output
                lines = check.stdout.strip().split("\n")
                if lines:
                    parts = lines[-1].split()
                    if len(parts) >= 1 and parts[0] != "-":
                        result["pid"] = int(parts[0])
        except Exception:
            pass

    if json_output:
        click.echo(json.dumps(result, indent=2))
        return

    if not result["installed"]:
        console.print("[yellow]Artifact watcher not installed[/yellow]")
        console.print("[dim]Run: bloon hooks install --global[/dim]")
        return

    if result["running"]:
        pid_str = f" (PID: {result.get('pid', '?')})" if result.get("pid") else ""
        console.print(f"[green]Artifact watcher is running{pid_str}[/green]")
    else:
        console.print("[yellow]Artifact watcher is installed but not running[/yellow]")
        load_cmd = "launchctl load ~/Library/LaunchAgents/com.bloon.artifact-watcher.plist"
        console.print(f"[dim]Run: {load_cmd}[/dim]")


@daemon.command("logs")
@click.option("--lines", "-n", default=20, help="Number of lines to show (default: 20)")
@click.option("--follow", "-f", is_flag=True, help="Follow log output")
@click.option("--errors", "-e", is_flag=True, help="Show error log instead")
def daemon_logs(lines, follow, errors):
    """View artifact watcher logs.

    \b
    Examples:
        bloon daemon logs           # Last 20 lines
        bloon daemon logs -n 50     # Last 50 lines
        bloon daemon logs -f        # Follow log
        bloon daemon logs -e        # Show error log
    """
    log_name = "artifact-watcher.error.log" if errors else "artifact-watcher.log"
    log_file = Path.home() / ".bloon" / log_name

    if not log_file.exists():
        console.print(f"[dim]Log file not found: {log_file}[/dim]")
        console.print("[dim]The daemon may not have run yet.[/dim]")
        return

    if follow:
        # Use tail -f for following
        try:
            subprocess.run(["tail", "-f", str(log_file)])
        except KeyboardInterrupt:
            pass
    else:
        # Show last N lines
        try:
            result = subprocess.run(
                ["tail", f"-{lines}", str(log_file)],
                capture_output=True,
                text=True,
            )
            if result.stdout:
                console.print(result.stdout)
            else:
                console.print("[dim]Log is empty[/dim]")
        except Exception as e:
            error_console.print(f"[red]Error reading log: {e}[/red]")


@daemon.command("start")
def daemon_start():
    """Start the artifact watcher daemon.

    Loads the launchd plist if not already running.
    """
    if sys.platform != "darwin":
        error_console.print("[red]Daemon is only supported on macOS[/red]")
        return

    plist_path = Path.home() / "Library" / "LaunchAgents" / LAUNCHD_PLIST

    if not plist_path.exists():
        error_console.print("[red]Artifact watcher not installed[/red]")
        console.print("[dim]Run: bloon hooks install --global[/dim]")
        return

    result = subprocess.run(
        ["launchctl", "load", str(plist_path)],
        capture_output=True,
        text=True,
    )

    if result.returncode == 0:
        console.print("[green]Artifact watcher started[/green]")
    else:
        if "already loaded" in result.stderr.lower():
            console.print("[yellow]Artifact watcher is already running[/yellow]")
        else:
            error_console.print(f"[red]Failed to start: {result.stderr}[/red]")


@daemon.command("stop")
def daemon_stop():
    """Stop the artifact watcher daemon.

    Unloads the launchd plist.
    """
    if sys.platform != "darwin":
        error_console.print("[red]Daemon is only supported on macOS[/red]")
        return

    plist_path = Path.home() / "Library" / "LaunchAgents" / LAUNCHD_PLIST

    if not plist_path.exists():
        error_console.print("[red]Artifact watcher not installed[/red]")
        return

    result = subprocess.run(
        ["launchctl", "unload", str(plist_path)],
        capture_output=True,
        text=True,
    )

    if result.returncode == 0:
        console.print("[green]Artifact watcher stopped[/green]")
    else:
        if "could not find" in result.stderr.lower():
            console.print("[yellow]Artifact watcher was not running[/yellow]")
        else:
            error_console.print(f"[red]Failed to stop: {result.stderr}[/red]")


# =============================================================================
# Internal hook commands (called by shell hooks for efficiency)
# =============================================================================


@main.group()
def hook():
    """Internal commands for shell hooks.

    These commands consolidate multiple operations into single calls
    to reduce Python startup overhead during hook execution.

    Not intended for direct user use.
    """
    pass


@hook.command("session-start")
@click.option("--session-id", required=True, help="Claude Code session UUID")
@click.option("--task-id", help="Current task ID (from .claude/current-task)")
@click.option("--transcript", help="Path to transcript file")
@click.option("--model", help="Model name")
@click.option("--json", "json_output", is_flag=True, default=True, help="Output as JSON")
def hook_session_start(session_id, task_id, transcript, model, json_output):
    """Consolidated SessionStart hook data (internal).

    Returns all data needed by the SessionStart hook in a single call:
    - P0 critical tasks
    - Interrupted sessions
    - Queue state and next task
    - Current focus info
    - Parent task info
    - P1 suggestions for fresh start
    - Starts the session atomically

    This replaces 6-8 separate bloon invocations with one, reducing
    hook latency significantly.

    ALWAYS outputs valid JSON, even on errors (fail-open for hook reliability).
    """
    # Initialize result structure - always output valid JSON
    result = {
        "ok": True,
        "session_id": session_id,
        "task_id": None,
        "warnings": [],
        "p0_tasks": [],
        "interrupted_sessions": [],
        "queue": {
            "count": 0,
            "items": [],
            "next": None,
        },
        "focus": None,
        "parent": None,
        "p1_suggestions": [],
        "session_started": False,
    }

    try:
        from bloon.cli.common import get_db
        from bloon.db import (
            add_activity,
            create_session,
            get_comments,
            get_interrupted_sessions,
            get_task,
            list_tasks,
            queue_list,
            queue_next,
        )

        conn = get_db()

        # Track whether task was explicitly provided vs auto-detected
        task_from_arg = task_id is not None

        # NOTE: We do NOT fall back to get_current_task() here because:
        # 1. The shell hook already reads from $CWD/.claude/current-task (project-scoped)
        # 2. Python's get_current_task() uses Path.cwd() which may differ from hook's CWD
        # 3. This caused focus to "bleed" across projects (bl-185)
        # If shell hook didn't find a task, we shouldn't try to find one either.

        # Validate task exists if provided
        if task_id:
            task = get_task(conn, task_id)
            if task:
                result["task_id"] = task_id
                result["focus"] = {
                    "id": task["id"],
                    "title": task["title"],
                    "status": task["status"],
                    "project": task["project"],
                    "parent_id": task.get("parent_id"),
                    "notes": task.get("notes"),
                    "done_when": task.get("done_when"),
                }

                # Get parent info if subtask
                if task.get("parent_id"):
                    parent = get_task(conn, task["parent_id"])
                    if parent:
                        result["parent"] = {
                            "id": parent["id"],
                            "title": parent["title"],
                            "status": parent["status"],
                        }
            elif not task_from_arg:
                # Auto-detected task doesn't exist - add warning
                result["warnings"].append(
                    {
                        "code": "AUTO_TASK_NOT_FOUND",
                        "task_id": task_id,
                        "message": f"Auto-detected task {task_id} not found in database",
                    }
                )
                task_id = None  # Clear so we don't try to link session

        # Check for P0 tasks
        p0_tasks = list_tasks(conn, priority=0, status="open")
        result["p0_tasks"] = [
            {"id": t["id"], "title": t["title"], "project": t["project"]} for t in p0_tasks[:3]
        ]

        # Check for interrupted sessions
        interrupted = get_interrupted_sessions(conn)

        # If we have a current task, filter to that task's interrupted sessions
        if result["task_id"]:
            interrupted = [s for s in interrupted if s.get("task_id") == result["task_id"]]

        for sess in interrupted[:2]:
            session_info = {
                "session_id": sess["id"],
                "task_id": sess.get("task_id"),
                "started_at": sess["started_at"],
                "context_used_pct": sess.get("context_used_pct"),
            }

            # Add task context
            if sess.get("task_id"):
                int_task = get_task(conn, sess["task_id"])
                if int_task:
                    session_info["task"] = {
                        "id": int_task["id"],
                        "title": int_task["title"],
                        "done_when": int_task.get("done_when"),
                    }
                    # Get recent checkpoints
                    comments = get_comments(conn, sess["task_id"])
                    session_info["recent_comments"] = [
                        {"body": c["body"], "created_at": c["created_at"]} for c in comments[-3:]
                    ]

            result["interrupted_sessions"].append(session_info)

            # If no current task and we have an interrupted session, suggest resuming
            if not result["task_id"] and sess.get("task_id"):
                result["task_id"] = sess["task_id"]
                task = get_task(conn, sess["task_id"])
                if task:
                    result["focus"] = {
                        "id": task["id"],
                        "title": task["title"],
                        "status": task["status"],
                        "project": task["project"],
                        "parent_id": task.get("parent_id"),
                        "notes": task.get("notes"),
                        "done_when": task.get("done_when"),
                    }

        # Get queue state
        queue_items = queue_list(conn)
        result["queue"]["count"] = len(queue_items)
        result["queue"]["items"] = [
            {
                "task_id": item["task_id"],
                "title": item.get("title", ""),
                "position": item["position"],
            }
            for item in queue_items[:5]
        ]

        # Get next actionable task
        next_task = queue_next(conn)
        if next_task:
            result["queue"]["next"] = {
                "id": next_task["id"],
                "title": next_task["title"],
                "parent_id": next_task.get("parent_id"),
            }

        # P1 suggestions for fresh start (only if no focus, no P0, no interrupted, no queue)
        if (
            not result["task_id"]
            and not result["p0_tasks"]
            and not result["interrupted_sessions"]
            and result["queue"]["count"] == 0
        ):
            p1_tasks = list_tasks(conn, priority=1, status="open")
            result["p1_suggestions"] = [
                {"id": t["id"], "title": t["title"], "project": t["project"]} for t in p1_tasks[:3]
            ]

        # External PM sync check (bl-152)
        result["external_pm"] = None
        try:
            from bloon.config import get_project_from_cwd, get_project_settings
            from bloon.external_pm import (
                find_stale_shadows,
                get_external_pm_config,
                get_unshadowed_issues,
            )

            project = get_project_from_cwd()
            if project:
                settings = get_project_settings(project)
                pm_config = get_external_pm_config(settings)

                if pm_config:
                    # Only check "in_progress" issues for auto-sync
                    unshadowed_result = get_unshadowed_issues(conn, pm_config, "in_progress")
                    # Project-scoped stale check with bounded latency
                    stale_result = find_stale_shadows(conn, pm_config, project=project)

                    # Build result with error info if applicable
                    pm_result = {
                        "project": project,
                        "pm_type": pm_config.pm_type,
                    }

                    if unshadowed_result.success:
                        pm_result["unshadowed_count"] = len(unshadowed_result.issues)
                        pm_result["unshadowed"] = [
                            {"id": i.id, "title": i.title[:60]}
                            for i in unshadowed_result.issues[:5]
                        ]
                    else:
                        pm_result["unshadowed_error"] = unshadowed_result.error_type

                    pm_result["stale_count"] = len(stale_result.stale)
                    pm_result["stale"] = [
                        {"task_id": t[0], "external_id": t[1]} for t in stale_result.stale[:3]
                    ]
                    if stale_result.skipped_count > 0:
                        pm_result["stale_skipped"] = stale_result.skipped_count

                    # Only include if there's something to report
                    if (
                        unshadowed_result.issues
                        or stale_result.stale
                        or not unshadowed_result.success
                        or stale_result.error
                    ):
                        result["external_pm"] = pm_result
        except Exception:
            # Don't let external PM errors break the hook
            pass

        # Start the session
        try:
            sess = create_session(
                conn,
                session_id=session_id,
                task_id=result["task_id"],
                transcript_path=transcript or None,  # Normalize "" to None
                model=model or None,  # Normalize "" to None
            )

            # Log work event if task is linked
            if result["task_id"]:
                add_activity(
                    conn,
                    result["task_id"],
                    "started",
                    session_id=session_id,
                    note="Session started",
                )
            conn.commit()

            result["session_started"] = True
        except Exception as e:
            result["session_error"] = str(e)

    except Exception as e:
        # Top-level catch: always emit valid JSON for hook reliability
        result["ok"] = False
        result["error"] = str(e)

    click.echo(json.dumps(result, indent=2))


@hook.command("alignment-update")
@click.option("--task-id", help="Current task ID (from .claude/current-task)")
@click.option("--json", "json_output", is_flag=True, default=True, help="Output as JSON")
def hook_alignment_update(task_id, json_output):
    """Lightweight alignment update for PostToolUse hooks (internal).

    Updates session-state.json with current alignment based on drift detection.
    Designed to be fast (< 1 second) for use in PostToolUse hooks.

    This enables the status line to show dynamic alignment icons:
    - 🟢 on_track: Recent activity, focused
    - 🟡 uncertain: Single warning signal
    - 🔴 drifting: Multiple warning signals
    - ⚪ unknown: No focus set

    ALWAYS outputs valid JSON, even on errors (fail-open for hook reliability).

    NOTE: The shell hooks should pass --task-id explicitly since Python's cwd
    may differ from the hook's CWD (bl-185).
    """
    result = {
        "ok": True,
        "alignment": "unknown",
        "focus_task_id": None,
        "signals": [],
    }

    try:
        from bloon.cli.common import get_db
        from bloon.drift import update_drift_state

        # NOTE: We do NOT fall back to get_current_task() here because:
        # 1. The shell hook should read from $CWD/.claude/current-task (project-scoped)
        # 2. Python's get_current_task() uses Path.cwd() which may differ from hook's CWD
        # 3. This caused focus to "bleed" across projects (bl-185)
        focus_id = task_id
        result["focus_task_id"] = focus_id

        if focus_id:
            # Get DB connection for activity queries
            conn = get_db()

            # Run lightweight drift detection and update session state
            drift_result = update_drift_state(focus_id, conn, max_idle_minutes=30)

            result["alignment"] = drift_result.get("alignment", "unknown")
            result["signals"] = drift_result.get("signals", [])
            result["drifting"] = drift_result.get("drifting", False)
        else:
            # No focus - set alignment to unknown
            from bloon.cli.common import update_session_state

            update_session_state(alignment="unknown")
            result["alignment"] = "unknown"

    except Exception as e:
        # Fail-open: always emit valid JSON for hook reliability
        result["ok"] = False
        result["error"] = str(e)

    click.echo(json.dumps(result, indent=2))
