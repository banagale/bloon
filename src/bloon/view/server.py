"""Tier 2: the explicit foreground server.

``bloon serve`` runs in the foreground until Ctrl-C. That is the entire
lifecycle. There is no detached spawn, no PID file, no readiness polling, no
idle watchdog, no orphan reaping, and **no ``/quit`` route**: an earlier design
grew all of that around an auto-starting server and was rejected, because the
stable-URL argument that justified it was self-defeating and thirteen of its
failure modes existed only because the process outlived its invocation.

Security is not a footnote here, because a loopback socket is a boundary
against other *hosts*, not against the browser:

* **Host header validation.** Any page the user already has open can issue a
  cross-origin request at ``127.0.0.1``, and DNS rebinding defeats same-origin.
  Checking ``Host`` is the actual defense; loopback binding is not.
* **Peer check.** The connecting address must itself be loopback.
* **No CORS header of any kind**, and ``Cache-Control: no-store`` on live
  pages, so a refresh shows data committed a second ago.
* **Attachments go through the safety allowlist.** HTML and SVG are downloads,
  never inline: the corpus holds 23 stored HTML attachments, which would
  otherwise execute on the viewer's own origin and could read every task page.
* **Every header value is sanitized.** ``send_header()`` does not reject CRLF,
  and attachment filenames are task-controlled.
* **Read-only connections**, one snapshot per page, and the response is
  rendered and written *after* that snapshot closes. Holding SQLite's SHARED
  lock across a render stalls every writer on the shared database.
* **Buffered attachment delivery**, not streamed: ``get_attachment_content``
  decompresses to a complete ``bytes`` object, so the size cap is the only
  thing standing between a 19.7 MB blob and the process's memory.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import sys
import webbrowser
from dataclasses import replace
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from bloon.db import get_attachment_content, search_tasks
from bloon.view.markdown_out import render_task_markdown
from bloon.view.model import parse_timestamp
from bloon.view.payload import build_task_view, readonly_snapshot
from bloon.view.render import IndexRow, render_index_page, render_not_found, render_task_page
from bloon.view.resolver import ContentAttachmentPolicy, ServedResolver
from bloon.view.safety import (
    OCTET_STREAM,
    classify_attachment,
    content_disposition,
    sanitize_header_value,
    security_headers,
)
from bloon.view.static_out import load_blobs
from bloon.view.status import normalize_status

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "MAX_ATTACHMENT_BYTES",
    "ViewHTTPServer",
    "ViewRequestHandler",
    "create_server",
    "open_in_browser",
    "probe_server",
    "run_forever",
    "serve",
]

#: Loopback only. Never 0.0.0.0: this surface has no authentication, and the
#: whole threat model assumes nothing off this machine can reach it.
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8791

#: Hard ceiling on an attachment response. Delivery is buffered, so this is a
#: memory limit as much as a policy one. The largest attachment measured in the
#: live corpus is 19.7 MB, which is an observation and not a ceiling.
MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024

#: Rows on the index, and results on a search page.
RECENT_LIMIT = 20
SEARCH_LIMIT = 50

#: Longest search term honored. Nothing useful is longer, and the value bounds
#: both the scan pattern and the excerpt built for every result row.
MAX_SEARCH_TERM = 128

#: Bytes handed to the classifier for sniffing.
SNIFF_BYTES = 4096

#: Per-socket timeout, so a client that connects and says nothing cannot keep
#: a handler thread alive and stall Ctrl-C.
SOCKET_TIMEOUT = 30

#: Task IDs as the corpus actually spells them. Prefixes are not always pure
#: letters (``g1-5``) and one legacy row carries a doubled separator
#: (``ft--1``), so the shape is deliberately looser than the resolver's. What
#: it can never contain is a dot, a slash, or a percent sign, which is the
#: property the routing depends on.
_TASK_ID_RE = re.compile(r"^[a-z][a-z0-9-]*-\d+$")
_MAX_TASK_ID = 40
_HASH_RE = re.compile(r"^[0-9a-f]{4,64}$")

#: Sentinel for "detect the project from the cwd at startup".
_DETECT = object()


def _is_loopback(address: str | None) -> bool:
    """True when an address is unambiguously this machine."""
    if not address:
        return False
    host = address.strip().strip("[]")
    if host in {"localhost", "localhost.localdomain"}:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def allowed_hosts(host: str, port: int) -> frozenset[str]:
    """The exact ``Host`` header values this server answers to.

    An allowlist, not a pattern: ``bloon.evil.example`` resolving to 127.0.0.1
    is precisely the rebinding case this exists to reject.
    """
    names = {"127.0.0.1", "localhost", "[::1]", "::1"}
    if host:
        names.add(host)
        names.add(f"[{host}]")
    values = {f"{name}:{port}" for name in names}
    if port in (80, 443):
        values |= names
    return frozenset(value.lower() for value in values)


# --------------------------------------------------------------------------
# Server
# --------------------------------------------------------------------------


class ViewHTTPServer(ThreadingHTTPServer):
    """A threading server that finishes what it started.

    ``daemon_threads`` is off and ``block_on_close`` is on, so
    :meth:`server_close` joins handler threads instead of severing an in-flight
    attachment response. ``shutdown()`` is deliberately never called from
    inside the ``serve_forever()`` thread: that deadlocks, which is one of the
    failure modes the no-daemon architecture exists to avoid.
    """

    daemon_threads = False
    block_on_close = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_class: type[BaseHTTPRequestHandler],
        *,
        db_path: Path,
        project: str | None = None,
        max_attachment_bytes: int = MAX_ATTACHMENT_BYTES,
    ) -> None:
        self.db_path = Path(db_path)
        self.project = project
        self.max_attachment_bytes = max_attachment_bytes
        super().__init__(server_address, handler_class)
        self.allowed_hosts = allowed_hosts(server_address[0], self.server_address[1])

    @property
    def port(self) -> int:
        return self.server_address[1]

    @property
    def url(self) -> str:
        host = self.server_address[0]
        display = f"[{host}]" if ":" in host else host
        return f"http://{display}:{self.port}"

    def host_allowed(self, value: str | None) -> bool:
        return bool(value) and value.strip().lower() in self.allowed_hosts

    def handle_error(self, request, client_address) -> None:
        """Log, never dump a traceback at a user reading their own tasks."""
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError)):
            logger.debug("client %s disconnected", client_address[0])
            return
        logger.warning("error handling request from %s", client_address[0], exc_info=True)


# --------------------------------------------------------------------------
# Request handling
# --------------------------------------------------------------------------


class ViewRequestHandler(BaseHTTPRequestHandler):
    """Routes: ``/``, ``/<id>``, ``/<id>.md``, ``/search``, ``/a/<hash>``.

    Nothing else exists, and in particular nothing that terminates the server
    or mutates the database.
    """

    # HTTP/1.0 semantics: one response per connection, so no handler thread
    # lingers on a keep-alive socket while the user is trying to Ctrl-C.
    protocol_version = "HTTP/1.0"
    server_version = "bloon-view/1"
    sys_version = ""
    timeout = SOCKET_TIMEOUT

    #: Set per request by :meth:`do_GET` / :meth:`do_HEAD`. The default covers
    #: responses the base class initiates before either has run.
    _wants_body = True

    server: ViewHTTPServer  # type: ignore[assignment]

    # -- infrastructure ----------------------------------------------------

    def log_message(self, format: str, *args) -> None:  # noqa: A002 - base signature
        logger.info("%s %s", self.address_string(), format % args)

    def version_string(self) -> str:
        """Name the server without appending the interpreter version.

        The base implementation joins ``server_version`` and ``sys_version``
        with a space, which with an empty ``sys_version`` leaves a trailing one.
        """
        return self.server_version

    def send_error(self, code, message=None, explain=None) -> None:
        """Route the base class's own errors through the sanitized sender.

        A malformed request line is answered by ``BaseHTTPRequestHandler``
        itself, and its default error page carries none of the security
        headers every other response here carries.
        """
        try:
            label = message or HTTPStatus(code).phrase
        except ValueError:  # pragma: no cover - a non-standard code
            label = message or ""
        self.close_connection = True
        self._send_text(code, f"{code} {label}\n".strip() + "\n")

    def _send(
        self,
        status: int,
        content_type: str,
        payload: bytes,
        *,
        extra: dict[str, str] | None = None,
    ) -> None:
        """One response. Every header value passes through the sanitizer.

        ``Cache-Control: no-store`` is not an optimization detail: a task page
        held in the browser cache would show yesterday's state after a comment
        landed, and this is a live view of a database that changes underneath
        it.
        """
        try:
            self.send_response(status)
            self.send_header("Content-Type", sanitize_header_value(content_type))
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            for name, value in security_headers().items():
                self.send_header(name, sanitize_header_value(value))
            for name, value in (extra or {}).items():
                self.send_header(sanitize_header_value(name), sanitize_header_value(value))
            self.end_headers()
            if self._wants_body and payload:
                self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            # A reader who navigated away mid-response is not an error.
            logger.debug("client closed the connection during %s", self.path)

    def _send_html(self, status: int, html: str) -> None:
        self._send(status, "text/html; charset=utf-8", html.encode("utf-8"))

    def _send_text(self, status: int, message: str) -> None:
        self._send(status, "text/plain; charset=utf-8", message.encode("utf-8"))

    def _not_found(self, label: str) -> None:
        self._send_html(HTTPStatus.NOT_FOUND, render_not_found(label[:64], ServedResolver()))

    # -- entry points ------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802 - base class naming
        self._wants_body = True
        self._handle()

    def do_HEAD(self) -> None:  # noqa: N802 - base class naming
        self._wants_body = False
        self._handle()

    def do_POST(self) -> None:  # noqa: N802 - base class naming
        self._reject_method()

    def do_PUT(self) -> None:  # noqa: N802 - base class naming
        self._reject_method()

    def do_DELETE(self) -> None:  # noqa: N802 - base class naming
        self._reject_method()

    def _reject_method(self) -> None:
        self._wants_body = True
        if not self._origin_ok():
            return
        self._send(
            HTTPStatus.METHOD_NOT_ALLOWED,
            "text/plain; charset=utf-8",
            b"This viewer is read-only. Only GET and HEAD are supported.\n",
            extra={"Allow": "GET, HEAD"},
        )

    def _origin_ok(self) -> bool:
        """Peer address and ``Host`` header, in that order."""
        peer = self.client_address[0] if self.client_address else ""
        if not _is_loopback(peer):
            logger.warning("rejected non-loopback peer %s", peer)
            self._send_text(HTTPStatus.FORBIDDEN, "This viewer answers local requests only.\n")
            return False

        host = self.headers.get("Host", "")
        if not self.server.host_allowed(host):
            logger.warning("rejected Host header %r", host)
            self._send_text(
                HTTPStatus.FORBIDDEN,
                "Unexpected Host header. Reach this viewer at "
                f"{self.server.url} directly.\n",
            )
            return False
        return True

    def _handle(self) -> None:
        try:
            if not self._origin_ok():
                return
            self._dispatch()
        except (BrokenPipeError, ConnectionResetError):
            logger.debug("client disconnected during %s", self.path)
        except Exception:
            logger.exception("failed to render %s", self.path)
            self._send_text(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "The viewer could not render that page. See the server log.\n",
            )

    # -- routing -----------------------------------------------------------

    def _dispatch(self) -> None:
        parts = urlsplit(self.path)
        # Percent-decoding happens once, here, before anything looks at a
        # segment. A route that matched on the raw path would accept
        # /%2e%2e/ as a literal segment name.
        path = unquote(parts.path)
        query = parse_qs(parts.query)

        if path in ("", "/"):
            return self._index()
        if path == "/search":
            return self._search(query.get("q", [""])[0])
        if path == "/favicon.ico":
            return self._send_text(HTTPStatus.NOT_FOUND, "This viewer has no favicon.\n")

        if "\x00" in path or "\\" in path:
            return self._not_found(path)
        segments = [segment for segment in path.split("/") if segment]
        if any(segment in (".", "..") for segment in segments):
            return self._not_found(path)

        if segments and segments[0] == "a":
            if len(segments) == 2:
                download = query.get("download", ["0"])[0] not in ("", "0", "false")
                return self._attachment(segments[1], download=download)
            if len(segments) == 3 and segments[2] == "download":
                return self._attachment(segments[1], download=True)
            return self._not_found(path)

        if len(segments) == 1:
            name = segments[0]
            if name.endswith(".md"):
                return self._markdown(name[:-3])
            return self._task(name)

        return self._not_found(path)

    @staticmethod
    def _task_id(raw: str) -> str | None:
        candidate = (raw or "").strip().lower()
        if len(candidate) > _MAX_TASK_ID or not _TASK_ID_RE.match(candidate):
            return None
        return candidate

    # -- routes ------------------------------------------------------------

    def _load_page(self, task_id: str):
        """Assemble one task inside one snapshot, then let go of the lock.

        Attachment bodies are read here rather than lazily during the render,
        because rendering with the read transaction still open would hold
        SQLite's SHARED lock for the duration of the page.
        """
        db_path = self.server.db_path
        with readonly_snapshot(db_path) as conn:
            task = build_task_view(conn, task_id, db_path)
            blobs = load_blobs(conn, [task], db_path) if task is not None else {}
        return task, blobs

    def _task(self, raw: str) -> None:
        task_id = self._task_id(raw)
        if task_id is None:
            return self._not_found(raw)
        task, blobs = self._load_page(task_id)
        if task is None:
            return self._not_found(task_id)
        html = render_task_page(
            task,
            ServedResolver(),
            attachments_policy=ContentAttachmentPolicy(lambda a: blobs.get(a.hash)),
        )
        self._send_html(HTTPStatus.OK, html)

    def _markdown(self, raw: str) -> None:
        task_id = self._task_id(raw)
        if task_id is None:
            return self._not_found(raw)
        task, blobs = self._load_page(task_id)
        if task is None:
            self._send_text(HTTPStatus.NOT_FOUND, f"No task {task_id} in this database.\n")
            return
        document = render_task_markdown(task, load_content=lambda a: blobs.get(a.hash))
        self._send(
            HTTPStatus.OK,
            "text/markdown; charset=utf-8",
            document.encode("utf-8"),
        )

    def _attachment(self, raw: str, *, download: bool) -> None:
        digest = (raw or "").strip().lower()
        if not _HASH_RE.match(digest):
            self._send_text(HTTPStatus.NOT_FOUND, "No such attachment.\n")
            return

        db_path = self.server.db_path
        with readonly_snapshot(db_path) as conn:
            row = conn.execute(
                "SELECT hash, size FROM attachments WHERE hash = ?", (digest,)
            ).fetchone()
            if row is None:
                self._send_text(HTTPStatus.NOT_FOUND, "No such attachment.\n")
                return
            size = row["size"] or 0
            meta = conn.execute(
                "SELECT filename, mime_type FROM task_attachments WHERE hash = ? "
                "ORDER BY added_at ASC LIMIT 1",
                (digest,),
            ).fetchone()
            limit = self.server.max_attachment_bytes
            # The size is checked before the read: delivery is buffered, so
            # decompressing first would defeat the point of having a limit.
            content = None if size > limit else get_attachment_content(conn, digest, db_path)

        if size > limit:
            logger.info("refused %s: %d bytes over the %d limit", digest, size, limit)
            self._send_text(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                f"That attachment is {size} bytes, over this viewer's "
                f"{limit} byte limit. Use `bloon attachment export {digest[:12]} <dest>`.\n",
            )
            return
        if content is None:
            self._send_text(
                HTTPStatus.NOT_FOUND,
                "That attachment's content is not available in this database.\n",
            )
            return

        filename = meta["filename"] if meta else None
        verdict = classify_attachment(
            filename,
            meta["mime_type"] if meta else None,
            len(content),
            content[:SNIFF_BYTES],
        )
        # Forced downloads and the allowlist agree on one thing: nothing here
        # can ever be sent as text/html or image/svg+xml.
        inline = verdict.is_inline and not download
        self._send(
            HTTPStatus.OK,
            verdict.content_type if inline else OCTET_STREAM,
            content,
            extra={"Content-Disposition": content_disposition(filename, inline=inline)},
        )

    def _index(self) -> None:
        db_path = self.server.db_path
        project = self.server.project
        with readonly_snapshot(db_path) as conn:
            focus = self._focus_row(conn)
            # One extra, because the focus task is by definition recently
            # touched: dropping it from a list already cut to RECENT_LIMIT would
            # leave the index one row short every single time.
            recent = _recent_rows(conn, project, RECENT_LIMIT + 1)
        if focus is not None:
            recent = [row for row in recent if row.id != focus.id]
        recent = recent[:RECENT_LIMIT]
        html = render_index_page(
            ServedResolver(),
            focus=focus,
            recent=recent,
            heading=project or "bloon",
        )
        self._send_html(HTTPStatus.OK, html)

    def _search(self, query: str) -> None:
        # Search is the one route whose work is unbounded by the caller, and it
        # runs inside the read snapshot: an uncapped term becomes a scan pattern
        # and an excerpt on every one of SEARCH_LIMIT rows, all while holding
        # SHARED against a database other machines write to.
        term = (query or "").strip()[:MAX_SEARCH_TERM]
        if not term:
            return self._index()
        db_path = self.server.db_path
        with readonly_snapshot(db_path) as conn:
            rows = search_tasks(conn, term, project=self.server.project)[:SEARCH_LIMIT]
            results = [_search_row(conn, row, term) for row in rows]
        html = render_index_page(
            ServedResolver(),
            results=results,
            query=term,
            heading=self.server.project or "bloon",
        )
        self._send_html(HTTPStatus.OK, html)

    def _focus_row(self, conn) -> IndexRow | None:
        from bloon.cli.common import get_current_task

        try:
            focus_id = get_current_task()
        except Exception:  # pragma: no cover - focus state is advisory
            return None
        if not focus_id:
            return None
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (focus_id,)).fetchone()
        return _index_row(dict(row)) if row else None


def _index_row(row: dict) -> IndexRow:
    return IndexRow(
        id=row["id"],
        title=row["title"] or "",
        status=normalize_status(row["status"]),
        project=row["project"],
        updated_at=parse_timestamp(row["updated_at"]),
    )


#: Characters of surrounding text kept either side of a search hit.
_SNIPPET_PAD = 60


def _search_row(conn, row: dict, term: str) -> IndexRow:
    """An index row that says why it matched, when the title does not.

    Search reaches into descriptions and comment bodies, so a result can be
    correct and still look arbitrary: bl-255 "Fix --note semantics" is a real
    hit for "viewer" because a comment says so. Without the excerpt the reader
    has no way to tell a good match from a broken search.
    """
    base = _index_row(row)
    needle = term.lower()
    if needle in (row["title"] or "").lower():
        return base
    source = row["description"] or ""
    where = "description"
    if needle not in source.lower():
        # instr(), not LIKE: `_` and `%` are wildcards, so a search for
        # `core_sources` matches an older comment saying `core-sources`, and
        # _excerpt then cannot find the literal term and returns the head of the
        # wrong comment. A provenance line that names the wrong text is worse
        # than no provenance line, because it is the thing that was supposed to
        # explain an otherwise arbitrary-looking result.
        hit = conn.execute(
            "SELECT body FROM task_comments WHERE task_id = ? AND instr(LOWER(body), ?) > 0 "
            "ORDER BY created_at LIMIT 1",
            (row["id"], needle),
        ).fetchone()
        if hit is None:
            return base
        source, where = hit["body"] or "", "comment"
    return replace(base, note=f"{where}: {_excerpt(source, needle)}")


def _excerpt(text: str, needle: str) -> str:
    """A one-line window of ``text`` around ``needle``."""
    flat = " ".join(text.split())
    at = flat.lower().find(needle)
    if at < 0:
        return flat[: _SNIPPET_PAD * 2].strip()
    start = max(0, at - _SNIPPET_PAD)
    end = min(len(flat), at + len(needle) + _SNIPPET_PAD)
    return ("…" if start else "") + flat[start:end].strip() + ("…" if end < len(flat) else "")


def _recent_rows(conn, project: str | None, limit: int) -> list[IndexRow]:
    """Most recently touched tasks, scoped to the server's project if any.

    ``created_at``/``updated_at`` are written both with a ``T`` separator and
    with a space, so the separator is folded before comparison, exactly as the
    target resolver does.
    """
    order = "ORDER BY REPLACE(COALESCE(updated_at, created_at), 'T', ' ') DESC LIMIT ?"
    if project:
        rows = conn.execute(
            f"SELECT * FROM tasks WHERE project = ? {order}", (project, limit)
        ).fetchall()
    else:
        rows = conn.execute(f"SELECT * FROM tasks {order}", (limit,)).fetchall()
    return [_index_row(dict(row)) for row in rows]


# --------------------------------------------------------------------------
# Lifecycle
# --------------------------------------------------------------------------


def create_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    db_path: Path | str | None = None,
    project: Any = _DETECT,
    max_attachment_bytes: int = MAX_ATTACHMENT_BYTES,
) -> ViewHTTPServer:
    """Bind the listening socket and return the server, not yet running.

    Binding here rather than inside :func:`serve` is what lets the caller
    report an occupied port before printing a banner, and lets a test drive the
    server on an ephemeral port.

    Raises:
        ValueError: If asked to bind anything but loopback.
        OSError: If the port is occupied. The process already there is left
            strictly alone.
    """
    if not _is_loopback(host):
        raise ValueError(
            f"Refusing to bind {host}: this viewer has no authentication and "
            "serves loopback only."
        )
    if db_path is None:
        from bloon.config import get_db_path

        db_path = get_db_path()
    if project is _DETECT:
        from bloon.config import get_project_from_cwd

        project = get_project_from_cwd()

    server = ViewHTTPServer(
        (host, port),
        ViewRequestHandler,
        db_path=Path(db_path),
        project=project,
        max_attachment_bytes=max_attachment_bytes,
    )
    logger.info("bloon view server bound to %s (project=%s)", server.url, project or "all")
    return server


def run_forever(server: ViewHTTPServer) -> None:
    """Serve until Ctrl-C, then let in-flight responses finish.

    ``shutdown()`` is never called here. It blocks until the ``serve_forever``
    loop acknowledges the request, so calling it from that same thread is a
    deadlock; by the time this function's ``finally`` runs, the loop has
    already exited. ``server_close()`` joins the handler threads, which is what
    lets an in-flight attachment response complete.
    """
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        logger.info("interrupted; finishing in-flight responses")
    finally:
        server.server_close()


def serve(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    db_path: Path | str | None = None,
    open_target: str | None = None,
    project: Any = _DETECT,
    max_attachment_bytes: int = MAX_ATTACHMENT_BYTES,
) -> None:
    """Run the viewer in the foreground until Ctrl-C.

    ``open_target`` is a task ID to open in a browser once the socket is
    listening. Opening is best-effort: a headless machine gets the URL and no
    hang.
    """
    server = create_server(
        host,
        port,
        db_path=db_path,
        project=project,
        max_attachment_bytes=max_attachment_bytes,
    )
    if open_target:
        open_in_browser(f"{server.url}/{open_target}")
    run_forever(server)


def probe_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    timeout: float = 0.6,
    path: str = "/",
) -> bool:
    """True when a *bloon* viewer is answering on that port for ``path``.

    A bare TCP connect would call any service on 8791 a bloon server, so this
    sends a real request with a valid ``Host`` header and checks who answered.

    ``path`` matters for callers that are about to hand someone a URL. A server
    running against a different database answers ``/`` perfectly well and 404s
    the task, so probing the index proves the wrong thing: asking for the task
    itself is what makes "this link resolves" a claim rather than a hope.
    """
    import http.client

    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request("HEAD", path, headers={"Host": f"{host}:{port}"})
        response = conn.getresponse()
        response.read()
        if not (response.getheader("Server") or "").startswith("bloon-view"):
            return False
        return response.status == HTTPStatus.OK
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


# --------------------------------------------------------------------------
# Browsers
# --------------------------------------------------------------------------

#: Console browsers. ``webbrowser`` will happily hand a URL to one of these and
#: block on ``p.wait()`` inside ``GenericBrowser.open``, which would turn
#: ``bloon view`` into a full-screen pager the caller never asked for.
TERMINAL_BROWSERS = frozenset({"www-browser", "links", "elinks", "lynx", "w3m"})


def _graphical_browser_available() -> bool:
    if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
        # Opening a browser on the machine at the other end of the session is
        # never what the person typing wanted.
        return bool(os.environ.get("BROWSER"))
    if sys.platform == "darwin":
        return True
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    try:
        browser = webbrowser.get()
    except webbrowser.Error:
        return False
    name = getattr(browser, "name", "") or getattr(browser, "basename", "")
    return Path(str(name)).name not in TERMINAL_BROWSERS


def open_in_browser(target: str) -> bool:
    """Open a URL or file path in the user's browser, or report that it did not.

    Never raises and never hangs the caller: a headless or SSH session gets
    ``False`` and the caller prints the path instead. The open runs on a
    throwaway thread because ``webbrowser`` can block indefinitely when it
    falls back to a terminal browser.
    """
    if not _graphical_browser_available():
        logger.debug("no graphical browser available for %s", target)
        return False

    import threading

    url = target if "://" in target else Path(target).absolute().as_uri()
    outcome: list[bool] = []

    def _open() -> None:
        try:
            outcome.append(bool(webbrowser.open(url)))
        except Exception:  # pragma: no cover - platform specific
            logger.debug("webbrowser.open failed for %s", url, exc_info=True)
            outcome.append(False)

    worker = threading.Thread(target=_open, daemon=True, name="bloon-view-open")
    worker.start()
    worker.join(timeout=5.0)
    if worker.is_alive():
        logger.warning("browser launch is taking too long; continuing")
        return False
    return bool(outcome and outcome[0])
