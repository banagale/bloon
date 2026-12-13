"""Security core for the viewer.

Every byte of task content the viewer displays is untrusted. Comments and
attachments are agent-authored and routinely quote text ingested from the web,
and the live corpus already stores HTML attachments. This module is the single
place where that content is made inert, so the XSS fixture suite has one target.

Four independent defenses, none of which relies on another being correct:

1. :func:`render_markdown` renders with raw-HTML escaping on, so no stored
   markup ever reaches the document as markup.
2. :func:`safe_url` is a scheme allowlist. Anything not explicitly permitted
   becomes ``None`` and the caller renders inert text.
3. :func:`classify_attachment` is a safety allowlist, not a MIME guess. It
   answers "is this safe to display?", never "what is this?", and can never
   promote content to an active HTML type.
4. :func:`sanitize_header_value` strips CR/LF, because
   ``BaseHTTPRequestHandler.send_header()`` does not, and attachment filenames
   are task-controlled data.
"""

from __future__ import annotations

import base64
import hashlib
import html as _html
import json
import logging
import re
import threading
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import quote, unquote

import mistune
from mistune.renderers.html import HTMLRenderer

logger = logging.getLogger(__name__)

__all__ = [
    "AttachmentDisposition",
    "CONTENT_SECURITY_POLICY",
    "DEFAULT_INLINE_SIZE_LIMIT",
    "Disposition",
    "MARKDOWN_PLUGINS",
    "autolink_task_ids",
    "build_content_security_policy",
    "classify_attachment",
    "content_disposition",
    "csp_source_hash",
    "escape_html",
    "render_markdown",
    "safe_url",
    "sanitize_filename",
    "sanitize_header_value",
    "security_headers",
    "strip_terminal_sequences",
]


# --------------------------------------------------------------------------
# URL allowlist
# --------------------------------------------------------------------------

ALLOWED_SCHEMES: frozenset[str] = frozenset({"http", "https", "mailto"})

# Only base64 raster images. `data:text/html` and `data:image/svg+xml` are
# script execution contexts and are not on this list.
_SAFE_DATA_URL_RE = re.compile(
    r"^data:image/(?:png|jpe?g|gif|webp);base64,[A-Za-z0-9+/=]+$",
    re.IGNORECASE,
)

_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.\-]*):")

# C0 controls, DEL, and C1 controls, but never the whitespace a terminal needs
# to lay text out: TAB (\x09) and LINE FEED (\x0a) are preserved. Everything
# else in these ranges -- ESC (\x1b), the 8-bit CSI/OSC introducers in
# \x80-\x9f, carriage return, and the rest -- is stripped, so an
# agent-authored comment cannot smuggle a terminal escape or an OSC 52
# clipboard-write payload through a read-only reading surface.
_TERMINAL_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def strip_terminal_sequences(text: str | None) -> str:
    """Remove terminal control sequences from text bound for a terminal.

    Task content (titles, comments, done_when, attachment text) is untrusted:
    it is agent-authored and routinely quotes text ingested from the web. A raw
    ESC byte reaching the terminal can reposition the cursor, rewrite prior
    output, or -- via OSC 52 -- write the user's clipboard. This is the output
    boundary for ``bloon read`` and ``bloon comment --list`` where that content
    is neutralized. TAB and newline are kept so layout survives.
    """
    if not text:
        return ""
    return _TERMINAL_CONTROL_RE.sub("", str(text))


# C0 controls, DEL, C1 controls, Unicode spaces, and the zero-width characters
# browsers ignore when resolving a URL. Removed before the scheme is read, so
# neither `java\nscript:` nor a zero-width-split `javascript:` reaches a browser
# as a scheme the allowlist never saw.
_URL_STRIP_RE = re.compile(
    "[\x00-\x20\x7f-\xa0\u1680\u180e\u2000-\u200f\u2028\u2029\u202f\u205f\u2060\u3000\ufeff]"
)
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _decode_entities(value: str) -> str:
    """Resolve HTML entities repeatedly so `&amp;#58;` cannot hide a colon."""
    for _ in range(3):
        decoded = _html.unescape(value)
        if decoded == value:
            break
        value = decoded
    return value


def _percent_decode(value: str) -> str:
    for _ in range(3):
        decoded = unquote(value)
        if decoded == value:
            break
        value = decoded
    return value


def _scheme_of(url: str) -> str | None:
    match = _SCHEME_RE.match(url)
    return match.group(1).lower() if match else None


def _is_safe_form(url: str) -> bool:
    """Check one normalized spelling of a URL against the allowlist."""
    if not url:
        return False
    if _SAFE_DATA_URL_RE.match(url):
        return True
    scheme = _scheme_of(url)
    if scheme is None:
        # Relative path, query, or fragment. A bare `foo:bar` has a scheme and
        # is handled above, so anything reaching here cannot navigate.
        return True
    return scheme in ALLOWED_SCHEMES


def safe_url(url: str | None) -> str | None:
    """Return ``url`` if its scheme is allowlisted, otherwise ``None``.

    Permitted: ``http``, ``https``, ``mailto``, relative/anchor references, and
    base64 raster ``data:`` images. Rejected: ``javascript:``, ``vbscript:``,
    ``file:``, ``data:`` of any other media type, and every scheme not named.

    The URL is checked in three spellings -- as written, entity-decoded, and
    percent-decoded -- and must be safe in all of them. Control characters,
    newlines, and zero-width characters are removed before the scheme is read,
    because browsers ignore them too.

    Returns the cleaned URL. Callers must still HTML-escape it before placing
    it in an attribute; :func:`render_markdown` does.
    """
    if not url:
        return None

    cleaned = _CONTROL_RE.sub("", url).strip()
    if not cleaned:
        return None

    probe = _URL_STRIP_RE.sub("", cleaned)
    candidates = (probe, _decode_entities(probe), _percent_decode(_decode_entities(probe)))
    for candidate in candidates:
        if not _is_safe_form(candidate.strip()):
            logger.debug("safe_url rejected %r (normalized %r)", url, candidate)
            return None
    return cleaned


def _is_external(url: str) -> bool:
    return _scheme_of(url) in {"http", "https", "mailto"}


# --------------------------------------------------------------------------
# Markdown
# --------------------------------------------------------------------------

MARKDOWN_PLUGINS: tuple[str, ...] = ("table", "strikethrough", "task_lists", "url")

_UNSAFE_LINK_TITLE = "link removed: unsafe URL scheme"


def escape_html(text: str | None) -> str:
    """HTML-escape text for insertion into an element or a quoted attribute."""
    if not text:
        return ""
    return _html.escape(str(text), quote=True)


class _SafeRenderer(HTMLRenderer):
    """HTML renderer that drops links whose scheme is not allowlisted.

    ``mistune`` rewrites harmful URLs to ``#harmful-link``, which keeps a live
    anchor pointing somewhere meaningless. Rendering the label as inert text
    instead makes the rejection visible and leaves nothing clickable.
    """

    def __init__(self) -> None:
        # Escaping is not a caller option. ``create_markdown``'s own ``escape``
        # argument is ignored once a renderer instance is supplied, so the
        # invariant has to live here or it lives nowhere.
        super().__init__(escape=True)

    def safe_url(self, url: str) -> str:
        checked = safe_url(url)
        return escape_html(checked) if checked is not None else "#unsafe-link"

    def link(self, text: str, url: str, title: str | None = None) -> str:
        checked = safe_url(url)
        if checked is None:
            return f'<span class="unsafe-link" title="{_UNSAFE_LINK_TITLE}">{text}</span>'
        attrs = f'href="{escape_html(checked)}"'
        if title:
            attrs += f' title="{escape_html(title)}"'
        if _is_external(checked):
            attrs += ' rel="noopener noreferrer"'
        return f"<a {attrs}>{text}</a>"

    def image(self, text: str, url: str, title: str | None = None) -> str:
        checked = safe_url(url)
        alt = escape_html(_html.unescape(re.sub(r"<[^>]*>", "", text)))
        if checked is None:
            return f'<span class="unsafe-image" title="{_UNSAFE_LINK_TITLE}">{alt}</span>'
        attrs = f'src="{escape_html(checked)}" alt="{alt}"'
        if title:
            attrs += f' title="{escape_html(title)}"'
        return f"<img {attrs} />"


_local = threading.local()


def _markdown() -> Callable[[str], str]:
    """Per-thread markdown instance.

    ``mistune`` parsers carry mutable state across a render, so one shared
    instance is not safe for the threading HTTP server.
    """
    instance = getattr(_local, "markdown", None)
    if instance is None:
        instance = mistune.create_markdown(
            renderer=_SafeRenderer(),
            plugins=list(MARKDOWN_PLUGINS),
        )
        _local.markdown = instance
    return instance


def render_markdown(text: str | None) -> str:
    """Render markdown to HTML with raw HTML escaped and links allowlisted.

    Raw HTML in the source is emitted as visible escaped text, never as markup.
    """
    if not text:
        return ""
    rendered = _markdown()(str(text))
    return rendered if isinstance(rendered, str) else str(rendered)


# --------------------------------------------------------------------------
# Task ID autolinking
# --------------------------------------------------------------------------

# Tightened past a plain `\b`: a leading or trailing word character or hyphen
# means the match is part of a longer token (`some-pd-12-thing`), not an ID.
_TASK_ID_RE = re.compile(r"(?<![\w\-])([a-z]{2,4}-\d+)(?![\w\-])")

_TAG_RE = re.compile(r"<[^>]*>", re.DOTALL)
_TAG_NAME_RE = re.compile(r"^</?\s*([A-Za-z][A-Za-z0-9]*)")

# 56% of comments carry a bare task ID and many quote them as literals.
# Linkifying inside code corrupts copy semantics; inside an anchor it produces
# nested anchors.
_NO_LINK_TAGS: frozenset[str] = frozenset({"code", "pre", "a", "script", "style", "textarea"})


def _parse_tag(tag: str) -> tuple[str | None, bool, bool]:
    match = _TAG_NAME_RE.match(tag)
    if match is None:
        return None, False, False
    return match.group(1).lower(), tag.startswith("</"), tag.rstrip().endswith("/>")


def autolink_task_ids(
    html_or_text: str,
    known_ids: Iterable[str],
    href_for: Callable[[str], str | None],
) -> str:
    """Turn bare task IDs into links, skipping code, pre, and anchor spans.

    ``html_or_text`` must already be escaped or renderer-produced HTML: this
    function inserts markup and does not escape its input.

    An ID is linked only when it is in ``known_ids`` and ``href_for`` returns a
    URL that passes :func:`safe_url`. Every other case degrades to the original
    plain text, so a false positive costs nothing.
    """
    if not html_or_text:
        return ""

    ids = {str(task_id).lower() for task_id in known_ids}
    if not ids:
        return html_or_text

    def _replace(match: re.Match[str]) -> str:
        task_id = match.group(1)
        if task_id.lower() not in ids:
            return task_id
        href = href_for(task_id)
        if not href:
            return task_id
        checked = safe_url(href)
        if checked is None:
            logger.debug("autolink dropped unsafe href %r for %s", href, task_id)
            return task_id
        return f'<a href="{escape_html(checked)}" class="task-link">{escape_html(task_id)}</a>'

    out: list[str] = []
    position = 0
    skip_depth = 0
    for tag_match in _TAG_RE.finditer(html_or_text):
        segment = html_or_text[position : tag_match.start()]
        out.append(segment if skip_depth else _TASK_ID_RE.sub(_replace, segment))

        tag = tag_match.group(0)
        name, closing, self_closing = _parse_tag(tag)
        if name in _NO_LINK_TAGS and not self_closing:
            skip_depth = max(0, skip_depth - 1) if closing else skip_depth + 1
        out.append(tag)
        position = tag_match.end()

    tail = html_or_text[position:]
    out.append(tail if skip_depth else _TASK_ID_RE.sub(_replace, tail))
    return "".join(out)


# --------------------------------------------------------------------------
# Attachment safety classification
# --------------------------------------------------------------------------

DEFAULT_INLINE_SIZE_LIMIT = 5 * 1024 * 1024

OCTET_STREAM = "application/octet-stream"


class Disposition(StrEnum):
    """How an attachment may be presented. Not a media type."""

    INLINE_MARKDOWN = "inline_markdown"
    INLINE_TEXT = "inline_text"
    INLINE_JSON = "inline_json"
    INLINE_IMAGE = "inline_image"
    DOWNLOAD = "download"


@dataclass(frozen=True, slots=True)
class AttachmentDisposition:
    """The verdict for one attachment.

    ``content_type`` is what may be sent on the wire. Downloads always get
    ``application/octet-stream``; ``label`` carries the best-guess media type
    for display only and is never used as a response header.
    """

    disposition: Disposition
    content_type: str
    label: str
    reason: str

    @property
    def is_inline(self) -> bool:
        return self.disposition is not Disposition.DOWNLOAD

    @property
    def is_download(self) -> bool:
        return self.disposition is Disposition.DOWNLOAD


# The complete inline allowlist. Nothing outside this mapping is ever shown.
_INLINE_TYPES: dict[str, tuple[Disposition, str]] = {
    "text/markdown": (Disposition.INLINE_MARKDOWN, "text/markdown; charset=utf-8"),
    "text/plain": (Disposition.INLINE_TEXT, "text/plain; charset=utf-8"),
    "application/json": (Disposition.INLINE_JSON, "application/json; charset=utf-8"),
    "image/png": (Disposition.INLINE_IMAGE, "image/png"),
    "image/jpeg": (Disposition.INLINE_IMAGE, "image/jpeg"),
    "image/gif": (Disposition.INLINE_IMAGE, "image/gif"),
    "image/webp": (Disposition.INLINE_IMAGE, "image/webp"),
}

# Types that execute script in a browser. Any signal naming one of these forces
# a download, including the content sniff: sniffing may demote, never promote.
_ACTIVE_TYPES: frozenset[str] = frozenset(
    {
        "text/html",
        "application/xhtml+xml",
        "image/svg+xml",
        "text/xml",
        "application/xml",
        "text/javascript",
        "application/javascript",
        "application/x-javascript",
        "application/ecmascript",
        "text/ecmascript",
        "application/xslt+xml",
        "application/mathml+xml",
        "text/vtt",
    }
)

_EXTENSION_TYPES: dict[str, str] = {
    "md": "text/markdown",
    "markdown": "text/markdown",
    "txt": "text/plain",
    "text": "text/plain",
    "log": "text/plain",
    "json": "application/json",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    # Named so they resolve to an active type and are force-downloaded rather
    # than falling through to the unknown branch by accident.
    "html": "text/html",
    "htm": "text/html",
    "xhtml": "application/xhtml+xml",
    "svg": "image/svg+xml",
    "xml": "application/xml",
    "xsl": "application/xslt+xml",
    "js": "text/javascript",
    "mjs": "text/javascript",
}

_IMAGE_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)

_LEADING_WHITESPACE = "\ufeff \t\r\n\x0b\x0c"

_ACTIVE_SNIFF_PREFIXES: tuple[str, ...] = (
    "<!doctype html",
    "<html",
    "<head",
    "<body",
    "<script",
    "<svg",
    "<?xml",
    "<!entity",
    "<iframe",
)


def _normalize_mime(value: str | None) -> str | None:
    """Lowercase a media type and drop parameters. Empty values become None."""
    if not value:
        return None
    mime = value.split(";", 1)[0].strip().lower()
    return mime or None


def _extension_of(filename: str | None) -> str:
    if not filename:
        return ""
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def _sniff(content_head: bytes | None) -> str | None:
    """Best-effort media type from leading bytes. Only ever demotes."""
    if not content_head:
        return None
    for magic, mime in _IMAGE_MAGIC:
        if content_head.startswith(magic):
            return mime
    if content_head[:4] == b"RIFF" and content_head[8:12] == b"WEBP":
        return "image/webp"
    if content_head.startswith(b"%PDF-"):
        return "application/pdf"
    if content_head.startswith(b"PK\x03\x04"):
        return "application/zip"

    text = content_head.decode("utf-8", "replace")
    head = text.lstrip(_LEADING_WHITESPACE).lower()
    if head.startswith(_ACTIVE_SNIFF_PREFIXES):
        if head.startswith("<svg"):
            return "image/svg+xml"
        if head.startswith(("<?xml", "<!entity")):
            return "application/xml"
        return "text/html"

    if _looks_binary(content_head):
        return OCTET_STREAM
    stripped = text.strip()
    if stripped.startswith(("{", "[")):
        try:
            json.loads(stripped)
        except ValueError:
            # A truncated head cannot parse. Text is the safe label either way.
            return "text/plain"
        return "application/json"
    return "text/plain"


def _looks_binary(content_head: bytes | None) -> bool:
    if not content_head:
        return False
    if b"\x00" in content_head:
        return True
    try:
        content_head.decode("utf-8")
    except UnicodeDecodeError:
        # A multi-byte sequence cut by the head boundary is not evidence of a
        # binary file, so only a failure well inside the buffer counts.
        try:
            content_head[:-4].decode("utf-8")
        except UnicodeDecodeError:
            return True
    return False


def classify_attachment(
    filename: str | None,
    stored_mime: str | None,
    size: int | None,
    content_head: bytes | None = b"",
    *,
    inline_size_limit: int = DEFAULT_INLINE_SIZE_LIMIT,
) -> AttachmentDisposition:
    """Decide whether an attachment may be displayed, never what it is.

    ``stored_mime`` is untrustworthy (60% of the live corpus stores NULL), so
    the *label* resolves stored -> extension -> content sniff. The *disposition*
    is decided only by the inline allowlist.

    Force-download rules, in order of precedence:

    * any signal -- stored type, extension, or sniff -- naming an active type
      (HTML, XHTML, SVG, XML, script). The classifier can never return an
      inline disposition for ``text/html`` or ``image/svg+xml``.
    * unknown or missing size, or size above ``inline_size_limit``.
    * a resolved type outside the allowlist.
    * binary bytes under a text label, or a raster label whose magic bytes do
      not match. Images must be proven by their content, not by their name.
    """
    stored = _normalize_mime(stored_mime)
    extension = _extension_of(filename)
    from_extension = _EXTENSION_TYPES.get(extension)
    sniffed = _sniff(content_head)

    label = stored or from_extension or sniffed or OCTET_STREAM

    for signal in (stored, from_extension, sniffed):
        if signal in _ACTIVE_TYPES:
            return AttachmentDisposition(
                Disposition.DOWNLOAD, OCTET_STREAM, label, f"active content type ({signal})"
            )

    if size is None:
        return AttachmentDisposition(Disposition.DOWNLOAD, OCTET_STREAM, label, "unknown size")
    if size > inline_size_limit:
        return AttachmentDisposition(
            Disposition.DOWNLOAD, OCTET_STREAM, label, f"exceeds inline limit ({size} bytes)"
        )

    allowed = _INLINE_TYPES.get(label)
    if allowed is None:
        return AttachmentDisposition(
            Disposition.DOWNLOAD, OCTET_STREAM, label, f"not on inline allowlist ({label})"
        )

    disposition, content_type = allowed
    if disposition is Disposition.INLINE_IMAGE:
        if sniffed != label:
            return AttachmentDisposition(
                Disposition.DOWNLOAD, OCTET_STREAM, label, "image content does not match its type"
            )
    elif _looks_binary(content_head):
        return AttachmentDisposition(
            Disposition.DOWNLOAD, OCTET_STREAM, label, "binary content under a text type"
        )

    return AttachmentDisposition(disposition, content_type, label, "on inline allowlist")


# --------------------------------------------------------------------------
# Response headers
# --------------------------------------------------------------------------


# The page is fully self-contained: no external styles, fonts, scripts, or
# images, and no network access of any kind. The inline ``<script>`` and
# ``<style>`` blocks are static assets, so they are admitted by their SHA-256
# hash rather than by ``'unsafe-inline'``. A hash allows exactly the bytes it
# was computed over, so any script an attacker manages to inject into the
# document -- through a rendering bug, a smuggled attribute, anything -- is a
# different string, hashes differently, and does not run.
def csp_source_hash(source: str) -> str:
    """Return the CSP ``'sha256-<base64>'`` token for an inline block's body.

    The argument must be exactly the text placed between the ``<script>`` (or
    ``<style>``) tags, byte-for-byte, or the browser will reject the block.
    """
    digest = hashlib.sha256(source.encode("utf-8")).digest()
    return "'sha256-" + base64.b64encode(digest).decode("ascii") + "'"


def build_content_security_policy(
    script_sources: Sequence[str] = (),
    style_sources: Sequence[str] = (),
) -> str:
    """Build the viewer CSP, admitting inline blocks by hash, never inline.

    ``script_sources`` and ``style_sources`` are the exact bodies of the
    document's inline blocks. Each is turned into a ``'sha256-...'`` source.
    With no sources for a directive it collapses to ``'none'``, which is the
    correct posture for a page that has neither. No ``'unsafe-inline'`` appears
    anywhere.
    """
    script_tokens = " ".join(csp_source_hash(s) for s in script_sources) or "'none'"
    style_tokens = " ".join(csp_source_hash(s) for s in style_sources) or "'none'"
    return (
        "default-src 'none'; "
        f"style-src {style_tokens}; "
        "img-src 'self' data:; "
        f"script-src {script_tokens}; "
        "form-action 'self'; "
        "base-uri 'none'; "
        "frame-ancestors 'none'"
    )


# Computed from the shipped inline assets. Imported here rather than at the top
# of the module because ``bloon.view.assets`` carries no dependency on this one;
# the edge points this way so the security core stays the single source of the
# policy. Both the served response header and the static artifact's
# ``<meta http-equiv>`` carry this exact string, so they can never drift.
from bloon.view.assets import PAGE_CSS, PAGE_JS, THEME_BOOT_JS  # noqa: E402

CONTENT_SECURITY_POLICY = build_content_security_policy(
    script_sources=(THEME_BOOT_JS, PAGE_JS),
    style_sources=(PAGE_CSS,),
)

_HEADER_UNSAFE_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_ASCII_FILENAME_RE = re.compile(r"[^A-Za-z0-9._\- ]")


def sanitize_header_value(value: str | None) -> str:
    """Strip CR, LF, and every other control character from a header value.

    ``BaseHTTPRequestHandler.send_header()`` writes values through without
    validation, so a task-controlled attachment filename containing ``\\r\\n``
    would otherwise inject arbitrary response headers or a response body.
    """
    if not value:
        return ""
    return _HEADER_UNSAFE_RE.sub("", str(value)).strip()


def sanitize_filename(filename: str | None) -> str:
    """Reduce a stored filename to a bare, control-free basename."""
    cleaned = _HEADER_UNSAFE_RE.sub("", str(filename or ""))
    cleaned = cleaned.replace("\\", "/").rsplit("/", 1)[-1].strip()
    cleaned = cleaned.strip(".") if set(cleaned) == {"."} else cleaned
    return cleaned or "attachment"


def content_disposition(filename: str | None, *, inline: bool = False) -> str:
    """Build a Content-Disposition header value for a task-controlled name.

    Emits both a quoted ASCII ``filename`` for old clients and an RFC 5987
    ``filename*`` carrying the real name. The ASCII form is reduced to a safe
    character class, so no quote, backslash, semicolon, or newline survives,
    and no non-latin-1 character can raise inside ``send_header``.
    """
    safe_name = sanitize_filename(filename)
    ascii_name = _ASCII_FILENAME_RE.sub("_", safe_name).strip() or "attachment"
    encoded = quote(safe_name, safe="")
    kind = "inline" if inline else "attachment"
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"


def security_headers() -> dict[str, str]:
    """Headers every viewer response carries.

    No CORS header of any kind: loopback binding keeps other hosts out, but any
    page the browser already has open can reach a loopback service, and a
    permissive CORS header would hand it every task.
    """
    return {
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": CONTENT_SECURITY_POLICY,
        "Referrer-Policy": "no-referrer",
        "X-Frame-Options": "DENY",
    }
