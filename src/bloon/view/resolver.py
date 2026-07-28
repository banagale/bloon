"""The renderer/transport seam.

:mod:`bloon.view.render` produces the same HTML whether the page is served by
:mod:`bloon.view.server` or written to disk as a self-contained artifact. The
only difference between those two worlds is *where things live*, and that
difference is carried entirely by the two policy objects defined here.

A nullable ``base_url`` string cannot express any of what actually differs:

* **Route shape.** A served page links tasks at ``/bl-152`` and attachments at
  ``/a/<hash>``. A static artifact links a sibling file, ``bl-152.html``.
* **Download policy.** ``/a/<hash>`` renders, ``/a/<hash>?download=1`` sends
  ``Content-Disposition: attachment``. A static artifact has neither route.
* **Missing destinations.** A static artifact materializes only the immediate
  neighborhood. Everything outside it must render as *inert text*, not as a
  link to a file that was never written. ``None`` is a real answer here, and
  the renderer's only job is to honor it.
* **Embedding.** A static page carries raster images as ``data:`` URIs; a
  served page points at a route.

Making those policies explicit is what keeps ``render.py`` free of transport
conditionals. There is no ``if base_url is None`` anywhere in the renderer:
it asks for a URL, and renders inert markup when it does not get one.
"""

from __future__ import annotations

import base64
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Protocol, runtime_checkable
from urllib.parse import quote

from bloon.view.model import AttachmentView
from bloon.view.safety import (
    DEFAULT_INLINE_SIZE_LIMIT,
    AttachmentDisposition,
    Disposition,
    classify_attachment,
    safe_url,
)

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_EMBED_LIMIT",
    "AttachmentPolicy",
    "ContentAttachmentPolicy",
    "LinkResolver",
    "MetadataAttachmentPolicy",
    "ResolvedAttachment",
    "ServedResolver",
    "StaticResolver",
]

#: Ceiling on what a static artifact will embed as a ``data:`` URI. Base64
#: inflates by a third and the whole document is held in memory by the browser,
#: so this sits well below the inline classification limit.
DEFAULT_EMBED_LIMIT = 2 * 1024 * 1024

#: Bytes handed to :func:`~bloon.view.safety.classify_attachment` for sniffing.
SNIFF_BYTES = 4096


# --------------------------------------------------------------------------
# Link resolution
# --------------------------------------------------------------------------


@runtime_checkable
class LinkResolver(Protocol):
    """Where the renderer's outbound destinations live.

    Every method may return ``None``, which always means the same thing: the
    destination does not exist in this transport, so render inert markup
    rather than a link that would fail.
    """

    #: Whether re-requesting a page from this transport can return newer bytes.
    #: A file on disk cannot, so a control offering to refresh one is a lie.
    is_live: bool

    def task_href(self, task_id: str) -> str | None:
        """URL for another task's page, or ``None`` if it is not reachable."""
        ...

    def attachment_href(self, hash: str, *, download: bool = False) -> str | None:
        """URL for an attachment's bytes, or ``None`` if not addressable."""
        ...

    def image_src(self, attachment: AttachmentView) -> str | None:
        """``src`` for an inline image: a route, a ``data:`` URI, or ``None``."""
        ...

    def search_href(self, q: str = "") -> str | None:
        """URL for the search route. With no ``q`` this is the form action."""
        ...


class ServedResolver:
    """Routes for the live foreground server.

    ``/`` index, ``/<id>`` task, ``/a/<hash>`` attachment, ``/search?q=``.
    Task IDs and hashes are percent-encoded, so a malformed ID cannot escape
    its path segment.
    """

    is_live = True

    def task_href(self, task_id: str) -> str | None:
        task_id = (task_id or "").strip()
        if not task_id:
            return None
        return "/" + quote(task_id, safe="")

    def attachment_href(self, hash: str, *, download: bool = False) -> str | None:
        digest = (hash or "").strip()
        if not digest:
            return None
        href = "/a/" + quote(digest, safe="")
        return f"{href}?download=1" if download else href

    def image_src(self, attachment: AttachmentView) -> str | None:
        return self.attachment_href(attachment.hash)

    def search_href(self, q: str = "") -> str | None:
        return f"/search?q={quote(q, safe='')}" if q else "/search"


class StaticResolver:
    """Sibling-file links for a self-contained artifact.

    "Self-contained" is defined precisely: the current task's text, its primary
    attachment rendered inline, raster images embedded as ``data:`` URIs, and
    navigation limited to the neighborhood that was actually materialized.

    A task outside ``materialized`` yields ``None`` from :meth:`task_href`, and
    the renderer presents it as inert text. That is the honest rendering: the
    file does not exist, and a link to it would 404 off the local disk.
    """

    is_live = False

    def __init__(
        self,
        materialized: Iterable[str] = (),
        *,
        suffix: str = ".html",
        image_loader: Callable[[AttachmentView], bytes | None] | None = None,
        embed_limit: int = DEFAULT_EMBED_LIMIT,
    ) -> None:
        self.materialized = {str(task_id).lower() for task_id in materialized}
        self.suffix = suffix
        self.image_loader = image_loader
        self.embed_limit = embed_limit

    def task_href(self, task_id: str) -> str | None:
        task_id = (task_id or "").strip()
        if not task_id or task_id.lower() not in self.materialized:
            return None
        return quote(task_id, safe="") + self.suffix

    def attachment_href(self, hash: str, *, download: bool = False) -> str | None:
        """Always ``None``: a static artifact has no attachment route.

        Non-primary attachments are listed for the record, never fetched.
        """
        return None

    def image_src(self, attachment: AttachmentView) -> str | None:
        """Embed a raster image as a ``data:`` URI, when one is available."""
        if self.image_loader is None:
            return None
        if attachment.size and attachment.size > self.embed_limit:
            logger.debug("not embedding %s: %d bytes", attachment.hash, attachment.size)
            return None
        try:
            content = self.image_loader(attachment)
        except Exception:  # pragma: no cover - a loader failure must not break a page
            logger.warning("image loader failed for %s", attachment.hash, exc_info=True)
            return None
        if not content or len(content) > self.embed_limit:
            return None
        verdict = classify_attachment(
            attachment.filename,
            attachment.mime_type,
            len(content),
            content[:SNIFF_BYTES],
        )
        if verdict.disposition is not Disposition.INLINE_IMAGE:
            logger.debug("refusing to embed %s: %s", attachment.hash, verdict.reason)
            return None
        encoded = base64.b64encode(content).decode("ascii")
        # safe_url is the gate, not a formality: only base64 raster data URIs
        # survive it, so a mislabelled SVG can never reach an <img src>.
        return safe_url(f"data:{verdict.content_type};base64,{encoded}")

    def search_href(self, q: str = "") -> str | None:
        """Always ``None``: search is a server route with no static equivalent."""
        return None


# --------------------------------------------------------------------------
# Attachment content policy
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ResolvedAttachment:
    """What the renderer is permitted to show for one attachment.

    ``text`` is populated only for dispositions that display as text. It is
    ``None`` whenever content was not loaded, which the renderer treats the
    same way it treats a download: header only, no body.
    """

    disposition: AttachmentDisposition
    text: str | None = None

    @property
    def kind(self) -> Disposition:
        return self.disposition.disposition

    @property
    def has_body(self) -> bool:
        """True when there is something to render inline."""
        if self.kind is Disposition.INLINE_IMAGE:
            return True
        return self.disposition.is_inline and self.text is not None


@runtime_checkable
class AttachmentPolicy(Protocol):
    """Decides what an attachment may show, and supplies the content if so."""

    def resolve(self, attachment: AttachmentView) -> ResolvedAttachment:
        ...


class MetadataAttachmentPolicy:
    """Classify from stored metadata alone and never load content.

    This is the renderer's default. It keeps ``render.py`` free of I/O: every
    attachment resolves to a header row with a download action, which is
    exactly right for a caller that has no database handle. Callers that can
    read blobs pass :class:`ContentAttachmentPolicy` instead.
    """

    def __init__(self, *, inline_size_limit: int = DEFAULT_INLINE_SIZE_LIMIT) -> None:
        self.inline_size_limit = inline_size_limit

    def resolve(self, attachment: AttachmentView) -> ResolvedAttachment:
        verdict = classify_attachment(
            attachment.filename,
            attachment.mime_type,
            attachment.size,
            b"",
            inline_size_limit=self.inline_size_limit,
        )
        return ResolvedAttachment(verdict)


class ContentAttachmentPolicy:
    """Load an attachment's bytes, classify them, and decode displayable text.

    Classification runs against the real leading bytes, so the sniff can demote
    a mislabelled file. It can never promote one: an ``.md`` file whose content
    starts with ``<html`` is a download.
    """

    def __init__(
        self,
        loader: Callable[[AttachmentView], bytes | None],
        *,
        inline_size_limit: int = DEFAULT_INLINE_SIZE_LIMIT,
    ) -> None:
        self.loader = loader
        self.inline_size_limit = inline_size_limit

    def resolve(self, attachment: AttachmentView) -> ResolvedAttachment:
        try:
            content = self.loader(attachment)
        except Exception:  # pragma: no cover - a loader failure must not break a page
            logger.warning("attachment loader failed for %s", attachment.hash, exc_info=True)
            content = None

        if content is None:
            verdict = classify_attachment(
                attachment.filename,
                attachment.mime_type,
                attachment.size,
                b"",
                inline_size_limit=self.inline_size_limit,
            )
            return ResolvedAttachment(verdict)

        verdict = classify_attachment(
            attachment.filename,
            attachment.mime_type,
            len(content),
            content[:SNIFF_BYTES],
            inline_size_limit=self.inline_size_limit,
        )
        if verdict.disposition in _TEXT_DISPOSITIONS:
            return ResolvedAttachment(verdict, content.decode("utf-8", "replace"))
        return ResolvedAttachment(verdict)


_TEXT_DISPOSITIONS = frozenset(
    {Disposition.INLINE_MARKDOWN, Disposition.INLINE_TEXT, Disposition.INLINE_JSON}
)
