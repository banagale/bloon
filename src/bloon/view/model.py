"""The normalized presentation model the reading surfaces consume.

Renderers never touch raw database rows. They consume :class:`TaskViewModel`,
in which statuses are bucketed, priorities are labelled, timestamps are parsed
into ``datetime`` objects, comments are classified, and the ancestor chain and
subtask rollup have already been computed.

Two conventions here are deliberate:

* **Dates carry years.** The corpus spans multiple years, so ``Jul 18`` is
  ambiguous. Every formatter in this module emits the year.
* **Checkpoint comments are a distinct class.** A quarter of the comment
  corpus is machine-generated ``[Checkpoint]`` bookkeeping. It is real history
  and is never dropped, but it must not be mistaken for authored prose, and it
  must never be selected as the latest update.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal

from bloon.view.status import PriorityDisplay, StatusBucket, StatusDisplay

#: Prefix every machine-generated comment carries. Measured leaders:
#: ``[Checkpoint] Completed task:`` (1444), ``[Checkpoint] Git commit`` (645),
#: ``[Checkpoint] Git commit: $(c`` (280), ``[Checkpoint] Task state chan``
#: (68).
CHECKPOINT_PREFIX = "[Checkpoint]"

LinkDirection = Literal["outbound", "inbound"]

_MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)

#: Relation wording per link type and direction. ``(source, target, "blocks")``
#: means source blocks target, so the inbound reading of ``blocks`` is
#: "blocked by".
RELATION_LABELS: dict[tuple[str, str], str] = {
    ("blocks", "outbound"): "blocks",
    ("blocks", "inbound"): "blocked by",
    ("duplicates", "outbound"): "duplicates",
    ("duplicates", "inbound"): "duplicated by",
    ("relates_to", "outbound"): "relates to",
    ("relates_to", "inbound"): "relates to",
    ("spawned_from", "outbound"): "spawned from",
    ("spawned_from", "inbound"): "spawned",
}


def is_checkpoint_body(body: str | None) -> bool:
    """Return True when a comment body is a machine checkpoint entry.

    Classification is by prefix, which is what the checkpoint writers actually
    emit. Leading whitespace is tolerated and the match is case-insensitive so
    a future writer's ``[checkpoint]`` still classifies.
    """
    if not body:
        return False
    stripped = body.lstrip()
    return stripped[: len(CHECKPOINT_PREFIX)].lower() == CHECKPOINT_PREFIX.lower()


def parse_timestamp(value: str | datetime | None) -> datetime | None:
    """Parse a stored timestamp, tolerating both formats bloon writes.

    ``CURRENT_TIMESTAMP`` produces ``YYYY-MM-DD HH:MM:SS`` while Python's
    ``datetime.isoformat()`` produces ``YYYY-MM-DDTHH:MM:SS.ffffff``. Bare
    dates (``due``, ``defer``) parse to midnight. An unparseable value yields
    ``None`` rather than raising, because a viewer must never fail to render
    over a malformed date.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def format_day(value: datetime | None) -> str:
    """Format a timestamp as ``Jul 20, 2026``. Always includes the year."""
    if value is None:
        return ""
    return f"{_MONTHS[value.month - 1]} {value.day}, {value.year}"


def format_stamp(value: datetime | None) -> str:
    """Format a timestamp as ``Jul 20, 2026 09:12``. Always includes the year."""
    if value is None:
        return ""
    return f"{format_day(value)} {value.hour:02d}:{value.minute:02d}"


def relation_label(link_type: str, direction: str) -> str:
    """Human wording for a link type read from one end of the relation."""
    return RELATION_LABELS.get((link_type, direction), link_type.replace("_", " "))


@dataclass(frozen=True, slots=True)
class CommentView:
    """One comment, classified as authored prose or machine bookkeeping.

    ``task_comments`` has no author column, so checkpoint-versus-authored is
    the only provenance distinction the data model supports. Inventing an
    author would fabricate state.
    """

    id: int
    task_id: str
    body: str
    created_at: datetime | None
    created_at_raw: str | None
    is_checkpoint: bool

    @property
    def anchor(self) -> str:
        """Stable in-page anchor, so permalinks survive comment growth."""
        return f"c{self.id}"

    @property
    def created_display(self) -> str:
        return format_stamp(self.created_at)


@dataclass(frozen=True, slots=True)
class AttachmentView:
    """One attachment link row joined to its stored blob metadata."""

    hash: str
    filename: str | None
    label: str | None
    mime_type: str | None
    size: int
    size_display: str
    added_at: datetime | None
    storage: str
    status: str
    is_primary: bool

    @property
    def short_hash(self) -> str:
        return self.hash[:12]

    @property
    def display_name(self) -> str:
        return self.filename or self.short_hash


@dataclass(frozen=True, slots=True)
class LinkView:
    """One typed relation, read from the perspective of the viewed task."""

    link_type: str
    direction: LinkDirection
    other_id: str
    other_title: str | None
    other_status: StatusDisplay | None
    created_at: datetime | None

    @property
    def label(self) -> str:
        return relation_label(self.link_type, self.direction)

    @property
    def is_blocker(self) -> bool:
        """True when this relation is something blocking the viewed task."""
        return self.link_type == "blocks" and self.direction == "inbound"


@dataclass(frozen=True, slots=True)
class RefView:
    """One external reference."""

    ref_type: str
    ref_value: str
    label: str | None
    description: str | None

    @property
    def display(self) -> str:
        """Visible text for the ref, without its type.

        The rail prints ``ref_type`` in its own column, so repeating it here
        rendered every ref twice over: ``github  github:agency-ai/repo#123``.
        """
        return self.label or self.ref_value


@dataclass(frozen=True, slots=True)
class AncestorView:
    """One entry in the parent chain, ordered root-first by the payload."""

    id: str
    title: str
    project: str | None = None


@dataclass(frozen=True, slots=True)
class SubtaskView:
    """One direct child task."""

    id: str
    title: str
    status: StatusDisplay
    priority: PriorityDisplay
    has_children: bool = False

    @property
    def is_complete(self) -> bool:
        return self.status.is_terminal


@dataclass(frozen=True, slots=True)
class RollupCounts:
    """Direct-subtask counts, bucketed.

    Only direct children are counted here. Recursive totals come from
    ``get_subtask_progress`` and land on
    :attr:`TaskViewModel.progress_done` / :attr:`TaskViewModel.progress_total`.
    """

    total: int = 0
    open: int = 0
    in_progress: int = 0
    blocked: int = 0
    done: int = 0
    dropped: int = 0
    unknown: int = 0

    @property
    def remaining(self) -> int:
        """Children that still represent work: everything non-terminal."""
        return self.total - self.done - self.dropped

    @property
    def percent_done(self) -> int:
        if self.total == 0:
            return 0
        return int(100 * self.done / self.total)


def rollup_from_statuses(statuses: list[StatusDisplay]) -> RollupCounts:
    """Bucket a list of child statuses into :class:`RollupCounts`."""
    counts = dict.fromkeys(StatusBucket, 0)
    for status in statuses:
        counts[status.bucket] += 1
    return RollupCounts(
        total=len(statuses),
        open=counts[StatusBucket.OPEN],
        in_progress=counts[StatusBucket.IN_PROGRESS],
        blocked=counts[StatusBucket.BLOCKED],
        done=counts[StatusBucket.DONE],
        dropped=counts[StatusBucket.DROPPED],
        unknown=counts[StatusBucket.UNKNOWN],
    )


@dataclass(frozen=True, slots=True)
class TaskViewModel:
    """Everything a reading surface needs about one task, already normalized.

    Assembled by :func:`bloon.view.payload.build_task_view` inside a single
    read transaction, so every field reflects one consistent point in time.
    :attr:`snapshot_at` records when that read happened, which is what the
    staleness cue displays.
    """

    id: str
    title: str
    project: str
    status: StatusDisplay
    priority: PriorityDisplay

    description: str | None = None
    done_when: str | None = None
    claimed_machine: str | None = None
    claimed_session: str | None = None
    claimed_agent: str | None = None
    claimed_at: datetime | None = None
    owner: str | None = None
    tags: tuple[str, ...] = ()
    blocked_by_note: str | None = None
    parent_id: str | None = None
    phase: str = "captured"

    created_at: datetime | None = None
    updated_at: datetime | None = None
    completed_at: datetime | None = None
    started_at: datetime | None = None
    due: datetime | None = None
    defer: datetime | None = None

    ancestors: tuple[AncestorView, ...] = ()
    subtasks: tuple[SubtaskView, ...] = ()
    rollup: RollupCounts = field(default_factory=RollupCounts)
    progress_done: int = 0
    progress_total: int = 0

    comments: tuple[CommentView, ...] = ()
    latest_update: CommentView | None = None

    attachments: tuple[AttachmentView, ...] = ()
    primary_attachment: AttachmentView | None = None

    outbound_links: tuple[LinkView, ...] = ()
    inbound_links: tuple[LinkView, ...] = ()
    refs: tuple[RefView, ...] = ()

    redirected_from: str | None = None
    snapshot_at: datetime | None = None

    @property
    def parent(self) -> AncestorView | None:
        """The immediate parent. ``ancestors`` is root-first, so it is last."""
        return self.ancestors[-1] if self.ancestors else None

    @property
    def root(self) -> AncestorView | None:
        """The topmost ancestor, or ``None`` for a top-level task."""
        return self.ancestors[0] if self.ancestors else None

    @property
    def depth(self) -> int:
        return len(self.ancestors)

    @property
    def blockers(self) -> tuple[LinkView, ...]:
        """Inbound ``blocks`` relations, promoted out of the relations list."""
        return tuple(link for link in self.inbound_links if link.is_blocker)

    @property
    def authored_comments(self) -> tuple[CommentView, ...]:
        return tuple(c for c in self.comments if not c.is_checkpoint)

    @property
    def checkpoint_count(self) -> int:
        return sum(1 for c in self.comments if c.is_checkpoint)

    @property
    def comment_count(self) -> int:
        return len(self.comments)

    @property
    def progress_percent(self) -> int:
        if self.progress_total == 0:
            return 0
        return int(100 * self.progress_done / self.progress_total)

    @property
    def created_display(self) -> str:
        return format_day(self.created_at)

    @property
    def updated_display(self) -> str:
        return format_day(self.updated_at)

    @property
    def snapshot_display(self) -> str:
        return format_stamp(self.snapshot_at)
