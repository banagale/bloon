"""Target resolution for the reading surfaces.

A reading command takes a *target*, not necessarily a task ID. The supported
forms are pinned deliberately, because an ambiguous resolver on a read surface
silently shows the wrong task:

``<id>``
    A bare or aliased task ID. Alias chains are followed, and the redirect is
    reported rather than hidden.
``latest``
    The most recently created task **in the cwd-detected project**. ``global``
    scope widens it to every project. Ties break on task ID.
``focus``
    The currently focused task (``.claude/current-task``).
``parent`` / ``umbrella``
    The **immediate** parent of the base task.
``root``
    The topmost ancestor of the base task. Measured depth reaches 4, so this
    is genuinely different from ``parent``.

``next`` is deliberately not a target. Deciding what to work on next is a
work-queue concern, and this is a reading surface.

Every failure mode raises :class:`TargetResolutionError` with a message that
says what to do about it.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import Literal

from bloon.db import get_task

TargetKind = Literal["id", "latest", "focus", "parent", "root"]

TARGET_LATEST = "latest"
TARGET_FOCUS = "focus"
TARGET_ROOT = "root"
PARENT_TARGETS = frozenset({"parent", "umbrella"})

#: Every accepted non-ID target, for error messages.
KNOWN_TARGETS: tuple[str, ...] = ("latest", "focus", "parent", "umbrella", "root")

#: Guard for the upward walk in :func:`resolve_root`.
MAX_ANCESTOR_HOPS = 32

_TASK_ID_RE = re.compile(r"^[a-z]{1,8}-\d+$")


class TargetResolutionError(ValueError):
    """A target could not be resolved to exactly one existing task."""


@dataclass(frozen=True, slots=True)
class ResolvedTarget:
    """The canonical task ID a target resolved to, plus how it got there."""

    task_id: str
    kind: TargetKind
    requested: str
    redirected_from: str | None = None
    project: str | None = None
    base_task_id: str | None = None


def normalize_target(target: str | None) -> str:
    """Lowercase and strip a target string. IDs are case-insensitive."""
    return (target or "").strip().lower()


def looks_like_task_id(value: str) -> bool:
    """True when a string has the shape of a task ID (``bl-443``)."""
    return bool(_TASK_ID_RE.match(value))


def _id_sort_key(task_id: str) -> tuple[str, int, str]:
    """Sort key that orders ``bl-443`` after ``bl-99`` instead of before it."""
    prefix, _, sequence = task_id.rpartition("-")
    try:
        number = int(sequence)
    except ValueError:
        number = -1
    return (prefix, number, task_id)


def resolve_task_id(conn: sqlite3.Connection, task_id: str) -> ResolvedTarget:
    """Resolve a bare or aliased task ID to its canonical form."""
    requested = normalize_target(task_id)
    task = get_task(conn, requested)
    if not task:
        if looks_like_task_id(requested):
            raise TargetResolutionError(f"Task '{requested}' not found.")
        raise TargetResolutionError(
            f"Unknown target '{requested}'. Use a task ID, or one of: "
            f"{', '.join(KNOWN_TARGETS)}."
        )
    actual = task["id"]
    return ResolvedTarget(
        task_id=actual,
        kind="id",
        requested=requested,
        redirected_from=requested if actual != requested else None,
        project=task["project"],
    )


def resolve_latest(
    conn: sqlite3.Connection,
    *,
    project: str | None = None,
    scope_global: bool = False,
) -> ResolvedTarget:
    """The most recently created task, scoped to one project unless global.

    Scope is the cwd-detected project by default, because "latest" across
    7,000 tasks in every project is almost never what the reader means.
    """
    if not scope_global and project is None:
        from bloon.config import get_project_from_cwd

        project = get_project_from_cwd()

    if not scope_global and project is None:
        raise TargetResolutionError(
            "No project detected from the current directory. "
            "Run from a project directory, pass a project explicitly, "
            "or widen the search with --global."
        )

    # created_at is written as an ISO string with a 'T' separator, but
    # CURRENT_TIMESTAMP rows use a space. Folding the separator makes the
    # string comparison order the two formats consistently.
    if scope_global:
        rows = conn.execute(
            "SELECT id FROM tasks WHERE REPLACE(created_at, 'T', ' ') = "
            "(SELECT MAX(REPLACE(created_at, 'T', ' ')) FROM tasks)"
        ).fetchall()
        scope = None
    else:
        rows = conn.execute(
            "SELECT id FROM tasks WHERE project = ? "
            "AND REPLACE(created_at, 'T', ' ') = "
            "(SELECT MAX(REPLACE(created_at, 'T', ' ')) FROM tasks WHERE project = ?)",
            (project, project),
        ).fetchall()
        scope = project

    if not rows:
        where = "any project" if scope_global else f"project '{project}'"
        raise TargetResolutionError(f"No tasks found in {where}.")

    # Several tasks can share a created_at to the second; the tiebreak keeps
    # the answer stable across runs.
    task_id = max((row["id"] for row in rows), key=_id_sort_key)
    return ResolvedTarget(
        task_id=task_id,
        kind="latest",
        requested=TARGET_LATEST,
        project=scope,
    )


def resolve_focus(conn: sqlite3.Connection) -> ResolvedTarget:
    """The currently focused task."""
    from bloon.cli.common import get_current_task

    focus_id = get_current_task()
    if not focus_id:
        raise TargetResolutionError(
            "No focus task is set. Run `bloon focus <task-id>` first, or name a task explicitly."
        )
    task = get_task(conn, focus_id)
    if not task:
        raise TargetResolutionError(
            f"Focus task '{focus_id}' no longer exists. "
            "Run `bloon focus <task-id>` to point it at a live task."
        )
    return ResolvedTarget(
        task_id=task["id"],
        kind="focus",
        requested=TARGET_FOCUS,
        redirected_from=focus_id if task["id"] != focus_id else None,
        project=task["project"],
        base_task_id=task["id"],
    )


def _resolve_base(
    conn: sqlite3.Connection,
    base_task_id: str | None,
    target: str,
) -> dict:
    """The task a relative target is relative to, defaulting to the focus."""
    if base_task_id:
        base = get_task(conn, normalize_target(base_task_id))
        if not base:
            raise TargetResolutionError(f"Task '{base_task_id}' not found.")
        return base

    from bloon.cli.common import get_current_task

    focus_id = get_current_task()
    if not focus_id:
        raise TargetResolutionError(
            f"'{target}' is relative to a task, and none was given. "
            "Name a task explicitly, or set one with `bloon focus <task-id>`."
        )
    base = get_task(conn, focus_id)
    if not base:
        raise TargetResolutionError(
            f"Focus task '{focus_id}' no longer exists, so '{target}' "
            "cannot be resolved. Run `bloon focus <task-id>`."
        )
    return base


def resolve_parent(
    conn: sqlite3.Connection,
    base_task_id: str | None = None,
    *,
    requested: str = "parent",
) -> ResolvedTarget:
    """The immediate parent of the base task."""
    base = _resolve_base(conn, base_task_id, requested)
    parent_id = base.get("parent_id")
    if not parent_id:
        raise TargetResolutionError(f"{base['id']} has no parent task. It is already top-level.")
    parent = get_task(conn, parent_id)
    if not parent:
        raise TargetResolutionError(
            f"{base['id']} points at parent '{parent_id}', which is missing from the database."
        )
    return ResolvedTarget(
        task_id=parent["id"],
        kind="parent",
        requested=requested,
        project=parent["project"],
        base_task_id=base["id"],
    )


def resolve_root(
    conn: sqlite3.Connection,
    base_task_id: str | None = None,
) -> ResolvedTarget:
    """The topmost ancestor of the base task.

    A top-level task is its own root; that is an answer, not an error.
    """
    base = _resolve_base(conn, base_task_id, TARGET_ROOT)
    current = base
    seen = {current["id"]}
    for _ in range(MAX_ANCESTOR_HOPS):
        parent_id = current.get("parent_id")
        if not parent_id or parent_id in seen:
            break
        parent = get_task(conn, parent_id)
        if not parent:
            raise TargetResolutionError(
                f"{current['id']} points at parent '{parent_id}', "
                "which is missing from the database."
            )
        seen.add(parent["id"])
        current = parent
    return ResolvedTarget(
        task_id=current["id"],
        kind="root",
        requested=TARGET_ROOT,
        project=current["project"],
        base_task_id=base["id"],
    )


def resolve_target(
    conn: sqlite3.Connection,
    target: str | None,
    *,
    scope_global: bool = False,
    project: str | None = None,
    base_task_id: str | None = None,
) -> ResolvedTarget:
    """Resolve any supported target to one canonical task ID.

    Args:
        conn: An open connection. Read-only is sufficient.
        target: A task ID or one of :data:`KNOWN_TARGETS`. Empty means
            ``focus``, which is what a bare ``bloon view`` should show.
        scope_global: Widen ``latest`` to every project.
        project: Explicit project scope for ``latest``, overriding cwd
            detection.
        base_task_id: The task ``parent``/``umbrella``/``root`` are relative
            to. Defaults to the focus task.

    Raises:
        TargetResolutionError: With an actionable message on every failure.
    """
    normalized = normalize_target(target)

    if not normalized:
        return resolve_focus(conn)
    if normalized == TARGET_LATEST:
        return resolve_latest(conn, project=project, scope_global=scope_global)
    if normalized == TARGET_FOCUS:
        return resolve_focus(conn)
    if normalized in PARENT_TARGETS:
        return resolve_parent(conn, base_task_id, requested=normalized)
    if normalized == TARGET_ROOT:
        return resolve_root(conn, base_task_id)
    if normalized == "next":
        raise TargetResolutionError(
            "'next' is not a reading target. Use `bloon queue next` to see "
            "what to work on, then read that task by ID."
        )
    return resolve_task_id(conn, normalized)
