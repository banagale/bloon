"""Tier 1: the self-contained static artifact.

``bloon view`` writes a file and exits. There is no server, no port, and no
process left behind, so the artifact has to carry everything it needs.
"Self-contained" is defined precisely, and this module is where that definition
is enforced:

* the current task's text, rendered;
* its **primary attachment inline**, which is the whole point of the surface;
* raster images embedded as ``data:`` URIs;
* non-primary attachments **listed but not embedded** -- a static file has no
  attachment route, so an action would be a lie;
* navigation limited to the **materialized neighborhood**: the task, its
  parent, its children, and directly-linked tasks. Anything outside that set
  renders inert rather than as a link to a file that was never written.

Artifacts are private. They contain whole task briefs, so they are written
``0600`` inside a ``0700`` directory under ``~/.local/state/bloon/view``
(``XDG_STATE_HOME`` honored), never ``/tmp``. The filename is deterministic per
task, so a path printed an hour ago still points at that task's page.

Retention is the caller's: :func:`cleanup_static` removes artifacts older than
a given age, and ``bloon view --cleanup`` documents the policy.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from urllib.parse import quote

from bloon.db import get_attachment_content
from bloon.view.model import AttachmentView, TaskViewModel
from bloon.view.payload import ViewDatabaseError, build_task_view, readonly_snapshot
from bloon.view.render import render_task_page
from bloon.view.resolver import ContentAttachmentPolicy, StaticResolver
from bloon.view.safety import classify_attachment

logger = logging.getLogger(__name__)

__all__ = [
    "ARTIFACT_SUFFIX",
    "DEFAULT_RETENTION_DAYS",
    "MAX_NEIGHBORHOOD",
    "StaticViewError",
    "artifact_path",
    "cleanup_static",
    "state_dir",
    "write_static_page",
]

#: Default age, in days, at which ``bloon view --cleanup`` drops an artifact.
DEFAULT_RETENTION_DAYS = 14

#: Ceiling on how many pages one invocation materializes. A parent with 100
#: children would otherwise write 101 files to read one. Neighbors past the cap
#: render inert, which is the same honest fallback used for everything outside
#: the neighborhood.
MAX_NEIGHBORHOOD = 64

#: Attachment bytes are read only below this size. Above it, embedding is
#: refused anyway, so reading the blob would be pure cost.
MAX_LOAD_BYTES = 5 * 1024 * 1024

#: Labels worth reading bytes for. Everything else -- HTML, SVG, XML, unknown
#: binaries -- is classified as a download from metadata alone and never read.
RASTER_LABELS = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})

ARTIFACT_SUFFIX = ".html"
FILE_MODE = 0o600
DIR_MODE = 0o700


class StaticViewError(RuntimeError):
    """A static artifact could not be produced. Carries a readable message."""


# --------------------------------------------------------------------------
# Where artifacts live
# --------------------------------------------------------------------------


def state_dir() -> Path:
    """The private directory artifacts are written to.

    ``$XDG_STATE_HOME/bloon/view`` when the variable is set, otherwise
    ``~/.local/state/bloon/view``. State, not cache and not temp: these are
    regenerable, but they are also whole task briefs and must not be
    world-readable in ``/tmp``.
    """
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".local" / "state"
    return root / "bloon" / "view"


def ensure_state_dir(directory: Path | None = None) -> Path:
    """Create bloon's own artifact directory and hold it at ``0700``.

    The ``0700`` is asserted only for bloon-owned state. A user-supplied output
    directory (``bloon view -o some/dir/``) is created with
    :func:`ensure_output_dir` instead, which never changes its permissions:
    tightening a directory the user already owns is not this command's business
    and silently turned ``755`` into ``700`` before.
    """
    path = Path(directory) if directory is not None else state_dir()
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, DIR_MODE)
    except OSError:  # pragma: no cover - a foreign filesystem may refuse
        logger.warning("could not set 0700 on %s", path)
    return path


def ensure_output_dir(directory: Path) -> Path:
    """Create a user-supplied output directory, leaving its mode untouched.

    Unlike :func:`ensure_state_dir`, this never ``chmod``s the directory. The
    artifact files themselves are still written ``0600`` by
    :func:`_write_private`, so the brief stays private without re-permissioning
    a directory the caller chose.
    """
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def artifact_name(task_id: str) -> str:
    """The deterministic filename for a task's page.

    Percent-encoded exactly the way :class:`StaticResolver` builds its hrefs,
    so a link and the file it points at can never disagree, and no task ID can
    escape the directory.
    """
    return quote(str(task_id).strip(), safe="") + ARTIFACT_SUFFIX


def artifact_path(task_id: str, directory: Path | None = None) -> Path:
    """Where a task's artifact would be written, without writing it."""
    base = Path(directory) if directory is not None else state_dir()
    return base / artifact_name(task_id)


# --------------------------------------------------------------------------
# Neighborhood
# --------------------------------------------------------------------------


def neighborhood_ids(task: TaskViewModel, *, limit: int = MAX_NEIGHBORHOOD) -> list[str]:
    """The task plus the neighbors worth materializing, requested task first.

    Parent, then children, then directly-linked tasks. The ancestor chain above
    the parent is deliberately excluded: depth reaches 4, and materializing a
    whole lineage for a page nobody asked for costs more than it returns.
    """
    ordered: list[str] = [task.id]
    seen = {task.id.lower()}

    def add(task_id: str | None) -> None:
        if not task_id or len(ordered) >= limit:
            return
        key = task_id.lower()
        if key in seen:
            return
        seen.add(key)
        ordered.append(task_id)

    parent = task.parent
    add(parent.id if parent else task.parent_id)
    for subtask in task.subtasks:
        add(subtask.id)
    for link in (*task.outbound_links, *task.inbound_links):
        add(link.other_id)

    if len(ordered) >= limit:
        logger.info("neighborhood for %s capped at %d pages", task.id, limit)
    return ordered


# --------------------------------------------------------------------------
# Attachment bytes
# --------------------------------------------------------------------------


def _worth_loading(attachment: AttachmentView) -> bool:
    """Decide from metadata alone whether an attachment's bytes are needed.

    The primary is always read when it fits: it is the document the reader came
    for, and a null ``mime_type`` (60% of the corpus) must not be the reason it
    renders as an unavailable download. Everything else is read only when its
    metadata already points at something displayable, so the 23 stored HTML
    attachments are never even decompressed.
    """
    if not attachment.size or attachment.size > MAX_LOAD_BYTES:
        return False
    if attachment.is_primary:
        return True
    verdict = classify_attachment(attachment.filename, attachment.mime_type, attachment.size)
    return verdict.is_inline or verdict.label in RASTER_LABELS


def load_blobs(
    conn,
    views: Iterable[TaskViewModel],
    db_path: Path,
) -> dict[str, bytes]:
    """Read every attachment body the pages may need, inside the snapshot.

    Rendering happens after the read transaction closes, so the bytes have to
    be materialized first. This is the buffered-delivery decision applied to
    the static surface: ``get_attachment_content`` decompresses to a complete
    ``bytes`` object, so the cap above is a real limit, not a formality.
    """
    blobs: dict[str, bytes] = {}
    for view in views:
        for attachment in view.attachments:
            if attachment.hash in blobs or not _worth_loading(attachment):
                continue
            try:
                content = get_attachment_content(conn, attachment.hash, db_path)
            except Exception:
                logger.warning("could not read attachment %s", attachment.hash, exc_info=True)
                continue
            if content is not None:
                blobs[attachment.hash] = content
    return blobs


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------


class _NeighborhoodResolver(StaticResolver):
    """A :class:`StaticResolver` over an explicit id-to-filename map.

    The base class derives a filename from the task ID, which is right until
    the caller names an output file (``bloon view bl-1 -o /tmp/brief.html``).
    Carrying the real map keeps every cross-link pointing at a file that was
    actually written.
    """

    def __init__(self, filenames: dict[str, str], **kwargs) -> None:
        super().__init__(filenames.keys(), **kwargs)
        self._filenames = {key.lower(): value for key, value in filenames.items()}

    def task_href(self, task_id: str) -> str | None:
        name = self._filenames.get((task_id or "").strip().lower())
        return quote(name, safe="") if name else None


def _write_private(path: Path, text: str) -> None:
    """Write a file that only its owner can read.

    ``O_CREAT`` with mode 0600 covers creation; the explicit ``chmod`` covers
    the rewrite case, where an existing file keeps whatever mode it had.
    ``O_NOFOLLOW`` refuses to follow a pre-existing symlink at ``path``: a
    planted link (``ln -s ~/.ssh/authorized_keys out.html``) would otherwise be
    written through, so the open fails with ``ELOOP`` instead.
    """
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, FILE_MODE)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    try:
        os.chmod(path, FILE_MODE)
    except OSError:  # pragma: no cover - a foreign filesystem may refuse
        logger.warning("could not set 0600 on %s", path)


def _plan_output(main_id: str, ids: Sequence[str], dest: Path | str | None) -> tuple[Path, dict]:
    """Resolve the output directory and the filename for each page."""
    if dest is None:
        directory = ensure_state_dir()
        main_name = artifact_name(main_id)
    else:
        target = Path(dest).expanduser()
        if target.is_dir() or (not target.suffix and not target.exists()):
            directory = ensure_output_dir(target)
            main_name = artifact_name(main_id)
        else:
            directory = ensure_output_dir(target.parent)
            main_name = target.name

    filenames = {main_id: main_name}
    for task_id in ids:
        if task_id != main_id:
            filenames[task_id] = artifact_name(task_id)
    return directory, filenames


def write_static_page(
    task_id: str,
    dest: Path | str | None = None,
    *,
    db_path: Path | str | None = None,
    neighborhood: bool = True,
) -> Path:
    """Render a task to a self-contained HTML file and return its path.

    Args:
        task_id: The task to render. Must already be resolved to an ID.
        dest: An output directory, or an explicit file path for the requested
            task. Defaults to the private state directory.
        db_path: Database to read. Defaults to the configured one.
        neighborhood: Materialize parent, children, and linked tasks so their
            links resolve. With ``False`` only the requested task is written and
            every cross-link renders inert.

    Returns:
        The path of the requested task's page.

    Raises:
        StaticViewError: When the task does not exist or the artifact cannot be
            written. Never a traceback into the caller's face.
    """
    if db_path is None:
        from bloon.config import get_db_path

        db_path = get_db_path()
    database = Path(db_path)

    try:
        with readonly_snapshot(database) as conn:
            task = build_task_view(conn, task_id, database)
            if task is None:
                raise StaticViewError(f"Task {task_id} not found in {database}.")
            ids = neighborhood_ids(task) if neighborhood else [task.id]
            views: dict[str, TaskViewModel] = {task.id: task}
            for other_id in ids[1:]:
                other = build_task_view(conn, other_id, database)
                if other is not None:
                    views[other.id] = other
                else:
                    logger.debug("neighbor %s vanished before materialization", other_id)
            blobs = load_blobs(conn, views.values(), database)
    except ViewDatabaseError as exc:
        raise StaticViewError(str(exc)) from exc

    # Everything below runs with the read transaction closed. Rendering a large
    # page while holding SQLite's SHARED lock stalls every writer on the
    # database, and this surface has no reason to hold it for that long.
    directory, filenames = _plan_output(task.id, list(views), dest)
    resolver = _NeighborhoodResolver(filenames, image_loader=lambda a: blobs.get(a.hash))
    policy = ContentAttachmentPolicy(lambda a: blobs.get(a.hash))

    written: list[Path] = []
    try:
        for view in views.values():
            html = render_task_page(view, resolver, attachments_policy=policy)
            path = directory / filenames[view.id]
            _write_private(path, html)
            written.append(path)
    except OSError as exc:
        raise StaticViewError(f"Could not write the page: {exc}") from exc

    logger.info("wrote %d page(s) for %s under %s", len(written), task.id, directory)
    return directory / filenames[task.id]


# --------------------------------------------------------------------------
# Retention
# --------------------------------------------------------------------------


def iter_artifacts(directory: Path | None = None) -> Iterator[Path]:
    """Every artifact file in the state directory, if it exists at all."""
    base = Path(directory) if directory is not None else state_dir()
    if not base.is_dir():
        return
    yield from sorted(base.glob("*" + ARTIFACT_SUFFIX))


def cleanup_static(
    older_than_days: int = DEFAULT_RETENTION_DAYS,
    directory: Path | None = None,
) -> list[Path]:
    """Delete artifacts last modified more than ``older_than_days`` ago.

    Artifacts are regenerable by construction: ``bloon view <id>`` rewrites the
    same path from the database. Nothing here is a record of anything, so the
    retention policy is free to be blunt. ``0`` removes every artifact.

    Returns the paths removed, so the caller can report a count.
    """
    cutoff = time.time() - max(0, older_than_days) * 86400
    removed: list[Path] = []
    for path in iter_artifacts(directory):
        try:
            if path.stat().st_mtime > cutoff:
                continue
            path.unlink()
        except OSError:  # pragma: no cover - racing another cleanup
            logger.debug("could not remove %s", path, exc_info=True)
            continue
        removed.append(path)
    if removed:
        logger.info("removed %d static artifact(s)", len(removed))
    return removed
