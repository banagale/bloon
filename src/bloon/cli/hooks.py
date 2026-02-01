"""Bloon CLI - Hooks management commands."""

import importlib.resources
import json
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import click

from bloon.cli.common import console, error_console
from bloon.cli.main import main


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
        if sys.version_info >= (3, 11):
            files = importlib.resources.files("bloon") / "hooks"
            return Path(str(files))
        else:
            # Fallback for older Python
            import pkg_resources
            return Path(pkg_resources.resource_filename("bloon", "hooks"))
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
                    result["hooks"][hook_type].append({
                        **hook_entry,
                        "hooks": new_hooks,
                    })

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
@click.option("--global", "use_global", is_flag=True, help="Install to ~/.claude/ instead of project")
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

    # Copy hook files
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
            shutil.copy2(source_path, target_path)
            # Make executable
            target_path.chmod(target_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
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
        console.print(f"[yellow]Skipped {len(skipped)} existing hook(s)[/yellow] (use --force to overwrite)")
        for h in skipped:
            console.print(f"  [dim]~ {h}[/dim]")

    if settings_created:
        console.print(f"[green]Created[/green] {settings_file}")
    elif settings_merged:
        console.print(f"[green]Updated[/green] {settings_file}")

    # Report daemon status
    if daemon_result:
        if daemon_result.get("installed") and daemon_result.get("loaded"):
            console.print(f"[green]Installed artifact watcher daemon[/green]")
        elif daemon_result.get("skipped"):
            console.print(f"[yellow]Artifact watcher daemon already installed[/yellow] (use --force to reinstall)")
        elif daemon_result.get("installed"):
            console.print(f"[yellow]Installed artifact watcher daemon[/yellow] (failed to load)")

    # Report git hook status
    if use_git:
        if git_hook_result.get("installed"):
            console.print(f"[green]Installed git post-commit hook[/green] to {git_hook_result.get('path', '.git/hooks/post-commit')}")
        elif git_hook_result.get("skipped"):
            console.print(f"[yellow]Git hook already exists[/yellow] (use --force to overwrite)")
        elif git_hook_result.get("not_git"):
            console.print(f"[yellow]Not a git repository[/yellow] - skipping git hook")

    if errors:
        for err in errors:
            error_console.print(f"[red]Error:[/red] {err}")
        sys.exit(1)

    if not installed and not skipped:
        console.print("[dim]No hooks to install[/dim]")
    else:
        console.print()
        console.print("[green]Done![/green] Restart Claude Code for hooks to take effect.")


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

    Shows which hooks are installed in the current project.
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
        }

        if hooks_dir.exists():
            for hook_file in HOOK_FILES:
                hook_path = hooks_dir / hook_file
                if hook_path.exists():
                    result["installed_hooks"].append(hook_file)

        return result

    project_status = check_dir(project_dir)
    global_status = check_dir(global_dir)

    if json_output:
        click.echo(json.dumps({
            "project": project_status,
            "global": global_status,
        }, indent=2))
        return

    def print_status(label: str, status: dict):
        console.print(f"[bold]{label}:[/bold] {status['path']}")
        if not status["exists"]:
            console.print("  [dim]Not configured[/dim]")
            return

        if status["installed_hooks"]:
            console.print(f"  [green]Hooks installed:[/green] {len(status['installed_hooks'])}/{len(HOOK_FILES)}")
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
