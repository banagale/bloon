"""Bloon CLI - Skills management commands.

Puts bloon's bundled skills (e.g. /bloon, /start) where coding agents look for
them: ``~/.agents/skills`` for Codex and other agents, ``~/.claude/skills`` for
Claude Code, or any folder given with ``--dir``. Each skill is one entry in
that folder, a link by default or a copy with ``--copy``.

The folders belong to the user. Bloon creates, updates and removes only its own
entries, and never replaces a folder or something it did not put there.
"""

from __future__ import annotations

import hashlib
import importlib.resources
import json
import os
import re
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

import click
import yaml

from bloon import __version__
from bloon.cli.common import console, error_console
from bloon.cli.main import main

# =============================================================================
# Helper functions
# =============================================================================


def get_skills_source_dir() -> Path:
    """Return the absolute path to bloon's bundled ``skills/`` directory.

    First tries the installed package (force-included via hatch), then falls
    back to the editable / development checkout layout.
    """
    try:
        files = importlib.resources.files("bloon") / "skills"
        path = Path(str(files)).resolve()
        if path.exists() and any(path.glob("*/SKILL.md")):
            return path
    except Exception:
        pass

    # Editable install: cli/skills.py -> cli/ -> bloon/ -> src/ -> repo root
    cli_path = Path(__file__).parent.parent
    repo_skills = cli_path.parent.parent / "skills"
    if repo_skills.exists() and any(repo_skills.glob("*/SKILL.md")):
        return repo_skills.resolve()

    raise click.ClickException(
        "Could not find bundled skills directory. Reinstall with: uv tool install -e . --force"
    )


def discover_skills(source_dir: Path) -> list[dict]:
    """Return the list of installable skills, sorted by name.

    Each entry has ``name``, ``path`` (absolute), and ``description`` parsed
    from the SKILL.md frontmatter.
    """
    skills: list[dict] = []
    for skill_md in sorted(source_dir.glob("*/SKILL.md")):
        skill_dir = skill_md.parent
        skills.append(
            {
                "name": skill_dir.name,
                "path": str(skill_dir.resolve()),
                "description": _parse_skill_description(skill_md),
            }
        )
    return skills


def _parse_skill_description(skill_md: Path) -> str:
    """Extract the ``description:`` field from SKILL.md frontmatter.

    Uses yaml.safe_load so multiline / quoted descriptions parse correctly.
    Returns "" if frontmatter is missing or malformed.
    """
    try:
        content = skill_md.read_text()
    except OSError:
        return ""
    if not content.startswith("---"):
        return ""
    end = content.find("\n---", 3)
    if end == -1:
        return ""
    try:
        front = yaml.safe_load(content[3:end]) or {}
    except yaml.YAMLError:
        return ""
    description = front.get("description", "") if isinstance(front, dict) else ""
    return str(description).strip() if description else ""


# =============================================================================
# Where skills go, and what is there now
# =============================================================================

MARKER = ".bloon-skill.json"
DOCS_URL = "https://github.com/banagale/bloon/blob"

# Entry states, as reported by `bloon skills status`.
NOT_INSTALLED = "not-installed"  # nothing there
LINKED = "linked"  # resolves to this install's skill
STALE_LINK = "stale-link"  # a bloon link that is broken or points at another bloon
COPIED = "copied"  # bloon's copy, current and unedited
STALE_COPY = "stale-copy"  # bloon's copy from another version, unedited
EDITED_COPY = "edited-copy"  # bloon's copy, changed since
OTHER = "not-bloon"  # something bloon did not put there


@dataclass
class SkillAction:
    """One entry in a skills folder and what happened to it."""

    skill: str
    target: str
    status: str  # ok | created | updated | removed | missing | skipped | blocked | error
    source: str = ""
    note: str = ""


def known_skill_dirs() -> list[Path]:
    """The user-level folders bloon knows about, whether or not they exist."""
    return [Path.home() / ".claude" / "skills", Path.home() / ".agents" / "skills"]


def default_skill_dirs() -> list[Path]:
    """Folders `bloon skills install` uses without ``--dir``.

    ``~/.agents/skills`` always, plus ``~/.claude/skills`` when this user has
    Claude Code. If one is a link to the other they count as one folder.
    """
    claude, agents = known_skill_dirs()
    return unique_dirs([claude, agents] if claude.parent.is_dir() else [agents])


def unique_dirs(dirs: list[Path]) -> list[Path]:
    """Drop folders that resolve to one already in the list."""
    seen: set[Path] = set()
    result = []
    for path in dirs:
        path = path.expanduser().absolute()
        real = path.resolve()
        if real not in seen:
            seen.add(real)
            result.append(path)
    return result


def _link_target(link: Path) -> Path:
    return Path(os.path.normpath(link.parent / link.readlink()))


def _is_bloon_skill_path(path: Path) -> bool:
    """Whether ``path`` is ``<bloon>/skills/<name>`` in some bloon install or checkout."""
    if path.parent.name != "skills":
        return False
    root = path.parent.parent
    if (root / "cli" / "skills.py").exists() or (root / "src" / "bloon" / "cli").is_dir():
        return True
    # The install it pointed at is gone, so only the path can say.
    return not path.exists() and root.name == "bloon"


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.name not in {MARKER, ".DS_Store"}
    }


def _source_digest(source: Path) -> str:
    return _digest("\n".join(f"{k} {_digest(v)}" for k, v in _read_tree(source).items()).encode())


def _read_marker(target: Path) -> dict | None:
    try:
        marker = json.loads((target / MARKER).read_text())
    except (OSError, ValueError):
        return None
    return marker if isinstance(marker, dict) and isinstance(marker.get("files"), dict) else None


def entry_state(target: Path, source: Path | None) -> str:
    """Classify what is at ``target``. ``source`` is None for a skill bloon no longer ships."""
    if source is not None and target.exists() and target.resolve() == source.resolve():
        return LINKED
    if target.is_symlink():
        # The link may reach bloon directly or through another skills folder.
        ours = any(map(_is_bloon_skill_path, (_link_target(target), target.resolve())))
        return STALE_LINK if ours else OTHER
    if not target.exists():
        return NOT_INSTALLED
    marker = _read_marker(target) if target.is_dir() else None
    if marker is None:
        return OTHER
    if {name: _digest(data) for name, data in _read_tree(target).items()} != marker["files"]:
        return EDITED_COPY
    if source is None or marker.get("source") != _source_digest(source):
        return STALE_COPY
    return COPIED


# =============================================================================
# Writing and removing entries
# =============================================================================

_MD_LINK = re.compile(r"\]\((?!\w+:|#|/)([^)\s#]+)(#[^)\s]*)?\)")


def _render_copy(source: Path, available: set[str]) -> dict[str, bytes]:
    """Return a skill's files with the links that leave its folder made to work.

    Bundled skills link to each other and to ``docs/``. A copy keeps links to
    skills in ``available`` and sends the rest to the same page on GitHub.
    """
    files = _read_tree(source)
    for name in files:
        if not name.endswith(".md"):
            continue
        base = PurePosixPath("skills") / source.name / PurePosixPath(name).parent

        def fix(match: re.Match[str]) -> str:
            path = PurePosixPath(os.path.normpath(base / match[1]))
            if path.parts[0] == "skills" and path.parts[1] in available | {source.name}:
                return match[0]
            return f"]({DOCS_URL}/v{__version__}/{path}{match[2] or ''})"

        files[name] = _MD_LINK.sub(fix, files[name].decode()).encode()
    return files


def _write_copy(target: Path, source: Path, files: dict[str, bytes]) -> None:
    """Write the copy beside ``target`` first, so a failure leaves the old one in place."""
    staging = target.with_name(f".{target.name}.bloon-new")
    if staging.exists():
        shutil.rmtree(staging)
    for name, data in files.items():
        path = staging / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    marker = {
        "bloon_version": __version__,
        "source": _source_digest(source),
        "files": {name: _digest(data) for name, data in files.items()},
    }
    (staging / MARKER).write_text(json.dumps(marker, indent=2) + "\n")
    _remove_entry(target)
    staging.rename(target)


def _remove_entry(target: Path) -> None:
    if target.is_symlink():
        target.unlink()
    elif target.exists():
        shutil.rmtree(target)


def install_entry(
    target: Path,
    source: Path,
    *,
    copy: bool = False,
    force: bool = False,
    dry_run: bool = False,
    available: set[str] | None = None,
) -> SkillAction:
    """Create or update one skill entry, or say why it was left alone."""
    source = source.resolve()
    action = SkillAction(source.name, str(target), "ok", str(source))
    state = entry_state(target, source)

    if state == OTHER and not (target.is_symlink() and force):
        action.status = "blocked"
        if target.is_symlink():
            action.note = f"your own link to {_link_target(target)}; --force replaces it"
        else:
            action.note = "you already have something with this name; left untouched"
        return action
    if state == EDITED_COPY and not force:
        action.status = "blocked"
        action.note = "edited since bloon copied it; --force discards those edits"
        return action
    if state == LINKED and (not copy or not target.is_symlink()):
        return action

    # A copy stays a copy: the user chose that, and only uninstall undoes it.
    copy = copy or state in {COPIED, STALE_COPY, EDITED_COPY}
    files = _render_copy(source, available or set()) if copy else {}
    if state == COPIED:
        marker = _read_marker(target) or {}
        if marker.get("files") == {name: _digest(data) for name, data in files.items()}:
            return action

    action.status = "created" if state == NOT_INSTALLED else "updated"
    if copy:
        action.note = "copy"
    if dry_run:
        return action
    try:
        # A dangling link to a folder that is still to be made is fine.
        target.parent.resolve().mkdir(parents=True, exist_ok=True)
        if copy:
            _write_copy(target, source, files)
        else:
            _remove_entry(target)
            target.symlink_to(source)
    except OSError as exc:
        action.status, action.note = "error", str(exc)
    return action


def uninstall_entry(target: Path, source: Path | None, *, dry_run: bool = False) -> SkillAction:
    """Remove one skill entry if bloon put it there and nobody edited it."""
    action = SkillAction(target.name, str(target), "removed", str(source or ""))
    state = entry_state(target, source)
    if state == NOT_INSTALLED:
        action.status = "missing"
    elif state == EDITED_COPY:
        action.status, action.note = "skipped", "edited since bloon copied it"
    elif state == OTHER or (state == LINKED and not target.is_symlink()):
        action.status, action.note = "skipped", "not put there by bloon"
    elif not dry_run:
        try:
            _remove_entry(target)
        except OSError as exc:
            action.status, action.note = "error", str(exc)
    return action


def retired_entries(folder: Path, shipped: set[str]) -> list[Path]:
    """Bloon entries for skills this version no longer ships."""
    if not folder.is_dir():
        return []
    return [
        entry
        for entry in sorted(folder.iterdir())
        if entry.name not in shipped
        and (
            (entry.is_symlink() and not entry.exists() and entry_state(entry, None) == STALE_LINK)
            or (not entry.is_symlink() and entry_state(entry, None) == STALE_COPY)
        )
    ]


# =============================================================================
# Click command group
# =============================================================================

_SYMBOLS = {
    "ok": "[green]=[/green]",
    "created": "[green]+[/green]",
    "updated": "[yellow]~[/yellow]",
    "removed": "[green]-[/green]",
    "missing": "[dim].[/dim]",
    "skipped": "[yellow]o[/yellow]",
    "blocked": "[yellow]![/yellow]",
    "error": "[red]x[/red]",
}


def _short(path: str | Path) -> str:
    text, home = str(path), str(Path.home())
    return "~" + text[len(home) :] if text.startswith(home + os.sep) else text


def _print(line: str = "") -> None:
    # Never wrap: these lines carry paths that people and agents copy.
    console.print(line, soft_wrap=True, highlight=False)


def _select(names: tuple[str, ...], discovered: list[dict]) -> list[dict]:
    """Resolve skill names, accepting the /name and $name spellings."""
    if not names:
        return discovered
    by_name = {skill["name"]: skill for skill in discovered}
    wanted = [name.lstrip("/$").lower() for name in names]
    unknown = [name for name in wanted if name not in by_name]
    if unknown:
        raise click.UsageError(
            f"No bundled skill named {', '.join(unknown)}. Available: {', '.join(by_name)}."
        )
    return [by_name[name] for name in dict.fromkeys(wanted)]


_names_argument = click.argument("names", nargs=-1, metavar="[SKILL]...")
_dir_option = click.option(
    "--dir",
    "dirs",
    multiple=True,
    type=click.Path(file_okay=False, path_type=Path),
    help="Skills folder to use instead of the defaults. Repeat for more than one.",
)


@main.group()
def skills():
    """Manage bloon's skills for Claude Code, Codex and other coding agents."""


@skills.command("install")
@_names_argument
@_dir_option
@click.option(
    "--copy",
    is_flag=True,
    help="Copy the files instead of linking to the installed bloon package.",
)
@click.option(
    "--force",
    is_flag=True,
    help="Also replace links that point elsewhere and bloon copies you edited. "
    "Your own files and folders are never replaced.",
)
@click.option("--dry-run", is_flag=True, help="Show what would change without making changes.")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON.")
def skills_install(names, dirs, copy, force, dry_run, json_output):
    """Install bloon's skills where your coding agent looks for them.

    Name the skills you want, or none for all of them. `bloon skills list`
    describes each one.

    Without --dir they go in ~/.agents/skills (Codex and other agents), and
    also in ~/.claude/skills if you have Claude Code. Each skill is one entry
    in that folder. Everything else in it is left alone.

    A link follows bloon upgrades by itself. Use --copy where links do not
    work, such as a folder you commit or sync, and run the same command again
    after an upgrade. A skill whose name you already use is skipped, the rest
    are installed, and the command exits 1.

    \b
    Examples:
        bloon skills install --dry-run
        bloon skills install bloon start bloon-resume
        bloon skills install bloon --dir ~/.config/agent/skills
        bloon skills install bloon --dir .claude/skills --copy
    """
    source_dir = get_skills_source_dir()
    discovered = discover_skills(source_dir)
    selected = _select(names, discovered)
    shipped = {skill["name"] for skill in discovered}
    folders = unique_dirs(list(dirs)) if dirs else default_skill_dirs()

    actions: list[SkillAction] = []
    for folder in folders:
        available = {skill["name"] for skill in selected} | {
            name for name in shipped if (folder / name / "SKILL.md").exists()
        }
        for skill in selected:
            actions.append(
                install_entry(
                    folder / skill["name"],
                    Path(skill["path"]),
                    copy=copy,
                    force=force,
                    dry_run=dry_run,
                    available=available,
                )
            )
        for entry in retired_entries(folder, shipped):
            action = uninstall_entry(entry, None, dry_run=dry_run)
            action.note = action.note or "no longer part of bloon"
            actions.append(action)

    failed = [a for a in actions if a.status in {"blocked", "error"}]
    if json_output:
        click.echo(
            json.dumps(
                {
                    "ok": not failed,
                    "dry_run": dry_run,
                    "source_dir": str(source_dir),
                    "dirs": [str(folder) for folder in folders],
                    "skills": selected,
                    "actions": [asdict(a) for a in actions],
                },
                indent=2,
            )
        )
    else:
        _print(f"[bold]Installing from:[/bold] {_short(source_dir)}")
        if dry_run:
            _print("[dim]Dry run: nothing was changed.[/dim]")
        _print()
        for a in actions:
            note = f"  [dim]({a.note})[/dim]" if a.note else ""
            _print(f"  {_SYMBOLS[a.status]} {_short(a.target)}{note}")
        if failed:
            _print()
            error_console.print(
                f"{len(actions) - len(failed)} done, {len(failed)} left out. The others work "
                "without them. To include one, rename yours or choose another folder with --dir.",
                soft_wrap=True,
            )
    if failed and not dry_run:
        raise SystemExit(1)


@skills.command("uninstall")
@_names_argument
@_dir_option
@click.option("--dry-run", is_flag=True, help="Show what would change without making changes.")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON.")
def skills_uninstall(names, dirs, dry_run, json_output):
    """Remove skills that bloon installed.

    Removes bloon's links and unedited copies from ~/.claude/skills and
    ~/.agents/skills, or from each --dir. Anything else is left alone,
    including the folders themselves.
    """
    source_dir = get_skills_source_dir()
    discovered = discover_skills(source_dir)
    selected = _select(names, discovered)
    shipped = {skill["name"] for skill in discovered}
    folders = unique_dirs(list(dirs) if dirs else known_skill_dirs())

    actions: list[SkillAction] = []
    for folder in folders:
        for skill in selected:
            actions.append(
                uninstall_entry(folder / skill["name"], Path(skill["path"]), dry_run=dry_run)
            )
        if not names:
            for entry in retired_entries(folder, shipped):
                actions.append(uninstall_entry(entry, None, dry_run=dry_run))

    ok = not any(a.status == "error" for a in actions)
    if json_output:
        click.echo(
            json.dumps(
                {
                    "ok": ok,
                    "dry_run": dry_run,
                    "source_dir": str(source_dir),
                    "dirs": [str(folder) for folder in folders],
                    "actions": [asdict(a) for a in actions],
                },
                indent=2,
            )
        )
    else:
        if dry_run:
            _print("[dim]Dry run: nothing was changed.[/dim]")
        for a in actions:
            note = f"  [dim]({a.note or a.status})[/dim]" if a.status != "removed" else ""
            _print(f"  {_SYMBOLS[a.status]} {_short(a.target)}{note}")
    if not ok:
        raise SystemExit(1)


def skill_is_installed(name: str) -> bool:
    """Whether bloon's own ``name`` skill is in one of the default folders."""
    source = get_skills_source_dir() / name
    return any(
        entry_state(folder / name, source) in {LINKED, COPIED, STALE_COPY, EDITED_COPY}
        for folder in default_skill_dirs()
    )


def skill_states(folder: Path, discovered: list[dict]) -> list[dict]:
    """State of every bundled skill, and any retired one, in ``folder``."""
    rows = []
    for skill in discovered:
        target = folder / skill["name"]
        rows.append(
            {
                "name": skill["name"],
                "target": str(target),
                "state": entry_state(target, Path(skill["path"])),
                "points_to": str(_link_target(target)) if target.is_symlink() else None,
            }
        )
    for entry in retired_entries(folder, {skill["name"] for skill in discovered}):
        rows.append(
            {
                "name": entry.name,
                "target": str(entry),
                "state": "retired",
                "points_to": str(_link_target(entry)) if entry.is_symlink() else None,
            }
        )
    return rows


@skills.command("status")
@_dir_option
@click.option("--json", "json_output", is_flag=True, help="Output as JSON.")
def skills_status(dirs, json_output):
    """Show which bloon skills are installed, and where.

    \b
    linked         points at this bloon install
    copied         a current copy
    not-installed  nothing here
    not-bloon      something of yours has this name
    stale-link     an old bloon link; run install again
    stale-copy     a copy from another version; run install again
    edited-copy    a copy you changed
    retired        bloon no longer ships it; the next install removes it
    """
    source_dir = get_skills_source_dir()
    discovered = discover_skills(source_dir)
    folders = unique_dirs(list(dirs)) if dirs else default_skill_dirs()
    report = [{"dir": str(f), "skills": skill_states(f, discovered)} for f in folders]

    if json_output:
        click.echo(json.dumps({"source_dir": str(source_dir), "dirs": report}, indent=2))
        return

    colors = {LINKED: "green", COPIED: "green", NOT_INSTALLED: "dim"}
    _print(f"[bold]Installed from:[/bold] {_short(source_dir)}")
    for entry in report:
        _print()
        _print(f"[bold]{_short(entry['dir'])}[/bold]")
        for row in entry["skills"]:
            color = colors.get(row["state"], "yellow")
            _print(f"  [{color}]{row['state']:<13}[/{color}] {row['name']}")


@skills.command("list")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON.")
def skills_list(json_output):
    """List the skills bundled with this bloon install, with the folder of each."""
    source_dir = get_skills_source_dir()
    discovered = discover_skills(source_dir)

    if json_output:
        click.echo(
            json.dumps(
                {"source_dir": str(source_dir), "skills": discovered},
                indent=2,
            )
        )
        return

    _print(f"[bold]Source:[/bold] {_short(source_dir)}")
    _print()
    for skill in discovered:
        _print(f"  [cyan]{skill['name']}[/cyan]")
        if skill["description"]:
            _print(f"      [dim]{skill['description']}[/dim]")
