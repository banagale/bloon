"""Payload assembly for the reading surfaces.

This module turns a task ID into a :class:`~bloon.view.model.TaskViewModel`
using the accessors that already exist in :mod:`bloon.db`. It adds only what
``bloon show --json`` does not provide:

* the ancestor chain, walked upward from ``parent_id`` with cycle protection;
* inbound links, so a task that blocks three others says so on its own page;
* per-subtask rollup counts, bucketed;
* the latest *substantive* comment, which is the newest comment that is not a
  machine ``[Checkpoint]`` entry.

Two invariants are enforced here rather than promised in prose:

**Read-only.** Connections are opened with the SQLite URI ``mode=ro`` and
``PRAGMA query_only=ON``. ``immutable=1`` is prohibited: the database
legitimately changes while a viewer is running, and SQLite documents incorrect
results or corruption errors when a file declared immutable changes underneath
a reader.

**One snapshot.** A whole payload is assembled inside a single read
transaction, so its task, comments, links, subtasks and progress reflect one
consistent point in time. Opening a fresh connection per accessor can assemble
a page from mutually inconsistent states.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from bloon.cli.common import format_size, infer_phase
from bloon.db import (
    get_attachment_content,
    get_comments,
    get_links,
    get_refs,
    get_subtask_progress,
    get_subtasks,
    get_task,
    get_task_attachments,
    get_tasks_with_children,
)
from bloon.view.model import (
    AncestorView,
    AttachmentView,
    CommentView,
    LinkDirection,
    LinkView,
    RefView,
    SubtaskView,
    TaskViewModel,
    is_checkpoint_body,
    parse_timestamp,
    rollup_from_statuses,
)
from bloon.view.status import normalize_priority, normalize_status

logger = logging.getLogger(__name__)

#: Guard for the upward parent walk. Measured maximum depth is 4; the cap only
#: exists so a cycle introduced by a bad write cannot hang a reader.
MAX_ANCESTOR_HOPS = 32

PRIMARY_LABEL = "primary"


def attachment_loader(
    conn: sqlite3.Connection, db_path: Path
) -> Callable[[AttachmentView], bytes | None]:
    """Load attachment bytes within the caller's snapshot, if readable."""

    def load(attachment: AttachmentView) -> bytes | None:
        try:
            return get_attachment_content(conn, attachment.hash, db_path)
        except Exception:
            # An unreadable blob must not prevent the rest of the task from loading.
            return None

    return load


class ViewDatabaseError(RuntimeError):
    """Raised when the viewer cannot open the database read-only."""


def open_readonly(db_path: Path | str | None = None) -> sqlite3.Connection:
    """Open a connection that cannot write.

    Uses the ``mode=ro`` URI plus ``PRAGMA query_only=ON``. Both are needed:
    ``mode=ro`` refuses to create or write the main database, and
    ``query_only`` also refuses writes issued through an ``ATTACH``-ed
    database or a temp table. ``immutable=1`` is never used.

    ``isolation_level`` is set to ``None`` so the driver never opens or closes
    a transaction on its own; :func:`read_snapshot` controls that explicitly.
    """
    if db_path is None:
        from bloon.config import get_db_path

        db_path = get_db_path()
    path = Path(db_path).expanduser().resolve()
    if not path.exists():
        raise ViewDatabaseError(f"Database not found: {path}")

    # as_uri() percent-encodes the characters SQLite would otherwise read as
    # URI syntax, notably '?' and '#'.
    uri = f"file:{path.as_uri()[len('file://') :]}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, isolation_level=None)
    except sqlite3.Error as exc:  # pragma: no cover - defensive
        raise ViewDatabaseError(f"Cannot open {path} read-only: {exc}") from exc
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


@contextmanager
def read_snapshot(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Hold one read transaction for the duration of a payload assembly.

    Everything read inside the block sees the same database state. The
    transaction is always rolled back; there is nothing to commit on a
    connection that cannot write.
    """
    conn.execute("BEGIN DEFERRED")
    try:
        yield conn
    finally:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:  # pragma: no cover - defensive
            logger.debug("read snapshot rollback failed", exc_info=True)


@contextmanager
def readonly_snapshot(db_path: Path | str | None = None) -> Iterator[sqlite3.Connection]:
    """Open a read-only connection and hold one snapshot on it."""
    conn = open_readonly(db_path)
    try:
        with read_snapshot(conn):
            yield conn
    finally:
        conn.close()


def build_ancestors(conn: sqlite3.Connection, task: dict) -> list[AncestorView]:
    """Walk ``parent_id`` upward, returning the chain root-first.

    Measured maximum depth is 4, but a cycle would still hang a naive walk, so
    visited IDs are tracked and the hop count is capped.
    """
    chain: list[AncestorView] = []
    seen = {task["id"]}
    current = task.get("parent_id")
    hops = 0
    while current and hops < MAX_ANCESTOR_HOPS:
        if current in seen:
            logger.warning("parent cycle detected at %s; truncating chain", current)
            break
        seen.add(current)
        parent = get_task(conn, current)
        if not parent:
            logger.warning("dangling parent_id %s on %s", current, task["id"])
            break
        chain.append(
            AncestorView(
                id=parent["id"],
                title=parent["title"],
                project=parent.get("project"),
            )
        )
        current = parent.get("parent_id")
        hops += 1
    chain.reverse()
    return chain


def build_comments(rows: list[dict], task_id: str) -> list[CommentView]:
    """Classify comments and order them deterministically.

    ``get_comments`` orders by ``created_at`` alone, which is ambiguous for
    comments written in the same second. Ties break on the autoincrement ID,
    which is insertion order.
    """
    comments = [
        CommentView(
            id=row["id"],
            task_id=row.get("task_id", task_id),
            body=row["body"] or "",
            created_at=parse_timestamp(row.get("created_at")),
            created_at_raw=row.get("created_at"),
            is_checkpoint=is_checkpoint_body(row.get("body")),
        )
        for row in rows
    ]
    comments.sort(key=lambda c: (c.created_at_raw or "", c.id))
    return comments


def select_latest_update(comments: list[CommentView]) -> CommentView | None:
    """The newest comment that is not a machine checkpoint.

    A quarter of the comment corpus is ``[Checkpoint]`` bookkeeping, so
    "the last comment" is usually ``[Checkpoint] Git commit``. Presenting that
    as the current state is the exact failure this selection exists to avoid.
    Returns ``None`` when a task has no comments or only checkpoints.
    """
    for comment in reversed(comments):
        if not comment.is_checkpoint:
            return comment
    return None


def split_links(conn: sqlite3.Connection, task_id: str) -> tuple[list[LinkView], list[LinkView]]:
    """Partition a task's relations into outbound and inbound.

    ``get_links`` already returns rows where the task is either endpoint, so
    no additional query is needed; it just does not say which end the task is
    on. A self-link is reported as outbound only.
    """
    outbound: list[LinkView] = []
    inbound: list[LinkView] = []
    for row in get_links(conn, task_id):
        source = row["source_task_id"]
        target = row["target_task_id"]
        direction: LinkDirection
        if source == task_id:
            direction = "outbound"
            other_id = target
        else:
            direction = "inbound"
            other_id = source
        other = get_task(conn, other_id)
        link = LinkView(
            link_type=row["link_type"],
            direction=direction,
            other_id=other_id,
            other_title=other["title"] if other else None,
            other_status=normalize_status(other["status"]) if other else None,
            created_at=parse_timestamp(row.get("created_at")),
        )
        (outbound if direction == "outbound" else inbound).append(link)
    return outbound, inbound


def build_subtasks(conn: sqlite3.Connection, task_id: str) -> list[SubtaskView]:
    """Direct children, with a single extra query for the has-children flag."""
    rows = get_subtasks(conn, task_id)
    if not rows:
        return []
    with_children = get_tasks_with_children(conn, [row["id"] for row in rows])
    return [
        SubtaskView(
            id=row["id"],
            title=row["title"],
            status=normalize_status(row["status"]),
            priority=normalize_priority(row["priority"]),
            has_children=row["id"] in with_children,
        )
        for row in rows
    ]


def build_attachments(
    conn: sqlite3.Connection,
    task_id: str,
    db_path: Path | None = None,
) -> tuple[list[AttachmentView], AttachmentView | None]:
    """Attachment rows plus the designated primary, if any.

    Single-primary is enforced on write, but legacy rows may carry more than
    one ``primary`` label; the earliest-added wins so the choice is stable.
    """
    views: list[AttachmentView] = []
    primary: AttachmentView | None = None
    for row in get_task_attachments(conn, task_id, db_path):
        label = row.get("label")
        is_primary = (label or "") == PRIMARY_LABEL
        size = row.get("size") or 0
        view = AttachmentView(
            hash=row["hash"],
            filename=row.get("filename"),
            label=label,
            mime_type=row.get("mime_type"),
            size=size,
            size_display=format_size(size),
            added_at=parse_timestamp(row.get("added_at")),
            storage=row.get("storage", "unknown"),
            status=row.get("status", "unknown"),
            is_primary=is_primary,
        )
        views.append(view)
        if is_primary and primary is None:
            primary = view
    return views, primary


def build_task_view(
    conn: sqlite3.Connection,
    task_id: str,
    db_path: Path | None = None,
) -> TaskViewModel | None:
    """Assemble the view model for one task.

    The caller is responsible for holding the read snapshot (see
    :func:`load_task_view`, which does both). Returns ``None`` when the task
    does not exist; alias redirects are followed by ``get_task`` and recorded
    in :attr:`TaskViewModel.redirected_from`.
    """
    task = get_task(conn, task_id)
    if not task:
        return None

    actual_id = task["id"]
    subtasks = build_subtasks(conn, actual_id)
    comments = build_comments(get_comments(conn, actual_id), actual_id)
    outbound, inbound = split_links(conn, actual_id)
    attachments, primary = build_attachments(conn, actual_id, db_path)
    done_count, total_count = get_subtask_progress(conn, actual_id)
    tags = tuple(t.strip() for t in (task.get("tags") or "").split(",") if t.strip())

    return TaskViewModel(
        id=actual_id,
        title=task["title"],
        project=task["project"],
        status=normalize_status(task.get("status")),
        priority=normalize_priority(task.get("priority")),
        description=task.get("description"),
        done_when=task.get("done_when"),
        claimed_machine=task.get("claimed_machine"),
        claimed_session=task.get("claimed_session"),
        claimed_agent=task.get("claimed_agent"),
        claimed_at=parse_timestamp(task.get("claimed_at")),
        owner=task.get("owner"),
        tags=tags,
        blocked_by_note=task.get("blocked_by"),
        parent_id=task.get("parent_id"),
        phase=infer_phase(task, has_subtasks=bool(subtasks)),
        created_at=parse_timestamp(task.get("created_at")),
        updated_at=parse_timestamp(task.get("updated_at")),
        completed_at=parse_timestamp(task.get("completed_at")),
        started_at=parse_timestamp(task.get("started_at")),
        due=parse_timestamp(task.get("due")),
        defer=parse_timestamp(task.get("defer")),
        ancestors=tuple(build_ancestors(conn, task)),
        subtasks=tuple(subtasks),
        rollup=rollup_from_statuses([s.status for s in subtasks]),
        progress_done=done_count,
        progress_total=total_count,
        comments=tuple(comments),
        latest_update=select_latest_update(comments),
        attachments=tuple(attachments),
        primary_attachment=primary,
        outbound_links=tuple(outbound),
        inbound_links=tuple(inbound),
        refs=tuple(
            RefView(
                ref_type=row["ref_type"],
                ref_value=row["ref_value"],
                label=row.get("label"),
                description=row.get("description"),
            )
            for row in get_refs(conn, actual_id)
        ),
        redirected_from=task_id if actual_id != task_id else None,
        snapshot_at=datetime.now(),
    )


def load_task_view(
    task_id: str,
    db_path: Path | str | None = None,
) -> TaskViewModel | None:
    """Open a read-only connection and assemble one task's payload from it."""
    if db_path is None:
        from bloon.config import get_db_path

        db_path = get_db_path()
    path = Path(db_path)
    with readonly_snapshot(path) as conn:
        return build_task_view(conn, task_id, path)
