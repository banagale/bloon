"""Status and priority normalization for the view layer.

``tasks.status`` is not an enum. A scan of the production database returns 16
distinct values, several of which are punctuation or spelling variants of the
same state (``wontfix``/``wont_fix``, ``in_progress``/``in-progress``,
``cancelled``/``canceled``). Keying styles off exact strings would render the
variants unstyled, and having no fallback would render an unrecognized value
blank.

Two rules follow, and both are load-bearing:

1. :attr:`StatusBucket.UNKNOWN` is a required member, not an error case. A
   status value introduced later by any other command must render sanely
   without a change here.
2. The raw string is always preserved. The bucket drives styling and grouping
   only; it never replaces what the database actually stores.

Priority, by contrast, is a clean domain: exactly ``0,1,2,3``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class StatusBucket(StrEnum):
    """Display bucket a raw status value normalizes into."""

    OPEN = "open"
    IN_PROGRESS = "in_progress"
    BLOCKED = "blocked"
    DONE = "done"
    DROPPED = "dropped"
    UNKNOWN = "unknown"


#: Human label per bucket. Never shown instead of the raw status, only beside
#: it (as a tooltip, an aria-label, or a group heading).
BUCKET_LABELS: dict[StatusBucket, str] = {
    StatusBucket.OPEN: "Open",
    StatusBucket.IN_PROGRESS: "In progress",
    StatusBucket.BLOCKED: "Blocked",
    StatusBucket.DONE: "Done",
    StatusBucket.DROPPED: "Dropped",
    StatusBucket.UNKNOWN: "Unrecognized",
}

#: Every bucket is distinguishable by glyph as well as by hue, so the surface
#: survives color blindness, grayscale printing, and a plain terminal.
BUCKET_GLYPHS: dict[StatusBucket, str] = {
    StatusBucket.OPEN: "○",  # circle
    StatusBucket.IN_PROGRESS: "●",  # filled circle
    StatusBucket.BLOCKED: "⊘",  # circled slash
    StatusBucket.DONE: "✓",  # check
    StatusBucket.DROPPED: "⊗",  # circled times
    StatusBucket.UNKNOWN: "?",
}

#: The measured status domain. Keys are the folded form (see ``_fold``), which
#: is why ``in-progress`` and ``in_progress`` need only one entry each here
#: even though both are stored.
STATUS_BUCKETS: dict[str, StatusBucket] = {
    "open": StatusBucket.OPEN,
    "todo": StatusBucket.OPEN,
    "active": StatusBucket.OPEN,
    "in_progress": StatusBucket.IN_PROGRESS,
    "paused": StatusBucket.IN_PROGRESS,
    "blocked": StatusBucket.BLOCKED,
    "deferred": StatusBucket.BLOCKED,
    "done": StatusBucket.DONE,
    "closed": StatusBucket.DONE,
    "wontfix": StatusBucket.DROPPED,
    "wont_fix": StatusBucket.DROPPED,
    "cancelled": StatusBucket.DROPPED,
    "canceled": StatusBucket.DROPPED,
    "deleted": StatusBucket.DROPPED,
    "archived": StatusBucket.DROPPED,
}

#: Buckets that mean "no further work is expected".
TERMINAL_BUCKETS: frozenset[StatusBucket] = frozenset({StatusBucket.DONE, StatusBucket.DROPPED})

#: Buckets that count against a subtask rollup's remaining work.
ACTIVE_BUCKETS: frozenset[StatusBucket] = frozenset(
    {StatusBucket.OPEN, StatusBucket.IN_PROGRESS, StatusBucket.BLOCKED}
)

PRIORITY_MIN = 0
PRIORITY_MAX = 3

UNKNOWN_STATUS_TEXT = "unknown"
UNKNOWN_PRIORITY_LABEL = "P?"


def _fold(value: str) -> str:
    """Collapse case and separator variants onto one lookup key.

    ``in-progress``, ``In Progress`` and ``in_progress`` are the same state
    stored three ways. Folding separators is not fuzzy matching: it only joins
    variants the bucket table already enumerates, and anything genuinely new
    still falls through to :attr:`StatusBucket.UNKNOWN`.
    """
    folded = value.strip().lower()
    for separator in (" ", "-", "\t"):
        folded = folded.replace(separator, "_")
    while "__" in folded:
        folded = folded.replace("__", "_")
    return folded.strip("_")


@dataclass(frozen=True, slots=True)
class StatusDisplay:
    """A raw status value plus everything a renderer needs to present it."""

    raw: str
    text: str
    bucket: StatusBucket
    label: str
    glyph: str
    is_known: bool

    @property
    def is_terminal(self) -> bool:
        return self.bucket in TERMINAL_BUCKETS

    @property
    def is_active(self) -> bool:
        return self.bucket in ACTIVE_BUCKETS

    @property
    def css_class(self) -> str:
        return f"status-{self.bucket.value.replace('_', '-')}"


@dataclass(frozen=True, slots=True)
class PriorityDisplay:
    """A priority value normalized to a ``P0``-``P3`` label."""

    raw: object
    value: int | None
    label: str
    is_known: bool

    @property
    def css_class(self) -> str:
        return f"priority-p{self.value}" if self.is_known else "priority-unknown"


def bucket_for_status(raw: str | None) -> StatusBucket:
    """Return the display bucket for a raw status value.

    Never raises and never returns ``None``; an unrecognized or missing value
    yields :attr:`StatusBucket.UNKNOWN`.
    """
    if raw is None:
        return StatusBucket.UNKNOWN
    return STATUS_BUCKETS.get(_fold(str(raw)), StatusBucket.UNKNOWN)


def normalize_status(raw: str | None) -> StatusDisplay:
    """Normalize a stored status into a :class:`StatusDisplay`.

    The raw string is carried through untouched in ``raw`` and is what a
    renderer should show; ``bucket`` only selects styling.
    """
    raw_text = "" if raw is None else str(raw)
    bucket = bucket_for_status(raw_text)
    text = raw_text.strip() or UNKNOWN_STATUS_TEXT
    return StatusDisplay(
        raw=raw_text,
        text=text,
        bucket=bucket,
        label=BUCKET_LABELS[bucket],
        glyph=BUCKET_GLYPHS[bucket],
        is_known=bucket is not StatusBucket.UNKNOWN,
    )


def normalize_priority(raw: int | str | None) -> PriorityDisplay:
    """Normalize a stored priority into a ``P0``-``P3`` label.

    The column is an integer in practice, but SQLite type affinity permits
    text, so digit strings are accepted. Anything outside ``0..3`` is reported
    as unknown rather than invented into the scale.
    """
    value: int | None
    try:
        value = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        value = None

    is_known = value is not None and PRIORITY_MIN <= value <= PRIORITY_MAX
    return PriorityDisplay(
        raw=raw,
        value=value,
        label=f"P{value}" if is_known else UNKNOWN_PRIORITY_LABEL,
        is_known=is_known,
    )
