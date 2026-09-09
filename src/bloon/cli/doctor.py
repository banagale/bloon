"""Bloon CLI - ``bloon doctor`` diagnostic command.

A read-only health check for a bloon install. Reports:

  * Environment: Python version, ``uv``, ``bloon`` binary, ``bloon`` import.
  * Source: editable-checkout location, worktree-vs-primary detection,
    database accessibility.
  * Skills: discovered skills, ``~/.claude/skills/`` link state, the
    ``~/.agents/skills`` umbrella, the legacy ``~/.codex/skills`` umbrella.
  * AI tools: Claude Code, Codex, and Cursor presence markers.
  * Project: ``project-config.yaml``, registration in ``bloon.db``,
    ``AGENTS.md`` task-management section, hooks installation.

Exit codes:

  * ``0`` - all required checks pass; warnings allowed unless ``--strict``.
  * ``1`` - one or more required checks failed (or any warning with
    ``--strict``).
  * ``2`` - ``bloon doctor`` itself errored.

Failure isolation: every check function is invoked through ``_run_check`` /
``_run_multi_check`` which wrap the call in try/except and synthesize a
``failed`` result rather than letting one bad check abort the whole report.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import sysconfig
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

import click

from bloon.cli.common import console
from bloon.cli.main import main
from bloon.cli.skills import discover_skills, get_skills_source_dir

# =============================================================================
# CheckResult
# =============================================================================


CheckStatus = Literal["ok", "warning", "failed", "skipped"]


@dataclass
class CheckResult:
    """One row in the doctor report."""

    section: str
    name: str
    status: CheckStatus
    detail: str
    data: dict[str, Any] | None = None
    fix: str | None = None


# Section labels used in the human report (and order).
SECTIONS: list[tuple[str, str]] = [
    ("environment", "Environment"),
    ("source", "Source"),
    ("skills", "Skills"),
    ("ai_tools", "AI tools"),
    ("project", "Project"),
]

# Maximum width of the "Name:" column when rendering human output.
_NAME_WIDTH = 16


# =============================================================================
# Environment checks
# =============================================================================


def _check_python() -> CheckResult:
    info = sys.version_info
    version = f"{info[0]}.{info[1]}.{info[2]}"
    data = {"version": version, "executable": sys.executable}
    if info[0] < 3 or (info[0] == 3 and info[1] < 13):
        return CheckResult(
            section="environment",
            name="python",
            status="failed",
            detail=f"Python {version} (need 3.13+)",
            data=data,
            fix="reinstall bloon under Python 3.13: uv tool install -e . --python 3.13 --force",
        )
    return CheckResult(
        section="environment",
        name="python",
        status="ok",
        detail=version,
        data=data,
    )


def _check_uv() -> CheckResult:
    path = shutil.which("uv")
    if path is None:
        return CheckResult(
            section="environment",
            name="uv",
            status="warning",
            detail="uv not on PATH (ok if installed via pip/pipx)",
        )
    version = ""
    try:
        out = subprocess.check_output(
            [path, "--version"], text=True, stderr=subprocess.DEVNULL, timeout=5
        ).strip()
        # Output looks like "uv 0.10.3 (c75a0c625 2026-02-16)"; take the
        # second token as the version, falling back to the raw string.
        parts = out.split()
        version = parts[1] if len(parts) >= 2 else out
    except (subprocess.SubprocessError, OSError):
        version = ""
    detail = version or path
    return CheckResult(
        section="environment",
        name="uv",
        status="ok",
        detail=detail,
        data={"path": path, "version": version},
    )


def _check_jq() -> CheckResult:
    path = shutil.which("jq")
    if path is None:
        return CheckResult(
            section="environment",
            name="jq",
            status="warning",
            detail="jq not on PATH (hook scripts parse JSON with it)",
            fix="install jq (e.g. brew install jq / apt-get install jq)",
        )
    version = ""
    try:
        out = subprocess.check_output(
            [path, "--version"], text=True, stderr=subprocess.DEVNULL, timeout=5
        ).strip()
        version = out
    except (subprocess.SubprocessError, OSError):
        version = ""
    return CheckResult(
        section="environment",
        name="jq",
        status="ok",
        detail=version or path,
        data={"path": path, "version": version},
    )


def _check_bloon_binary() -> CheckResult:
    path = shutil.which("bloon")
    if path is None:
        return CheckResult(
            section="environment",
            name="bloon_binary",
            status="failed",
            detail="bloon not on PATH",
            fix="uv tool install -e . --force",
        )
    return CheckResult(
        section="environment",
        name="bloon_binary",
        status="ok",
        detail=path,
        data={"path": path},
    )


def _check_bloon_version() -> CheckResult:
    # Re-import so monkeypatching ``bloon.__version__`` to a property that
    # raises is reflected here.
    import bloon

    version = bloon.__version__
    return CheckResult(
        section="environment",
        name="bloon_version",
        status="ok",
        detail=str(version),
        data={"version": str(version)},
    )


# =============================================================================
# Source checks
# =============================================================================


def _check_source_dir() -> CheckResult:
    source = get_skills_source_dir()
    return CheckResult(
        section="source",
        name="source_dir",
        status="ok",
        detail=str(source),
        data={"path": str(source)},
    )


def _is_in_site_packages(path: Path) -> bool:
    """Return True if ``path`` is inside any site-packages directory."""
    candidates = [
        sysconfig.get_paths().get("purelib"),
        sysconfig.get_paths().get("platlib"),
    ]
    resolved = path.resolve()
    for cand in candidates:
        if not cand:
            continue
        try:
            resolved.relative_to(Path(cand).resolve())
            return True
        except ValueError:
            continue
    return "site-packages" in resolved.parts


def _check_source_kind() -> CheckResult:
    source = get_skills_source_dir()
    if _is_in_site_packages(source):
        kind = "packaged wheel"
    else:
        kind = "editable checkout"
    return CheckResult(
        section="source",
        name="source_kind",
        status="ok",
        detail=kind,
        data={"kind": kind, "path": str(source)},
    )


def _detect_worktree(path: Path) -> tuple[bool, Path | None, Path | None]:
    """Return ``(is_linked_worktree, primary_repo_path, common_dir)``.

    Uses ``git -C <path> rev-parse --git-dir``. In a linked worktree, the
    git_dir resolves to ``<primary>/.git/worktrees/<name>``; in a primary
    checkout it resolves to ``<primary>/.git``.
    """
    try:
        out = subprocess.check_output(
            ["git", "-C", str(path), "rev-parse", "--git-dir"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=5,
        ).strip()
    except (subprocess.SubprocessError, OSError, FileNotFoundError):
        return False, None, None

    git_dir = Path(out)
    if not git_dir.is_absolute():
        git_dir = (path / git_dir).resolve()
    else:
        git_dir = git_dir.resolve()

    if (
        git_dir.parent.name == "worktrees"
        and git_dir.parent.parent.name == ".git"
    ):
        primary = git_dir.parent.parent.parent
        return True, primary, git_dir.parent.parent
    return False, None, git_dir


def _check_worktree() -> CheckResult:
    source = get_skills_source_dir()
    if _is_in_site_packages(source):
        return CheckResult(
            section="source",
            name="worktree",
            status="skipped",
            detail="not applicable for packaged install",
            data={"source_dir": str(source), "is_linked_worktree": False},
        )

    # The relevant directory for worktree detection is the repo root,
    # not the bundled skills/ subdirectory.
    repo_root = source.parent if source.name == "skills" else source
    is_linked, primary, common_dir = _detect_worktree(repo_root)

    data: dict[str, Any] = {
        "source_dir": str(repo_root),
        "is_linked_worktree": is_linked,
    }
    if common_dir is None:
        return CheckResult(
            section="source",
            name="worktree",
            status="skipped",
            detail="not a git checkout",
            data=data,
        )
    if is_linked and primary is not None:
        data["primary_repo_path"] = str(primary)
        return CheckResult(
            section="source",
            name="worktree",
            status="warning",
            detail="editable install points at a git worktree",
            data=data,
            fix=f"cd {primary} && uv tool install -e . --force",
        )

    data["common_dir"] = str(common_dir)
    return CheckResult(
        section="source",
        name="worktree",
        status="ok",
        detail="primary checkout",
        data=data,
    )


def _check_db_accessible() -> CheckResult:
    import sqlite3

    from bloon.config import get_db_path

    path = get_db_path()
    data = {"path": str(path)}
    if not path.exists():
        return CheckResult(
            section="source",
            name="db_accessible",
            status="warning",
            detail=f"database does not exist: {path}",
            data=data,
            fix="bloon init",
        )
    try:
        conn = sqlite3.connect(str(path))
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return CheckResult(
            section="source",
            name="db_accessible",
            status="failed",
            detail=f"could not open database: {exc}",
            data=data,
        )
    return CheckResult(
        section="source",
        name="db_accessible",
        status="ok",
        detail=str(path),
        data=data,
    )


# =============================================================================
# Skills checks
# =============================================================================


def _check_discovered_count() -> CheckResult:
    source = get_skills_source_dir()
    skills = discover_skills(source)
    names = [s["name"] for s in skills]
    if not skills:
        return CheckResult(
            section="skills",
            name="discovered_count",
            status="failed",
            detail=f"no skills discovered in {source}",
            data={"count": 0, "source_dir": str(source)},
            fix="reinstall bloon: uv tool install -e . --force",
        )
    return CheckResult(
        section="skills",
        name="discovered_count",
        status="ok",
        detail=f"{len(skills)} skills ({', '.join(names)})",
        data={"count": len(skills), "names": names, "source_dir": str(source)},
    )


def _check_skills_links() -> CheckResult:
    source = get_skills_source_dir()
    skills = discover_skills(source)
    claude_skills = Path.home() / ".claude" / "skills"

    matched: list[str] = []
    missing: list[str] = []
    wrong: list[dict[str, str]] = []

    for skill in skills:
        target = claude_skills / skill["name"]
        if not target.is_symlink():
            missing.append(skill["name"])
            continue
        try:
            current = (target.parent / target.readlink()).resolve()
        except OSError:
            wrong.append({"name": skill["name"], "current": ""})
            continue
        if str(current) == skill["path"]:
            matched.append(skill["name"])
        else:
            wrong.append({"name": skill["name"], "current": str(current)})

    total = len(skills)
    data = {
        "claude_skills_dir": str(claude_skills),
        "matched": matched,
        "missing": missing,
        "wrong_target": wrong,
        "total": total,
    }

    if total > 0 and len(matched) == total:
        return CheckResult(
            section="skills",
            name="claude_links",
            status="ok",
            detail=f"{total} of {total} skills linked",
            data=data,
        )
    if not matched:
        return CheckResult(
            section="skills",
            name="claude_links",
            status="warning",
            detail=f"~/.claude/skills missing {total} of {total} bloon symlinks",
            data=data,
            fix="bloon skills install",
        )
    return CheckResult(
        section="skills",
        name="claude_links",
        status="warning",
        detail=(
            f"~/.claude/skills missing {total - len(matched)} of {total} bloon symlinks"
        ),
        data=data,
        fix="bloon skills install",
    )


def _umbrella_state(path: Path, expected: Path) -> tuple[bool, Path | None]:
    """Return ``(ok, current_target)`` for an umbrella symlink."""
    if not path.is_symlink():
        return False, None
    try:
        resolved = (path.parent / path.readlink()).resolve()
    except OSError:
        return False, None
    return resolved == expected.resolve(), resolved


def _check_umbrella() -> CheckResult:
    claude_skills = Path.home() / ".claude" / "skills"
    umbrella = Path.home() / ".agents" / "skills"
    ok, current = _umbrella_state(umbrella, claude_skills)
    data = {
        "path": str(umbrella),
        "expected_target": str(claude_skills),
        "current_target": str(current) if current else None,
        "exists": umbrella.exists() or umbrella.is_symlink(),
        "is_symlink": umbrella.is_symlink(),
    }
    if ok:
        return CheckResult(
            section="skills",
            name="umbrella",
            status="ok",
            detail=f"{umbrella} -> {claude_skills}",
            data=data,
        )
    if not umbrella.exists() and not umbrella.is_symlink():
        detail = f"{umbrella} missing"
    elif not umbrella.is_symlink():
        detail = f"{umbrella} is not a symlink"
    else:
        detail = f"{umbrella} points at {current}, expected {claude_skills}"
    return CheckResult(
        section="skills",
        name="umbrella",
        status="warning",
        detail=detail,
        data=data,
        fix="bloon skills install",
    )


def _check_legacy_umbrella() -> CheckResult:
    claude_skills = Path.home() / ".claude" / "skills"
    legacy = Path.home() / ".codex" / "skills"
    if not legacy.exists() and not legacy.is_symlink():
        return CheckResult(
            section="skills",
            name="legacy_umbrella",
            status="ok",
            detail="not present (skipped)",
            data={"path": str(legacy), "exists": False},
        )
    ok, current = _umbrella_state(legacy, claude_skills)
    data = {
        "path": str(legacy),
        "expected_target": str(claude_skills),
        "current_target": str(current) if current else None,
        "is_symlink": legacy.is_symlink(),
    }
    if ok:
        return CheckResult(
            section="skills",
            name="legacy_umbrella",
            status="ok",
            detail=f"{legacy} -> {claude_skills}",
            data=data,
        )
    return CheckResult(
        section="skills",
        name="legacy_umbrella",
        status="warning",
        detail=f"{legacy} is present but does not point at {claude_skills}",
        data=data,
        fix="bloon skills install --codex-legacy",
    )


# =============================================================================
# AI tools checks
# =============================================================================


def _check_one_ai_tool(name: str, binary: str, marker_dir: Path) -> CheckResult:
    on_path = shutil.which(binary)
    has_dir = marker_dir.exists()
    data = {
        "binary": binary,
        "binary_path": on_path,
        "marker_dir": str(marker_dir),
        "marker_dir_exists": has_dir,
    }
    if on_path:
        return CheckResult(
            section="ai_tools",
            name=name,
            status="ok",
            detail=f"detected at {on_path}",
            data=data,
        )
    if has_dir:
        return CheckResult(
            section="ai_tools",
            name=name,
            status="ok",
            detail=f"{marker_dir} present",
            data=data,
        )
    return CheckResult(
        section="ai_tools",
        name=name,
        status="warning",
        detail=f"{marker_dir} not present",
        data=data,
    )


def _check_ai_tools() -> list[CheckResult]:
    home = Path.home()
    return [
        _check_one_ai_tool("claude_code", "claude", home / ".claude"),
        _check_one_ai_tool("codex", "codex", home / ".codex"),
        _check_one_ai_tool("cursor", "cursor", home / ".cursor"),
    ]


# =============================================================================
# Project checks
# =============================================================================


def _check_project_config(cwd: Path) -> tuple[CheckResult, Path | None]:
    from bloon.config import find_project_config, load_project_config

    config_path = find_project_config(cwd)
    if config_path is None:
        return (
            CheckResult(
                section="project",
                name="project_config",
                status="skipped",
                detail="not inside a project",
            ),
            None,
        )
    data = load_project_config(config_path)
    repo = data.get("repo") if isinstance(data, dict) else None
    return (
        CheckResult(
            section="project",
            name="project_config",
            status="ok",
            detail=str(config_path),
            data={"path": str(config_path), "repo": repo},
        ),
        config_path,
    )


def _check_registered(config_path: Path) -> CheckResult:
    from bloon.cli.common import get_db
    from bloon.config import get_db_path, load_project_config
    from bloon.db import list_projects

    data = load_project_config(config_path)
    repo = data.get("repo") if isinstance(data, dict) else None
    if not repo:
        return CheckResult(
            section="project",
            name="registered",
            status="warning",
            detail="project-config.yaml has no 'repo' field",
            data={"config_path": str(config_path)},
        )
    # Preserve doctor's read-only contract: never open (and thus create)
    # the DB if it isn't already there. db_accessible already reported
    # the missing-DB warning; piggyback on that instead of duplicating.
    if not get_db_path().exists():
        return CheckResult(
            section="project",
            name="registered",
            status="skipped",
            detail="database missing (see db_accessible)",
            data={"repo": repo},
        )
    conn = get_db()
    try:
        projects = list_projects(conn)
    finally:
        conn.close()
    match = next((p for p in projects if p.get("name") == repo), None)
    if match is None:
        return CheckResult(
            section="project",
            name="registered",
            status="warning",
            detail=f"'{repo}' not in bloon.db",
            data={"repo": repo},
            fix="bloon init",
        )
    return CheckResult(
        section="project",
        name="registered",
        status="ok",
        detail=f"in bloon.db (prefix: {match.get('prefix', '?')}-)",
        data={"repo": repo, "prefix": match.get("prefix")},
    )


def _check_agents_md(cwd: Path) -> CheckResult:
    from bloon.cli.init import _check_agents_md_status

    status = _check_agents_md_status(cwd)
    if status == "has_section":
        return CheckResult(
            section="project",
            name="agents_md",
            status="ok",
            detail="Task Management section present",
            data={"state": status},
        )
    if status == "needs_section":
        return CheckResult(
            section="project",
            name="agents_md",
            status="warning",
            detail="AGENTS.md missing Task Management section",
            data={"state": status},
            fix="run /start in your AI editor to add the section",
        )
    return CheckResult(
        section="project",
        name="agents_md",
        status="warning",
        detail="no AGENTS.md / CLAUDE.md found",
        data={"state": status},
        fix="run /start in your AI editor",
    )


def _check_hooks_installed(cwd: Path) -> CheckResult:
    project_dir = cwd / ".claude" / "settings.json"
    global_dir = Path.home() / ".claude" / "settings.json"

    def _is_configured(settings_file: Path) -> bool:
        if not settings_file.exists():
            return False
        try:
            data = json.loads(settings_file.read_text())
        except (OSError, json.JSONDecodeError):
            return False
        if "hooks" not in data and "statusLine" not in data:
            return False
        # Any bloon-shaped command counts.
        text = json.dumps(data)
        return "bloon" in text

    project_ok = _is_configured(project_dir)
    global_ok = _is_configured(global_dir)
    if project_ok or global_ok:
        scope = "project" if project_ok else "global"
        return CheckResult(
            section="project",
            name="hooks",
            status="ok",
            detail=f"installed ({scope})",
            data={"project": project_ok, "global": global_ok},
        )
    return CheckResult(
        section="project",
        name="hooks",
        status="warning",
        detail="hooks not configured (optional)",
        data={"project": False, "global": False},
        fix="bloon hooks install",
    )


def _check_project(cwd: Path) -> list[CheckResult]:
    results: list[CheckResult] = []
    cr, config_path = _check_project_config(cwd)
    results.append(cr)
    if cr.status == "skipped" or config_path is None:
        return results
    results.append(_run_check("project", "registered", lambda: _check_registered(config_path)))
    results.append(_run_check("project", "agents_md", lambda: _check_agents_md(cwd)))
    results.append(_run_check("project", "hooks", lambda: _check_hooks_installed(cwd)))
    return results


# =============================================================================
# Failure isolation wrappers
# =============================================================================


def _run_check(section: str, name: str, fn: Callable[[], Any]) -> CheckResult:
    """Invoke ``fn`` and convert any exception into a ``failed`` result."""
    try:
        out = fn()
    except Exception as exc:  # pragma: no cover - exercised by tests
        return CheckResult(
            section=section,
            name=name,
            status="failed",
            detail=f"check raised: {exc}",
        )
    if isinstance(out, CheckResult):
        return out
    # Defensive: an unexpected non-CheckResult return shouldn't crash doctor.
    return CheckResult(
        section=section,
        name=name,
        status="failed",
        detail=f"check returned non-CheckResult: {type(out).__name__}",
    )


def _run_multi_check(
    section: str, name: str, fn: Callable[[], list[CheckResult]]
) -> list[CheckResult]:
    try:
        out = fn()
    except Exception as exc:
        return [
            CheckResult(
                section=section,
                name=name,
                status="failed",
                detail=f"check raised: {exc}",
            )
        ]
    if not isinstance(out, list):
        return [
            CheckResult(
                section=section,
                name=name,
                status="failed",
                detail="check did not return a list",
            )
        ]
    results: list[CheckResult] = []
    for index, item in enumerate(out):
        if isinstance(item, CheckResult):
            results.append(item)
            continue
        results.append(
            CheckResult(
                section=section,
                name=name,
                status="failed",
                detail=(
                    f"check returned non-CheckResult at index {index}: "
                    f"{type(item).__name__}"
                ),
            )
        )
    return results


# =============================================================================
# Renderers
# =============================================================================


_STATUS_STYLE = {
    "ok": "[green]ok[/green]     ",
    "warning": "[yellow]warning[/yellow]",
    "failed": "[red]failed[/red] ",
    "skipped": "[dim]skipped[/dim]",
}


def _render_human(results: list[CheckResult], quiet: bool, project_skipped: bool) -> None:
    console.print("[bold]Bloon doctor[/bold]")
    console.print("[bold]============[/bold]")
    console.print()

    by_section: dict[str, list[CheckResult]] = {key: [] for key, _ in SECTIONS}
    for r in results:
        by_section.setdefault(r.section, []).append(r)

    for key, label in SECTIONS:
        rows = by_section.get(key, [])
        if key == "project" and project_skipped:
            console.print(f"[bold]{label}:[/bold] skipped (run inside a project directory)")
            console.print()
            continue
        if not rows:
            continue
        console.print(f"[bold]{label}[/bold]")
        for r in rows:
            if quiet and r.status == "ok":
                continue
            style = _STATUS_STYLE.get(r.status, r.status)
            name_col = (r.name + ":").ljust(_NAME_WIDTH)
            console.print(f"  {name_col} {style} {r.detail}")
            if r.fix and r.status in {"warning", "failed"}:
                console.print(f"      [dim]fix: {r.fix}[/dim]")
        console.print()


def _to_json(
    results: list[CheckResult], ok: bool, warnings: int, failures: int
) -> dict[str, Any]:
    return {
        "ok": ok,
        "warnings": warnings,
        "failures": failures,
        "checks": [
            {k: v for k, v in asdict(r).items() if v is not None or k in {"data", "fix"}}
            for r in results
        ],
    }


# =============================================================================
# Click command
# =============================================================================


# Single-result checks. Each entry is (section, name, attr) where ``attr``
# names the module-level function so monkeypatching ``doctor._check_*``
# during tests is reflected at call time.
SINGLE_CHECKS: list[tuple[str, str, str]] = [
    ("environment", "python", "_check_python"),
    ("environment", "uv", "_check_uv"),
    ("environment", "jq", "_check_jq"),
    ("environment", "bloon_binary", "_check_bloon_binary"),
    ("environment", "bloon_version", "_check_bloon_version"),
    ("source", "source_dir", "_check_source_dir"),
    ("source", "source_kind", "_check_source_kind"),
    ("source", "worktree", "_check_worktree"),
    ("source", "db_accessible", "_check_db_accessible"),
    ("skills", "discovered_count", "_check_discovered_count"),
    ("skills", "claude_links", "_check_skills_links"),
    ("skills", "umbrella", "_check_umbrella"),
    ("skills", "legacy_umbrella", "_check_legacy_umbrella"),
]


@dataclass
class _RunOutcome:
    results: list[CheckResult] = field(default_factory=list)
    project_skipped: bool = False


def _run_all_checks(cwd: Path) -> _RunOutcome:
    outcome = _RunOutcome()
    module = sys.modules[__name__]
    for section, name, attr in SINGLE_CHECKS:
        fn = getattr(module, attr)
        outcome.results.append(_run_check(section, name, fn))

    outcome.results.extend(
        _run_multi_check("ai_tools", "ai_tools", getattr(module, "_check_ai_tools"))
    )

    project_results = _run_multi_check("project", "project", lambda: _check_project(cwd))
    if (
        len(project_results) == 1
        and project_results[0].name == "project_config"
        and project_results[0].status == "skipped"
    ):
        outcome.project_skipped = True
        outcome.results.append(project_results[0])
    else:
        outcome.results.extend(project_results)
    return outcome


@main.command()
@click.option("--json", "json_output", is_flag=True, help="Output as JSON.")
@click.option("--quiet", is_flag=True, help="Suppress ok lines; show warnings/failures only.")
@click.option("--strict", is_flag=True, help="Treat warnings as failures (exit 1).")
def doctor(json_output: bool, quiet: bool, strict: bool) -> None:
    """Diagnose the bloon install end-to-end.

    Reports environment, source-dir state, skills installation, AI-tool
    presence, and (when run inside a project) project registration and
    AGENTS.md status. Exits 0 on success, 1 on any failure or strict-mode
    warning, 2 if doctor itself crashes.
    """
    try:
        outcome = _run_all_checks(Path.cwd())
    except Exception as exc:  # pragma: no cover - safety net
        if json_output:
            click.echo(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        else:
            console.print(f"[red]bloon doctor crashed: {exc}[/red]")
        raise SystemExit(2) from exc

    results = outcome.results
    warnings = sum(1 for r in results if r.status == "warning")
    failures = sum(1 for r in results if r.status == "failed")
    ok = failures == 0 and not (strict and warnings > 0)
    exit_code = 0 if ok else 1

    if json_output:
        click.echo(json.dumps(_to_json(results, ok, warnings, failures), indent=2))
    else:
        _render_human(results, quiet=quiet, project_skipped=outcome.project_skipped)
        console.print(f"Summary: {warnings} warnings, {failures} failures")

    if exit_code:
        raise SystemExit(exit_code)
