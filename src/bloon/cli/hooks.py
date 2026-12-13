"""Bloon CLI - Hooks management commands."""

import copy
import importlib.resources
import json
import os
import re
import shlex
import shutil
import stat
import sys
from pathlib import Path

import click
from rich.markup import escape

from bloon import __version__ as BLOON_VERSION
from bloon.cli.common import console, error_console
from bloon.cli.main import main
from bloon.identity import CLAIM_FIELDS

# =============================================================================
# Constants
# =============================================================================

HOOK_FILES = [
    "bloon-session-start.sh",
    "bloon-session-end.sh",
    "bloon-statusline.sh",
    "bloon-precompact.sh",
]

# Hook scripts bloon used to ship. A handler that still names one is bloon's,
# so `hooks install` removes it, and `hooks status`/`check` report it as
# retired rather than counting it as part of the installed set.
#
# bloon-prompt-detect.sh (UserPromptSubmit) set focus whenever a task ID
# appeared in a prompt, including machine-written ones such as background-agent
# notifications, and misattributed work across sessions and projects.
RETIRED_HOOK_FILES = frozenset(
    {
        "bloon-prompt-detect.sh",
        "bloon-artifact-watch.sh",
        "bloon-checkpoint.sh",
        "bloon-frontmatter-inject.sh",
        "bloon-session-wrap.sh",
        "bloon-subagent-start.sh",
        "bloon-subagent-stop.sh",
    }
)


# =============================================================================
# Helper functions
# =============================================================================


def get_hooks_source_dir() -> Path:
    """Get the source directory for bundled hook files.

    Returns the absolute path to the hooks directory, which can be used
    directly in settings.json.
    """
    # Use importlib.resources to find bundled hooks
    try:
        files = importlib.resources.files("bloon") / "hooks"
        path = Path(str(files)).resolve()
        if path.exists():
            return path
    except Exception:
        pass

    # Development fallback - look relative to this file
    # cli/hooks.py -> cli/ -> bloon/
    cli_path = Path(__file__).parent.parent
    hooks_path = cli_path / "hooks"
    if hooks_path.exists():
        return hooks_path.resolve()
    raise click.ClickException("Could not find bundled hooks directory")


def generate_settings_for_source_hooks(source_dir: Path) -> dict:
    """Generate settings.json content with paths pointing to source hooks.

    Instead of copying hooks, settings.json points directly to
    the bloon package's hook scripts using absolute paths.

    Commands use 'bash <scriptpath>' format to ensure hooks work even if
    the .sh files don't have executable bit set after pip install.

    Args:
        source_dir: Absolute path to bloon's hooks directory

    Returns:
        dict suitable for merging into settings.json
    """
    hooks_path = shlex.quote(str(source_dir))

    return {
        "statusLine": {
            "type": "command",
            "command": f"/bin/bash {hooks_path}/bloon-statusline.sh",
            "padding": 0,
        },
        "hooks": {
            "SessionStart": [
                {
                    "matcher": "startup|resume",
                    "hooks": [
                        {
                            "type": "command",
                            "command": f"/bin/bash {hooks_path}/bloon-session-start.sh",
                            "statusMessage": "Starting bloon session tracking...",
                        }
                    ],
                }
            ],
            "SessionEnd": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": f"/bin/bash {hooks_path}/bloon-session-end.sh",
                        }
                    ]
                }
            ],
            "PreCompact": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": f"/bin/bash {hooks_path}/bloon-precompact.sh",
                        }
                    ]
                }
            ],
        },
    }


# Derive set of known bloon hook basenames for robust detection
HOOK_BASENAMES = frozenset(HOOK_FILES)


# Interpreters whose first non-option argument is the script they run, mapped
# to the flags that mean "the code is inline or a module, not a script file".
_SHELL_INLINE = frozenset({"-c", "-s"})
SCRIPT_INTERPRETERS: dict[str, frozenset[str]] = {
    "bash": _SHELL_INLINE,
    "sh": _SHELL_INLINE,
    "zsh": _SHELL_INLINE,
    "dash": _SHELL_INLINE,
    "ksh": _SHELL_INLINE,
    "python": frozenset({"-c", "-m"}),
    "python3": frozenset({"-c", "-m"}),
    "node": frozenset({"-e", "--eval", "-p", "--print"}),
    "perl": frozenset({"-e", "-E"}),
    "ruby": frozenset({"-e"}),
}
_VERSIONED_PYTHON = re.compile(r"^python3\.\d+$")
_ENV_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_VAR_REFERENCE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
# `uv run` options that consume the following token as their value.
_UV_RUN_VALUE_OPTIONS = frozenset(
    {
        "--with",
        "--with-editable",
        "--with-requirements",
        "--python",
        "-p",
        "--project",
        "--directory",
        "--package",
        "--extra",
        "--group",
        "--env-file",
        "--index",
        "--default-index",
    }
)


def _interpreter_inline_flags(token: str) -> frozenset[str] | None:
    """Return the inline-code flags for an interpreter, or None if not one."""
    name = Path(token).name
    if _VERSIONED_PYTHON.match(name):
        name = "python3"
    return SCRIPT_INTERPRETERS.get(name)


def hook_command_target(command: str) -> str | None:
    """Return the file a hook command executes, as written in settings.json.

    A configured command is a shell command line, not a path. This skips
    leading ``VAR=value`` assignments, an ``env`` wrapper, and ``uv run``
    (with its options), then:

    - if argv[0] is an interpreter (bash, sh, zsh, python, ...), returns the
      script argument after the interpreter's own flags;
    - otherwise returns argv[0], the program itself.

    Returns None when there is no file to validate: an empty or unparseable
    command, or inline code (``bash -c '...'``, ``python -m pkg``).
    """
    if not command:
        return None
    try:
        tokens = shlex.split(command)
    except ValueError:
        return None

    i = 0
    while i < len(tokens) and _ENV_ASSIGNMENT.match(tokens[i]):
        i += 1
    if i < len(tokens) and Path(tokens[i]).name == "env":
        i += 1
        while i < len(tokens) and (tokens[i].startswith("-") or _ENV_ASSIGNMENT.match(tokens[i])):
            i += 1
    if i + 1 < len(tokens) and Path(tokens[i]).name == "uv" and tokens[i + 1] == "run":
        i += 2
        while i < len(tokens) and tokens[i].startswith("-"):
            option = tokens[i]
            i += 1
            if option in _UV_RUN_VALUE_OPTIONS:
                i += 1
    if i >= len(tokens):
        return None

    inline_flags = _interpreter_inline_flags(tokens[i])
    if inline_flags is None:
        return tokens[i]

    i += 1
    while i < len(tokens) and tokens[i].startswith("-"):
        option = tokens[i]
        if option == "--":
            i += 1
            break
        if option in inline_flags or (
            inline_flags is _SHELL_INLINE
            and not option.startswith("--")
            and any(flag[1:] in option[1:] for flag in inline_flags)
        ):
            return None
        i += 1
    return tokens[i] if i < len(tokens) else None


def is_retired_bloon_hook_command(command: str) -> bool:
    """Check if the executed script is a hook Bloon no longer ships."""
    target = hook_command_target(command)
    return target is not None and Path(target).name in RETIRED_HOOK_FILES


def is_bloon_hook_command(command: str) -> bool:
    """Check if the executed script is a current or retired Bloon hook."""
    target = hook_command_target(command)
    return target is not None and Path(target).name in (HOOK_BASENAMES | RETIRED_HOOK_FILES)


def expand_hook_target(target: str, variables: dict[str, str] | None = None) -> str:
    """Expand ``$VAR``/``${VAR}`` and ``~`` in a hook target.

    ``variables`` override the process environment. Unknown variables are
    left in place, so a path that depends on them will not resolve.
    """
    values = {**os.environ, **(variables or {})}

    def _substitute(match: re.Match) -> str:
        name = match.group(1) or match.group(2)
        return values.get(name, match.group(0))

    return os.path.expanduser(_VAR_REFERENCE.sub(_substitute, target))


def check_hook_command(command: str, variables: dict[str, str] | None = None) -> dict:
    """Validate the file a configured hook command runs.

    Returns ``{"target": <expanded target or None>, "valid": bool}``. A target
    with a slash must exist on disk; a bare program name must be on PATH. A
    command with nothing to validate (inline code) is valid with no target.
    """
    target = hook_command_target(command)
    if target is None:
        return {"target": None, "valid": True}
    expanded = expand_hook_target(target, variables)
    if "/" not in expanded:
        found = shutil.which(expanded)
        return {"target": found or expanded, "valid": found is not None}
    return {"target": expanded, "valid": Path(expanded).exists()}


def hook_source_dir(command: str, variables: dict[str, str] | None = None) -> str | None:
    """Return the directory holding the bloon hook script a command runs."""
    target = hook_command_target(command)
    if target is None or Path(target).name not in HOOK_BASENAMES:
        return None
    return str(Path(expand_hook_target(target, variables)).parent)


def _hook_check_variables() -> dict[str, str]:
    """Variables Claude Code provides to hook commands, for path expansion."""
    return {"CLAUDE_PROJECT_DIR": os.environ.get("CLAUDE_PROJECT_DIR", str(Path.cwd()))}


def merge_settings(target: dict, source: dict, replace_bloon_hooks: bool = True) -> dict:
    """Deep merge source into target, with special handling for bloon hooks.

    Args:
        target: Existing settings dict
        source: New settings to merge in
        replace_bloon_hooks: If True, replace existing bloon hooks instead of
            appending (idempotent updates). Bloon handlers
            under hook types the source no longer generates are removed too,
            so dropping a hook from the generator also uninstalls it.
            Handlers that are not bloon's are always kept.

    Returns:
        Merged settings dict (deep copy, does not mutate inputs)
    """
    result = copy.deepcopy(target)

    if replace_bloon_hooks and "hooks" in source and isinstance(result.get("hooks"), dict):
        for hook_type in list(result["hooks"]):
            if hook_type in source["hooks"]:
                continue  # Handled below: bloon handlers are replaced in place
            entries = result["hooks"][hook_type]
            if not isinstance(entries, list):
                continue
            kept_entries = []
            for entry in entries:
                hooks_list = entry.get("hooks", []) if isinstance(entry, dict) else []
                if not hooks_list:
                    kept_entries.append(entry)
                    continue
                kept = [h for h in hooks_list if not is_bloon_hook_command(h.get("command", ""))]
                if kept:
                    kept_entries.append({**entry, "hooks": kept})
            if kept_entries:
                result["hooks"][hook_type] = kept_entries
            else:
                del result["hooks"][hook_type]

    # Merge statusLine (source wins if present)
    if "statusLine" in source:
        result["statusLine"] = source["statusLine"]

    # Merge hooks
    if "hooks" in source:
        if "hooks" not in result:
            result["hooks"] = {}

        for hook_type, source_entries in source["hooks"].items():
            if hook_type not in result["hooks"]:
                result["hooks"][hook_type] = []

            # If replacing bloon hooks, first remove existing bloon hooks for this type
            if replace_bloon_hooks:
                filtered_entries = []
                for entry in result["hooks"][hook_type]:
                    filtered_hooks = []
                    for hook in entry.get("hooks", []):
                        cmd = hook.get("command", "")
                        if not is_bloon_hook_command(cmd):
                            filtered_hooks.append(hook)
                    if filtered_hooks:
                        filtered_entries.append({**entry, "hooks": filtered_hooks})
                    elif not entry.get("hooks"):
                        # Entry had no hooks array, keep it
                        filtered_entries.append(entry)
                result["hooks"][hook_type] = filtered_entries

            # Now add source hooks, avoiding duplicates by exact command match
            existing_commands = set()
            for entry in result["hooks"][hook_type]:
                for hook in entry.get("hooks", []):
                    existing_commands.add(hook.get("command", ""))

            for source_entry in source_entries:
                new_hooks = []
                for hook in source_entry.get("hooks", []):
                    if hook.get("command", "") not in existing_commands:
                        new_hooks.append(hook)
                        existing_commands.add(hook.get("command", ""))
                if new_hooks:
                    result["hooks"][hook_type].append({**source_entry, "hooks": new_hooks})

            # Clean up empty hook type arrays
            if not result["hooks"][hook_type]:
                del result["hooks"][hook_type]

        # Clean up empty hooks dict
        if not result["hooks"]:
            del result["hooks"]

    return result


def _same_path(a: str | Path, b: str | Path) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return str(a) == str(b)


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
        # The packaged script sources a sibling library. Keep that relationship
        # intact when Git calls the hook from its own hooks directory.
        target_path.write_text(
            f'#!/bin/bash\nexec /bin/bash {shlex.quote(str(source_path))} "$@"\n'
        )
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


def backup_settings(settings_file: Path) -> Path | None:
    """Create a timestamped backup of settings.json.

    Returns the backup path, or None if backup failed.
    """
    if not settings_file.exists():
        return None

    from datetime import datetime

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_name = f"settings-backup-bloon-{timestamp}.json"
    backup_path = settings_file.parent / backup_name

    try:
        shutil.copy2(settings_file, backup_path)
        return backup_path
    except Exception:
        return None


def has_non_bloon_statusline(settings: dict) -> bool:
    """Check if settings has a statusLine that's not from bloon."""
    if "statusLine" not in settings:
        return False

    statusline = settings["statusLine"]
    command = statusline.get("command", "")

    # Check if it's a bloon statusline
    return not is_bloon_hook_command(command)


def cleanup_copied_hooks(target_dir: Path) -> list[str]:
    """Remove old copied bloon hook files from .claude/hooks/.

    NOTE: This function is intentionally not called during install.
    Cleanup of old copied hooks is manual. This function is retained
    for potential future 'bloon hooks cleanup' CLI command.

    Returns list of removed file paths.
    """
    removed = []
    hooks_dir = target_dir / "hooks"
    if not hooks_dir.exists():
        return removed

    for hook_file in hooks_dir.glob("bloon-*.sh"):
        try:
            hook_file.unlink()
            removed.append(str(hook_file))
        except Exception:
            pass

    # Remove hooks dir if empty
    try:
        if hooks_dir.exists() and not any(hooks_dir.iterdir()):
            hooks_dir.rmdir()
    except Exception:
        pass

    return removed


@hooks.command("install")
@click.option(
    "--project",
    "use_project",
    is_flag=True,
    help="Install to current project instead of globally",
)
@click.option(
    "--global",
    "use_global",
    is_flag=True,
    help="Install globally (the default; accepted for compatibility)",
)
@click.option("--git", "use_git", is_flag=True, help="Also install git post-commit hook")
@click.option("--force", is_flag=True, help="Force update even if already configured")
@click.option(
    "--replace-statusline",
    is_flag=True,
    help="Replace existing non-bloon statusLine configuration",
)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def hooks_install(use_project, use_global, use_git, force, replace_statusline, json_output):
    """Configure bloon hooks in settings.json.

    Updates settings.json to reference hook scripts directly from the bloon
    package. No files are copied - hooks run from their source location.

    This is idempotent: running multiple times always converges to the
    correct state, updating any stale paths to the current bloon location.

    By default, installs globally to ~/.claude/settings.json so hooks work
    across all projects. Use --project for per-project installation. The
    --global flag is accepted for compatibility and simply requests the
    default global behavior.

    Existing Bloon handlers in the selected settings file are reconciled.

    Use --git to also install a git post-commit hook that automatically
    logs commits to the currently focused task.

    If an existing statusLine is configured (not from bloon), you must pass
    --replace-statusline to overwrite it.

    A backup of settings.json is created before any modifications.

    \b
    Examples:
        bloon hooks install                    # Install globally (recommended)
        bloon hooks install --global           # Same as above (compatibility alias)
        bloon hooks install --project          # Install to current project only
        bloon hooks install --git              # Also install git hook
        bloon hooks install --force            # Force update settings
        bloon hooks install --replace-statusline  # Replace existing statusLine
    """
    # --global is a compatibility alias for the default (global) behavior. It is
    # a no-op on its own, but flag it as contradictory when paired with --project
    # rather than silently guessing which scope the caller meant.
    if use_project and use_global:
        raise click.UsageError("--global and --project are mutually exclusive")

    # Determine target directory (default to global)
    if use_project:
        target_dir = Path.cwd() / ".claude"
    else:
        target_dir = Path.home() / ".claude"

    settings_file = target_dir / "settings.json"

    # Get source hooks directory (absolute path)
    source_dir = get_hooks_source_dir()

    errors = []
    backup_path = None

    # Ensure target directory exists
    target_dir.mkdir(parents=True, exist_ok=True)

    # Generate settings with source paths
    new_settings = generate_settings_for_source_hooks(source_dir)

    settings_merged = False
    settings_created = False
    hooks_updated = False

    try:
        if settings_file.exists():
            with open(settings_file) as f:
                existing_settings = json.load(f)

            # Check for existing non-bloon statusLine
            if has_non_bloon_statusline(existing_settings) and not replace_statusline:
                existing_cmd = existing_settings.get("statusLine", {}).get("command", "")
                if json_output:
                    result = {
                        "error": "existing_statusline",
                        "message": "Existing statusLine found. Use --replace-statusline.",
                        "existing_statusline": existing_cmd,
                    }
                    click.echo(json.dumps(result, indent=2))
                else:
                    error_console.print("[red]Error:[/red] Existing statusLine found:")
                    error_console.print(f"  [dim]{existing_cmd}[/dim]")
                    error_console.print()
                    error_console.print("To replace it with bloon's statusLine, run:")
                    error_console.print("  [bold]bloon hooks install --replace-statusline[/bold]")
                sys.exit(1)

            # Create backup before modifying
            backup_path = backup_settings(settings_file)

            merged = merge_settings(existing_settings, new_settings, replace_bloon_hooks=True)

            # Check if anything changed
            if merged != existing_settings or force:
                with open(settings_file, "w") as f:
                    json.dump(merged, f, indent=2)
                    f.write("\n")
                settings_merged = True
                hooks_updated = True
        else:
            with open(settings_file, "w") as f:
                json.dump(new_settings, f, indent=2)
                f.write("\n")
            settings_created = True
            hooks_updated = True
    except Exception as e:
        errors.append(f"Failed to update settings.json: {e}")

    # Install git post-commit hook if requested
    git_hook_result = {"installed": False, "skipped": False}
    if use_git:
        git_hook_result = install_git_hook(source_dir, force)
        if git_hook_result.get("error"):
            errors.append(f"Git hook: {git_hook_result['error']}")

    result = {
        "target_dir": str(target_dir),
        "source_dir": str(source_dir),
        "hooks_updated": hooks_updated,
        "settings_merged": settings_merged,
        "settings_created": settings_created,
        "settings_backup": str(backup_path) if backup_path else None,
        "git_hook_installed": git_hook_result.get("installed", False),
        "git_hook_skipped": git_hook_result.get("skipped", False),
        "errors": errors,
    }

    if json_output:
        click.echo(json.dumps(result, indent=2))
        return

    # Human-readable output
    if backup_path:
        console.print(f"[dim]Backup created:[/dim] {backup_path}")

    if settings_created:
        console.print(f"[green]Created[/green] {settings_file}")
        console.print(f"  [dim]Hooks point to: {source_dir}[/dim]")
    elif settings_merged and hooks_updated:
        console.print(f"[green]Updated[/green] {settings_file}")
        console.print(f"  [dim]Hooks point to: {source_dir}[/dim]")
    elif settings_merged:
        console.print(f"[dim]Settings already configured[/dim] ({settings_file})")
    else:
        console.print(f"[dim]No changes needed[/dim] - hooks already point to {source_dir}")

    # Report git hook status
    if use_git:
        if git_hook_result.get("installed"):
            hook_path = git_hook_result.get("path", ".git/hooks/post-commit")
            console.print(f"[green]Installed git post-commit hook[/green] to {hook_path}")
        elif git_hook_result.get("skipped"):
            console.print("[yellow]Git hook already exists[/yellow] (use --force to overwrite)")
        elif git_hook_result.get("not_git"):
            console.print("[yellow]Not a git repository[/yellow] - skipping git hook")

    if errors:
        for err in errors:
            error_console.print(f"[red]Error:[/red] {err}")
        sys.exit(1)

    if hooks_updated or git_hook_result.get("installed"):
        console.print()
        console.print("[green]Done![/green] Restart Claude Code for hooks to take effect.")


@hooks.command("version")
@click.option("--bundled", is_flag=True, help="Output only bundled version (for shell consumption)")
@click.option("--json", "json_output", is_flag=True, help="Full JSON output with all version info")
def hooks_version(bundled, json_output):
    """Show hook version information.

    With source-path hooks, there's only one version - the bloon
    package version. Hooks always run from source, so they're always current.

    \\b
    Examples:
        bloon hooks version           # Human-readable output
        bloon hooks version --bundled # Just the version string
        bloon hooks version --json    # Full JSON with all info
    """
    if bundled:
        # Shell-friendly output: just the version string
        click.echo(BLOON_VERSION)
        return

    # Get source hooks directory
    try:
        source_dir = get_hooks_source_dir()
        source_version = get_hook_version(source_dir)
    except Exception:
        source_dir = None
        source_version = None

    if json_output:
        result = {
            "version": BLOON_VERSION,
            "source_dir": str(source_dir) if source_dir else None,
            "source_version": source_version,
        }
        click.echo(json.dumps(result, indent=2))
        return

    # Human-readable output
    console.print(f"Bloon version: [bold]{BLOON_VERSION}[/bold]")
    if source_dir:
        console.print(f"[dim]Source hooks: {source_dir}[/dim]")
    console.print()
    console.print("[dim]Hooks run directly from source, so they're always current.[/dim]")


def _print_retired_hooks(retired: list[dict]) -> None:
    """Name each installed handler for a hook bloon no longer ships."""
    if not retired:
        return
    console.print("  [yellow]Retired bloon hook(s) still installed:[/yellow]")
    for item in retired:
        console.print(f"    [dim]{escape(item['type'])}: {escape(item['command'])}[/dim]")


@hooks.command("check")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def hooks_check(json_output):
    """Check hook configuration in settings.json.

    With source-path hooks, staleness is not a concern since hooks
    always run from source. This command verifies that settings.json is
    configured correctly and that the script each hook command runs exists.
    Commands are parsed as command lines: for '/bin/bash <script>' (or sh,
    zsh, python, uv run, ...) the script argument is checked, with ~ and
    $VARS such as $CLAUDE_PROJECT_DIR expanded.

    \\b
    Examples:
        bloon hooks check        # Human-readable output
        bloon hooks check --json # JSON output
    """
    project_settings = Path.cwd() / ".claude" / "settings.json"
    global_settings = Path.home() / ".claude" / "settings.json"
    variables = _hook_check_variables()

    def check_settings(settings_path: Path, label: str) -> dict:
        """Check settings.json for bloon hook configuration."""
        result = {
            "path": str(settings_path),
            "exists": settings_path.exists(),
            "configured": False,
            "hooks_count": 0,
            "source_dir": None,
            "paths_valid": True,
            "invalid_paths": [],
            "has_statusline": False,
            "retired_hooks": [],
        }

        if not settings_path.exists():
            return result

        try:
            with open(settings_path) as f:
                settings = json.load(f)
        except Exception as e:
            result["error"] = f"Failed to read: {e}"
            return result

        # Check statusLine
        if "statusLine" in settings:
            cmd = settings["statusLine"].get("command", "")
            if is_bloon_hook_command(cmd):
                result["has_statusline"] = True
                result["source_dir"] = hook_source_dir(cmd, variables)
                checked = check_hook_command(cmd, variables)
                if not checked["valid"]:
                    result["paths_valid"] = False
                    result["invalid_paths"].append(checked["target"])

        # Check hooks
        if "hooks" in settings:
            for hook_type, entries in settings["hooks"].items():
                for entry in entries:
                    for hook in entry.get("hooks", []):
                        cmd = hook.get("command", "")
                        if is_retired_bloon_hook_command(cmd):
                            result["retired_hooks"].append({"type": hook_type, "command": cmd})
                        elif is_bloon_hook_command(cmd):
                            result["hooks_count"] += 1
                            if not result["source_dir"]:
                                result["source_dir"] = hook_source_dir(cmd, variables)
                            checked = check_hook_command(cmd, variables)
                            if not checked["valid"]:
                                result["paths_valid"] = False
                                if checked["target"] not in result["invalid_paths"]:
                                    result["invalid_paths"].append(checked["target"])

        result["configured"] = result["hooks_count"] > 0 or result["has_statusline"]
        return result

    project_result = check_settings(project_settings, "Project")
    global_result = check_settings(global_settings, "Global")

    # Determine issues and recommendations
    issues = []
    recommendation = None

    if not project_result["configured"] and not global_result["configured"]:
        issues.append("No bloon hooks configured")
        recommendation = "bloon hooks install"
    elif project_result["configured"] and not project_result["paths_valid"]:
        issues.append("Project hook paths are invalid")
        recommendation = "bloon hooks install --project --force"
    elif global_result["configured"] and not global_result["paths_valid"]:
        issues.append("Global hook paths are invalid")
        recommendation = "bloon hooks install --force"

    # A retired handler still runs until something removes it; reinstalling does.
    if project_result["retired_hooks"]:
        issues.append("Project settings still run a retired bloon hook")
        recommendation = recommendation or "bloon hooks install --project"
    if global_result["retired_hooks"]:
        issues.append("Global settings still run a retired bloon hook")
        recommendation = recommendation or "bloon hooks install"

    if json_output:
        result = {
            "version": BLOON_VERSION,
            "project": project_result,
            "global": global_result,
            "issues": issues,
            "recommendation": recommendation,
        }
        click.echo(json.dumps(result, indent=2))
        return

    # Human-readable output
    console.print(f"Bloon version: [bold]{BLOON_VERSION}[/bold]")
    console.print()

    def print_check_result(label: str, result: dict):
        console.print(f"[bold]{label}[/bold] ({result['path']}):")
        if not result["exists"]:
            console.print("  [dim]settings.json not found[/dim]")
            return

        if result.get("error"):
            console.print(f"  [red]Error: {result['error']}[/red]")
            return

        _print_retired_hooks(result["retired_hooks"])

        if not result["configured"]:
            console.print("  [dim]No bloon hooks configured[/dim]")
            return

        # Show configuration status
        status_parts = []
        if result["has_statusline"]:
            status_parts.append("statusLine")
        if result["hooks_count"] > 0:
            status_parts.append(f"{result['hooks_count']} hook(s)")

        if result["paths_valid"]:
            console.print(f"  [green]Configured:[/green] {', '.join(status_parts)}")
        else:
            console.print(f"  [yellow]Configured:[/yellow] {', '.join(status_parts)}")
            console.print("  [red]Invalid paths:[/red]")
            for path in result["invalid_paths"][:3]:
                console.print(f"    [dim]{path}[/dim]")

        if result["source_dir"]:
            console.print(f"  [dim]Source: {result['source_dir']}[/dim]")

    print_check_result("Project", project_result)
    console.print()
    print_check_result("Global", global_result)

    if issues:
        console.print()
        for issue in issues:
            console.print(f"[yellow]Issue:[/yellow] {issue}")

    if recommendation:
        console.print()
        console.print(f"[yellow]Recommendation:[/yellow] Run '{recommendation}'")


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

    Shows whether hooks are configured in settings.json and
    the source path they point to. With source-path hooks, there are
    no copied files to check.
    """
    project_dir = Path.cwd() / ".claude"
    global_dir = Path.home() / ".claude"
    variables = _hook_check_variables()

    def check_dir(dir_path: Path) -> dict:
        settings_file = dir_path / "settings.json"

        result = {
            "path": str(dir_path),
            "exists": dir_path.exists(),
            "settings_exists": settings_file.exists(),
            "configured": False,
            "hooks_count": 0,
            "source_dir": None,
            "has_statusline": False,
            "retired_hooks": [],
            "version": BLOON_VERSION,  # Always current with source paths
        }

        if not settings_file.exists():
            return result

        try:
            with open(settings_file) as f:
                settings = json.load(f)
        except Exception:
            return result

        # Check statusLine
        if "statusLine" in settings:
            cmd = settings["statusLine"].get("command", "")
            if is_bloon_hook_command(cmd):
                result["has_statusline"] = True
                result["source_dir"] = hook_source_dir(cmd, variables)

        # Check hooks
        if "hooks" in settings:
            for hook_type, entries in settings["hooks"].items():
                for entry in entries:
                    for hook in entry.get("hooks", []):
                        cmd = hook.get("command", "")
                        if is_retired_bloon_hook_command(cmd):
                            result["retired_hooks"].append({"type": hook_type, "command": cmd})
                        elif is_bloon_hook_command(cmd):
                            result["hooks_count"] += 1
                            if not result["source_dir"]:
                                result["source_dir"] = hook_source_dir(cmd, variables)

        result["configured"] = result["hooks_count"] > 0 or result["has_statusline"]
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

        if not status["settings_exists"]:
            console.print("  [yellow]settings.json:[/yellow] missing")
            return

        if status["configured"]:
            parts = []
            if status["has_statusline"]:
                parts.append("statusLine")
            if status["hooks_count"] > 0:
                parts.append(f"{status['hooks_count']} hook(s)")

            console.print(f"  [green]Configured:[/green] {', '.join(parts)}")
            if status["source_dir"]:
                console.print(f"  [dim]Source: {status['source_dir']}[/dim]")
        else:
            console.print("  [yellow]No bloon hooks configured[/yellow]")
            console.print("  [dim]Run: bloon hooks install[/dim]")

        if status["retired_hooks"]:
            _print_retired_hooks(status["retired_hooks"])
            console.print("  [dim]Run: bloon hooks install (removes them)[/dim]")

    print_status("Project", project_status)
    console.print()
    print_status("Global", global_status)


# =============================================================================
# Daemon management commands
# =============================================================================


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


STARTUP_CONTEXT_MAX_BYTES = 640
_STARTUP_DISPLAY_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,47}")


def _startup_display_id(identifier: str | None) -> str | None:
    return identifier if identifier and _STARTUP_DISPLAY_ID.fullmatch(identifier) else None


def _render_startup_context(
    session_id: str,
    task_id: str | None,
    p0_tasks: list[dict],
    p1_tasks: list[dict],
    interrupted: list[dict],
    queue_items: list[dict],
    next_task: dict | None,
) -> str:
    session = _startup_display_id(session_id) or "(ID omitted)"
    lines = [f"Session {session}; bloon session list --all --limit -1 --json"]
    if task_id:
        focus = _startup_display_id(task_id) or "focus"
        lines.append(f"Focus: bloon read {focus} --markdown")
    else:
        lines.append("No focused task.")

    if p0_tasks or p1_tasks:
        priority, tasks = (0, p0_tasks) if p0_tasks else (1, p1_tasks)
        sample = _startup_display_id(tasks[0]["id"])
        label = f"P{priority} {sample}" if sample else f"P{priority}"
        lines.append(
            f"{label} ({len(tasks) - bool(sample)} omitted); "
            f"bloon list --global --status open --priority {priority} --include-parents"
        )

    if interrupted:
        prior = _startup_display_id(interrupted[0]["id"])
        prior_task = _startup_display_id(interrupted[0].get("task_id"))
        lookup = f" --task {prior_task}" if prior_task else ""
        label = f"Interrupted {prior}" if prior else "Interrupted session ID omitted"
        match = "match exact session_id: " if prior else ""
        lines.append(
            f"{label} ({len(interrupted) - bool(prior)} omitted); "
            f"{match}bloon session check{lookup} --json"
        )
        if prior_task and not task_id:
            lines.append(f"Task: bloon read {prior_task} --markdown")

    if queue_items:
        next_id = _startup_display_id(next_task["id"]) if next_task else None
        if next_id:
            action = f"next {next_id}"
        elif next_task:
            action = "next ID omitted; bloon queue next --global"
        else:
            action = "no ready action"
        # A ready descendant may be absent from the actual queue rows.
        queued_ids = [item["task_id"] for item in queue_items]
        omitted = len(queued_ids) - queued_ids.count(next_id)
        sample = next(
            (task for task in queued_ids if task != next_id and _startup_display_id(task)), None
        )
        lookup = "bloon queue list --global"
        if sample:
            expanded = "\n".join(
                [*lines, f"Queue ({omitted - 1} omitted): {action}, queued {sample}; {lookup}"]
            )
            if len(expanded.encode("utf-8")) <= STARTUP_CONTEXT_MAX_BYTES:
                return expanded
        lines.append(f"Queue ({omitted} omitted): {action}; {lookup}")

    context = "\n".join(lines)
    if len(context.encode("utf-8")) > STARTUP_CONTEXT_MAX_BYTES:
        raise ValueError("Startup context exceeds its byte budget")
    return context


@hook.command("session-start")
@click.option("--session-id", required=True, help="Claude Code session UUID")
@click.option("--cwd", required=True, type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--transcript", help="Path to transcript file")
@click.option("--model", help="Model name")
@click.option("--startup-context", is_flag=True, help="Return compact startup pointers")
@click.option("--json", "json_output", is_flag=True, default=True, help="Output as JSON")
def hook_session_start(session_id, cwd, transcript, model, startup_context, json_output):
    """Consolidated SessionStart hook data (internal).

    Register the session and return startup data as JSON. With --startup-context,
    return bounded pointers instead of the legacy detailed response.

    Only validated stored focus controls the new session's task and activity.
    Interrupted sessions are advisory and scoped to the same worktree.
    """
    result = {
        "ok": True,
        "session_id": session_id,
        "task_id": None,
    }
    if not startup_context:
        result.update(
            stored_focus=None,
            warnings=[],
            p0_tasks=[],
            interrupted_sessions=[],
            queue={"count": 0, "items": [], "next": None},
            focus=None,
            parent=None,
            p1_suggestions=[],
        )
    result["session_started"] = False

    try:
        from bloon.cli.common import focus_root, get_db, refresh_focus_cache
        from bloon.db import (
            add_activity,
            clear_focus,
            create_session,
            get_comments,
            get_focus,
            get_interrupted_sessions,
            get_task,
            list_tasks,
            queue_list,
            queue_next,
        )

        conn = get_db()
        root = focus_root(cwd)
        stored = get_focus(conn, root)
        task_id = stored["task_id"] if stored else None
        if not startup_context:
            result["stored_focus"] = task_id

        # Validate task exists if provided
        if task_id:
            task = get_task(conn, task_id)
            if task:
                # A completed task must not link a new session.
                if task["status"] == "done":
                    if not startup_context:
                        result["stale_focus"] = True
                        result["stale_focus_task"] = {
                            "id": task["id"],
                            "title": task["title"],
                            "status": task["status"],
                        }
                    clear_focus(conn, root)
                    conn.commit()
                    if not startup_context:
                        result["stored_focus"] = None
                else:
                    result["task_id"] = task_id
                if result["task_id"] and not startup_context:
                    result["focus"] = {
                        **{key: task.get(key) for key in CLAIM_FIELDS},
                        "id": task["id"],
                        "title": task["title"],
                        "status": task["status"],
                        "project": task["project"],
                        "parent_id": task.get("parent_id"),
                        "description": task.get("description"),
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
            else:
                # Defensive for databases written with foreign keys disabled.
                if not startup_context:
                    result["warnings"].append(
                        {
                            "code": "AUTO_TASK_NOT_FOUND",
                            "task_id": task_id,
                            "message": f"Auto-detected task {task_id} not found in database",
                        }
                    )
                clear_focus(conn, root)
                conn.commit()
                if not startup_context:
                    result["stored_focus"] = None

        # Only the stored DB focus, never an interrupted-session suggestion,
        # controls the derived shell cache.
        refresh_focus_cache(conn, root)

        # Check for P0 tasks
        p0_tasks = list_tasks(conn, priority=0, status="open")
        if not startup_context:
            result["p0_tasks"] = [
                {"id": t["id"], "title": t["title"], "project": t["project"]} for t in p0_tasks[:3]
            ]

        # Check for interrupted sessions, from this worktree only. A global
        # lookup surfaced other projects' sessions here, and adopting their
        # task chained one task across hundreds of unrelated sessions.
        interrupted = get_interrupted_sessions(conn, worktree_root=str(root))

        # Filter out interrupted sessions whose tasks are already done.
        # These are stale -- the task was completed in another session,
        # so alerting about the "interrupted" session is noise.
        filtered_interrupted = []
        for s in interrupted:
            if startup_context and s["id"] == session_id:
                continue  # A repeated resume can itself be older than the interruption cutoff.
            if s.get("task_id"):
                s_task = get_task(conn, s["task_id"])
                if s_task and s_task["status"] == "done":
                    continue
            filtered_interrupted.append(s)
        interrupted = filtered_interrupted

        # If we have a current task, filter to that task's interrupted sessions
        if result["task_id"]:
            interrupted = [s for s in interrupted if s.get("task_id") == result["task_id"]]

        for sess in [] if startup_context else interrupted[:2]:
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

        # Get queue state
        queue_items = queue_list(conn)
        if not startup_context:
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
        if next_task and not startup_context:
            result["queue"]["next"] = {
                "id": next_task["id"],
                "title": next_task["title"],
                "parent_id": next_task.get("parent_id"),
            }

        # P1 suggestions for fresh start (only if no focus, no P0, no interrupted, no queue)
        p1_tasks = []
        if not (result["task_id"] or p0_tasks or interrupted or queue_items):
            p1_tasks = list_tasks(conn, priority=1, status="open")
            if not startup_context:
                result["p1_suggestions"] = [
                    {"id": t["id"], "title": t["title"], "project": t["project"]}
                    for t in p1_tasks[:3]
                ]

        if not startup_context:
            # External PM enrichment for the legacy response.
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
            create_session(
                conn,
                session_id=session_id,
                task_id=result["task_id"],
                transcript_path=transcript or None,  # Normalize "" to None
                model=model or None,  # Normalize "" to None
                worktree_root=str(root),
            )

            # Log work event if task is linked (stored focus only)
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
            if not startup_context:
                result["session_error"] = str(e)

        if startup_context:
            result["startup_context"] = _render_startup_context(
                session_id,
                result["task_id"],
                p0_tasks,
                p1_tasks,
                interrupted,
                queue_items,
                next_task,
            )

    except Exception as e:
        # Top-level catch: always emit valid JSON for hook reliability
        result["ok"] = False
        result["error"] = str(e)

    click.echo(json.dumps(result, indent=2))


@hook.command("alignment-update")
@click.option("--task-id", help="Validated task ID from the focus cache")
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
    may differ from the hook's CWD.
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

        if task_id and not re.fullmatch(r"[a-z][a-z0-9]*-[0-9]+", task_id):
            raise ValueError("Invalid task ID")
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


@hook.command("checkpoint-log")
@click.option("--task-id", required=True, help="Task ID to log checkpoint for")
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    default=True,
    help="Output as JSON",
)
def hook_checkpoint_log(task_id, json_output):
    """Log a checkpoint for drift tracking (internal).

    Updates session-state.json with a fresh checkpoint timestamp for
    the given task, resetting the idle timer used by drift detection.

    Called by bloon-checkpoint.sh after recording a comment.
    """
    result = {"ok": True, "task_id": task_id}

    try:
        from bloon.drift import log_checkpoint

        if not re.fullmatch(r"[a-z][a-z0-9]*-[0-9]+", task_id):
            raise ValueError("Invalid task ID")

        log_checkpoint(task_id)
        result["logged"] = True
    except Exception as e:
        result["ok"] = False
        result["error"] = str(e)

    click.echo(json.dumps(result, indent=2))
