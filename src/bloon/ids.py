"""Task ID shape recognition for bloon.

Friendly task IDs are ``<prefix>-<seq>`` where ``prefix`` is a lowercase
alphanumeric project prefix and ``seq`` is an integer (minted by the
per-machine band allocator in ``db._allocate_next_task_id``). Some legacy
databases also hold hash-style ``bl-`` + 4 hex IDs. ``is_valid_id`` recognizes
both shapes so callers can tell a mistyped task reference apart from a
freeform external blocker string.
"""

import re

# Legacy hash-style IDs: ``bl-`` followed by exactly 4 hex characters.
_LEGACY_HASH_RE = re.compile(r"^bl-[0-9a-f]{4}$")

# Real friendly IDs: lowercase alphanumeric prefix, a hyphen, then an integer.
_FRIENDLY_RE = re.compile(r"^[a-z][a-z0-9]*-[0-9]+$")


def normalize_prefix(prefix: str) -> str:
    """Validate a project prefix before it can be stored or used to mint IDs."""
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", prefix):
        raise ValueError(
            "Invalid project prefix: use --prefix with an ASCII letter followed "
            "by letters or digits (no whitespace or punctuation)."
        )
    return prefix.lower()


def parse_friendly_id(task_id: str) -> tuple[str, int] | None:
    """Split a numeric task ID; malformed and hash-style IDs have no sequence."""
    if not _FRIENDLY_RE.fullmatch(task_id):
        return None
    prefix, sequence = task_id.rsplit("-", 1)
    return prefix, int(sequence)


def is_valid_id(id: str, prefixes: set[str] | None = None) -> bool:
    """Return True if ``id`` has the shape of a bloon task ID.

    Real IDs are ``<prefix>-<seq>`` (seq an integer); legacy IDs are ``bl-``
    plus 4 hex. When ``prefixes`` is supplied, the ``<prefix>`` part of a
    friendly ID must be one of those registered prefixes, so freeform external
    blockers such as ``"release-2"`` are not mistaken for task IDs.
    """
    if not id:
        return False

    if _LEGACY_HASH_RE.match(id):
        return True

    if not _FRIENDLY_RE.match(id):
        return False

    if prefixes is not None:
        prefix = id.rsplit("-", 1)[0]
        return prefix in prefixes

    return True
