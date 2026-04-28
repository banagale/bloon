"""Bloon CLI - Skills management commands.

Installs bloon's bundled skills (e.g. /bloon, /start, /execute) into
``~/.claude/skills/`` so Claude Code can discover them, and ensures the
``~/.agents/skills`` umbrella exists so Codex (and Cursor v2.4+) pick them up
through the same canonical path.

Mirrors the ``bloon hooks`` command structure: install / status / list.
"""

from __future__ import annotations

import importlib.resources
import json
from dataclasses import asdict, dataclass
from pathlib import Path

import click
import yaml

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
        "Could not find bundled skills directory. "
        "Reinstall with: uv tool install -e . --force"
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
# Symlink primitives
# =============================================================================


@dataclass
class LinkAction:
    """One install action and its outcome."""

    target: str  # absolute path of the link to create
    source: str  # absolute path it should point at
    status: str  # "ok" | "created" | "updated" | "blocked" | "error"
    note: str = ""


def _ensure_symlink(
    target: Path, source: Path, force: bool, dry_run: bool = False
) -> LinkAction:
    """Create or update a symlink at ``target`` pointing to ``source``.

    Idempotent: if the symlink already resolves to ``source``, returns "ok".
    If a different symlink exists, retargets it. If a regular file/dir exists,
    refuses unless ``force`` is set (in which case it's replaced).

    With ``dry_run=True``, computes the action that would be taken and returns
    the same status values without modifying the filesystem.
    """
    target = target.expanduser()
    source = source.expanduser().resolve()
    target_str = str(target)
    source_str = str(source)

    if not dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)

    if target.is_symlink():
        try:
            current = (target.parent / target.readlink()).resolve()
        except OSError:
            current = None
        if current == source:
            return LinkAction(target_str, source_str, "ok")
        if not dry_run:
            try:
                target.unlink()
                target.symlink_to(source)
            except OSError as exc:
                return LinkAction(target_str, source_str, "error", note=str(exc))
        return LinkAction(
            target_str, source_str, "updated", note=f"was -> {current}"
        )

    if target.exists():
        if not force:
            return LinkAction(
                target_str,
                source_str,
                "blocked",
                note="existing non-symlink (use --force to replace)",
            )
        if target.is_dir():
            # Refuse to recursively delete a real directory even with --force;
            # require user to remove it manually so we never destroy work.
            return LinkAction(
                target_str,
                source_str,
                "blocked",
                note="real directory at target. --force only replaces files and "
                "symlinks; move or delete it first, e.g. "
                f"`mv {target_str} {target_str}.backup`",
            )
        if not dry_run:
            try:
                target.unlink()
            except OSError as exc:
                return LinkAction(target_str, source_str, "error", note=str(exc))

    if not dry_run:
        try:
            target.symlink_to(source)
        except OSError as exc:
            return LinkAction(target_str, source_str, "error", note=str(exc))
    return LinkAction(target_str, source_str, "created")


# =============================================================================
# Click command group
# =============================================================================


@main.group()
def skills():
    """Manage bloon skills for Claude Code, Codex, and Cursor."""


@skills.command("install")
@click.option(
    "--claude-only",
    is_flag=True,
    help="Skip the ~/.agents/skills umbrella (install per-skill links only).",
)
@click.option(
    "--codex-legacy",
    is_flag=True,
    help="Also create the legacy ~/.codex/skills umbrella for older Codex builds.",
)
@click.option(
    "--force",
    is_flag=True,
    help="Replace existing non-symlink entries that block installation.",
)
@click.option("--dry-run", is_flag=True, help="Show what would change without making changes.")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON.")
def skills_install(claude_only, codex_legacy, force, dry_run, json_output):
    """Symlink bloon's skills into ~/.claude/skills (canonical) and ensure
    the ~/.agents/skills umbrella exists for Codex.

    Layout produced:

      ~/.claude/skills/<name>  -> <bloon-source>/skills/<name>   (per skill)
      ~/.agents/skills         -> ~/.claude/skills               (umbrella)
      ~/.codex/skills          -> ~/.claude/skills               (with --codex-legacy)

    Idempotent. Re-run any time skills are added or paths move.
    """
    source_dir = get_skills_source_dir()
    discovered = discover_skills(source_dir)
    if not discovered:
        raise click.ClickException(f"No skills found in {source_dir}")

    claude_skills = Path.home() / ".claude" / "skills"
    actions: list[LinkAction] = []

    for skill in discovered:
        target = claude_skills / skill["name"]
        actions.append(
            _ensure_symlink(
                target, Path(skill["path"]), force=force, dry_run=dry_run
            )
        )
    if not claude_only:
        actions.append(
            _ensure_symlink(
                Path.home() / ".agents" / "skills",
                claude_skills,
                force=force,
                dry_run=dry_run,
            )
        )
    if codex_legacy:
        actions.append(
            _ensure_symlink(
                Path.home() / ".codex" / "skills",
                claude_skills,
                force=force,
                dry_run=dry_run,
            )
        )

    failed = [a for a in actions if a.status in {"blocked", "error"}]
    exit_code = 1 if failed and not dry_run else 0

    if json_output:
        click.echo(
            json.dumps(
                {
                    "source_dir": str(source_dir),
                    "skills": discovered,
                    "actions": [asdict(a) for a in actions],
                    "ok": exit_code == 0,
                },
                indent=2,
            )
        )
        if exit_code:
            raise SystemExit(exit_code)
        return

    console.print(f"[bold]Source:[/bold] {source_dir}")
    console.print(f"[bold]Skills:[/bold] {len(discovered)}")
    console.print()
    for a in actions:
        symbol = {
            "ok": "[green]=[/green]",
            "created": "[green]+[/green]",
            "updated": "[yellow]~[/yellow]",
            "blocked": "[red]![/red]",
            "error": "[red]x[/red]",
        }.get(a.status, "?")
        line = f"  {symbol} {a.target} -> {a.source}"
        if a.note:
            line += f"  [dim]({a.note})[/dim]"
        console.print(line)

    if failed and not dry_run:
        console.print()
        n_ok = sum(1 for a in actions if a.status in {"ok", "created", "updated"})
        error_console.print(
            f"[red]Partial install: {n_ok} link(s) succeeded, {len(failed)} "
            f"failed. Address the items above and re-run `bloon skills install`.[/red]"
        )
        raise SystemExit(1)


@skills.command("uninstall")
@click.option(
    "--keep-umbrella",
    is_flag=True,
    help="Leave ~/.agents/skills and ~/.codex/skills in place even if they "
    "point at ~/.claude/skills.",
)
@click.option("--dry-run", is_flag=True, help="Show what would change without making changes.")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON.")
def skills_uninstall(keep_umbrella, dry_run, json_output):
    """Remove bloon-installed skill symlinks from the user-home skill paths.

    Only deletes symlinks whose target resolves into bloon's bundled skills
    directory (or, for the umbrellas, into ~/.claude/skills). Real files and
    directories are left untouched.
    """
    source_dir = get_skills_source_dir()
    discovered = discover_skills(source_dir)
    source_paths = {Path(s["path"]).resolve() for s in discovered}

    claude_skills = Path.home() / ".claude" / "skills"
    actions: list[LinkAction] = []

    def _record_removal(path: Path, source_str: str, expected_target: Path | None):
        if not path.is_symlink() and not path.exists():
            actions.append(
                LinkAction(str(path), source_str, "missing")
            )
            return
        if not path.is_symlink():
            actions.append(
                LinkAction(
                    str(path),
                    source_str,
                    "skipped",
                    note="not a symlink (left untouched)",
                )
            )
            return
        try:
            current = (path.parent / path.readlink()).resolve()
        except OSError:
            current = None

        owns = False
        if expected_target is None:
            # Per-skill: only own it if the link target is inside bloon's source.
            owns = current is not None and current in source_paths
        else:
            owns = current == expected_target.resolve()

        if not owns:
            actions.append(
                LinkAction(
                    str(path),
                    source_str,
                    "skipped",
                    note=f"not bloon-owned (-> {current})",
                )
            )
            return

        if dry_run:
            actions.append(LinkAction(str(path), source_str, "would-remove"))
            return
        try:
            path.unlink()
            actions.append(LinkAction(str(path), source_str, "removed"))
        except OSError as exc:
            actions.append(
                LinkAction(str(path), source_str, "error", note=str(exc))
            )

    for skill in discovered:
        target = claude_skills / skill["name"]
        _record_removal(target, skill["path"], expected_target=None)

    if not keep_umbrella:
        for umbrella in (
            Path.home() / ".agents" / "skills",
            Path.home() / ".codex" / "skills",
        ):
            _record_removal(umbrella, str(claude_skills), expected_target=claude_skills)

    if json_output:
        click.echo(
            json.dumps(
                {
                    "source_dir": str(source_dir),
                    "actions": [asdict(a) for a in actions],
                },
                indent=2,
            )
        )
        return

    console.print(f"[bold]Source:[/bold] {source_dir}")
    console.print()
    for a in actions:
        symbol = {
            "removed": "[green]-[/green]",
            "would-remove": "[cyan]?[/cyan]",
            "skipped": "[yellow]o[/yellow]",
            "missing": "[dim].[/dim]",
            "error": "[red]x[/red]",
        }.get(a.status, "?")
        line = f"  {symbol} {a.target}"
        if a.note:
            line += f"  [dim]({a.note})[/dim]"
        console.print(line)


@skills.command("status")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON.")
def skills_status(json_output):
    """Show the installed state of bloon's skills.

    Reports per-skill symlink targets in ~/.claude/skills/, the umbrella
    state at ~/.agents/skills, and the legacy ~/.codex/skills path if present.
    """
    source_dir = get_skills_source_dir()
    discovered = discover_skills(source_dir)

    claude_skills = Path.home() / ".claude" / "skills"
    rows = []
    for skill in discovered:
        target = claude_skills / skill["name"]
        row = {
            "name": skill["name"],
            "expected_source": skill["path"],
            "target": str(target),
            "exists": target.exists() or target.is_symlink(),
            "is_symlink": target.is_symlink(),
            "current_source": None,
            "matches": False,
            "dangling": False,
        }
        if target.is_symlink():
            try:
                current = (target.parent / target.readlink()).resolve()
                row["current_source"] = str(current)
                row["matches"] = str(current) == skill["path"]
                row["dangling"] = not current.exists()
            except OSError:
                row["dangling"] = True
        rows.append(row)

    def umbrella_state(label: str, path: Path) -> dict:
        info = {
            "label": label,
            "path": str(path),
            "exists": path.exists() or path.is_symlink(),
            "is_symlink": path.is_symlink(),
            "target": None,
            "ok": False,
        }
        if path.is_symlink():
            try:
                resolved = (path.parent / path.readlink()).resolve()
                info["target"] = str(resolved)
                info["ok"] = resolved == claude_skills.resolve()
            except OSError:
                pass
        return info

    umbrellas = [
        umbrella_state("agents", Path.home() / ".agents" / "skills"),
        umbrella_state("codex-legacy", Path.home() / ".codex" / "skills"),
    ]

    if json_output:
        click.echo(
            json.dumps(
                {
                    "source_dir": str(source_dir),
                    "skills": rows,
                    "umbrellas": umbrellas,
                },
                indent=2,
            )
        )
        return

    console.print(f"[bold]Source:[/bold] {source_dir}")
    console.print()
    console.print("[bold]Per-skill links in ~/.claude/skills/:[/bold]")
    for row in rows:
        if row["matches"]:
            mark = "[green]ok[/green]"
        elif row["dangling"]:
            mark = "[red]dangling[/red]"
        elif not row["exists"]:
            mark = "[yellow]missing[/yellow]"
        elif not row["is_symlink"]:
            mark = "[red]not a symlink[/red]"
        else:
            mark = "[yellow]wrong target[/yellow]"
        console.print(f"  {mark}  {row['name']}")
        if not row["matches"] and row["current_source"]:
            console.print(f"      [dim]-> {row['current_source']}[/dim]")

    console.print()
    console.print("[bold]Umbrella symlinks:[/bold]")
    for u in umbrellas:
        if not u["exists"]:
            mark = "[yellow]missing[/yellow]"
        elif not u["is_symlink"]:
            mark = "[red]not a symlink[/red]"
        elif u["ok"]:
            mark = "[green]ok[/green]"
        else:
            mark = "[yellow]wrong target[/yellow]"
        target_note = f" -> {u['target']}" if u["target"] else ""
        console.print(f"  {mark}  {u['path']}{target_note}")


@skills.command("list")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON.")
def skills_list(json_output):
    """List the skills bundled with this bloon install."""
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

    console.print(f"[bold]Source:[/bold] {source_dir}")
    console.print()
    for skill in discovered:
        console.print(f"  [cyan]{skill['name']}[/cyan]")
        if skill["description"]:
            console.print(f"      [dim]{skill['description']}[/dim]")
