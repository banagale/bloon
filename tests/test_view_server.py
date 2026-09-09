"""Tests for :mod:`bloon.view.server` and ``bloon serve``.

The server is the surface where a mistake is a security bug rather than a
layout complaint, so most of what is asserted here is refusal: an unexpected
``Host`` header, a stored HTML attachment, a filename carrying CRLF, an
oversized blob, a write attempt on a viewer connection.

Every server runs on an ephemeral port (``0``) against a temp database, and
``shutdown()`` is always called from the test thread, never from the thread
running ``serve_forever()``, which is the documented deadlock.
"""

import hashlib
import http.client
import socket
import sqlite3
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.view.payload import open_readonly
from bloon.view.server import (
    ViewHTTPServer,
    _is_loopback,
    allowed_hosts,
    create_server,
    probe_server,
)

PROJECT = "viewserve"
PREFIX = "vr"

SVG_BOMB = b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"
HTML_BOMB = b"<!DOCTYPE html><html><body><script>alert('pwned')</script></body></html>"


@pytest.fixture(autouse=True)
def _never_touch_the_real_database(tmp_path, monkeypatch):
    monkeypatch.setenv("BLOON_DB_PATH", str(tmp_path / "guard.db"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


@contextmanager
def workspace():
    """The mandated isolation pattern: a temp dir plus BLOON_DB_PATH."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}
        yield runner, db_path, Path(tmpdir)


def _extract_task_id(output: str) -> str:
    for line in output.splitlines():
        if "Created" in line:
            return line.split()[1].rstrip(":")
    return output.split()[1].rstrip(":")


def _add(runner: CliRunner, title: str, *args: str) -> str:
    result = runner.invoke(main, ["add", title, "-p", PROJECT, "--prefix", PREFIX, *args])
    assert result.exit_code == 0, result.output
    return _extract_task_id(result.output)


def _run(runner: CliRunner, *args: str) -> None:
    result = runner.invoke(main, list(args))
    assert result.exit_code == 0, result.output


def _insert_attachment(
    db_path: Path,
    task_id: str,
    filename: str,
    content: bytes,
    *,
    mime: str | None = None,
    label: str | None = None,
) -> str:
    """Attach bytes directly, so a test can store what the CLI would clean up."""
    digest = hashlib.sha256(content).hexdigest()
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT OR REPLACE INTO attachments (hash, content, size, compression) "
        "VALUES (?, ?, ?, 'none')",
        (digest, content, len(content)),
    )
    conn.execute(
        "INSERT OR REPLACE INTO task_attachments "
        "(task_id, hash, label, filename, mime_type, added_at) VALUES (?, ?, ?, ?, ?, ?)",
        (task_id, digest, label, filename, mime, datetime.now().isoformat()),
    )
    conn.commit()
    conn.close()
    return digest


@contextmanager
def running(db_path: Path, **kwargs):
    """A server on an ephemeral port, torn down from this thread."""
    kwargs.setdefault("project", PROJECT)
    server = create_server("127.0.0.1", 0, db_path=db_path, **kwargs)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
    )
    thread.start()
    try:
        yield server
    finally:
        # From the test thread, never from the serve_forever thread.
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def request(server: ViewHTTPServer, path: str, *, host: str | None = None, method: str = "GET"):
    """One request. Returns (status, headers, body)."""
    port = server.port
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        headers = {} if host == "" else {"Host": host or f"127.0.0.1:{port}"}
        conn.request(method, path, headers=headers)
        response = conn.getresponse()
        body = response.read()
        return response.status, dict(response.getheaders()), body
    finally:
        conn.close()


def raw_request(server: ViewHTTPServer, path: str) -> bytes:
    """The literal bytes on the wire, headers included."""
    with closing(socket.create_connection(("127.0.0.1", server.port), timeout=10)) as sock:
        sock.sendall(
            f"GET {path} HTTP/1.0\r\nHost: 127.0.0.1:{server.port}\r\n\r\n".encode()
        )
        chunks = []
        while True:
            data = sock.recv(65536)
            if not data:
                break
            chunks.append(data)
    return b"".join(chunks)


def _snapshot(db_path: Path) -> list[tuple]:
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("SELECT * FROM tasks ORDER BY id").fetchall()
        comments = conn.execute("SELECT * FROM task_comments ORDER BY id").fetchall()
    finally:
        conn.close()
    return [rows, comments]


# ---------------------------------------------------------------------------
# Origin defense
# ---------------------------------------------------------------------------


def test_a_valid_host_header_is_served():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Reachable")
        with running(db_path) as server:
            status, _, body = request(server, f"/{task_id}")
            assert status == 200
            assert b"Reachable" in body

            status, _, _ = request(server, f"/{task_id}", host=f"localhost:{server.port}")
            assert status == 200


def test_an_unexpected_host_header_is_rejected():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Not for you")
        with running(db_path) as server:
            status, _, body = request(server, f"/{task_id}", host="evil.example")

            assert status == 403
            assert b"Not for you" not in body
            assert b"Host" in body


def test_a_missing_host_header_is_rejected():
    """``http.client`` always sends one, so this has to go out on a raw socket."""
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Not for you either")
        with running(db_path) as server:
            with closing(socket.create_connection(("127.0.0.1", server.port), timeout=10)) as sock:
                sock.sendall(f"GET /{task_id} HTTP/1.0\r\n\r\n".encode())
                wire = b""
                while True:
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    wire += chunk

        assert wire.startswith(b"HTTP/1.0 403")
        assert b"Not for you either" not in wire


def test_a_rebinding_host_on_the_right_port_is_still_rejected():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Rebound")
        with running(db_path) as server:
            status, _, _ = request(server, f"/{task_id}", host=f"bloon.evil.example:{server.port}")
            assert status == 403


def test_only_loopback_peers_count_as_local():
    assert _is_loopback("127.0.0.1")
    assert _is_loopback("127.0.0.53")
    assert _is_loopback("::1")
    assert _is_loopback("localhost")
    assert not _is_loopback("10.0.0.5")
    assert not _is_loopback("0.0.0.0")
    assert not _is_loopback("")


def test_the_host_allowlist_is_exact():
    hosts = allowed_hosts("127.0.0.1", 8791)
    assert "127.0.0.1:8791" in hosts
    assert "localhost:8791" in hosts
    assert "evil.example:8791" not in hosts
    assert "127.0.0.1:9999" not in hosts


def test_the_server_refuses_to_bind_anything_but_loopback():
    with workspace() as (_runner, db_path, _):
        with pytest.raises(ValueError, match="loopback"):
            create_server("0.0.0.0", 0, db_path=db_path)


def test_no_cors_header_is_ever_sent():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "No CORS")
        with running(db_path) as server:
            _, headers, _ = request(server, f"/{task_id}")
            assert not [name for name in headers if name.lower().startswith("access-control")]


# ---------------------------------------------------------------------------
# Read-only
# ---------------------------------------------------------------------------


def test_a_viewer_connection_rejects_writes():
    with workspace() as (runner, db_path, _):
        _add(runner, "Immutable from here")
        conn = open_readonly(db_path)
        try:
            with pytest.raises(sqlite3.OperationalError):
                conn.execute("UPDATE tasks SET title = 'hijacked'")
            with pytest.raises(sqlite3.OperationalError):
                conn.execute("INSERT INTO tasks (id, title, project) VALUES ('x-1', 'x', 'x')")
        finally:
            conn.close()


def test_no_route_changes_database_state():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Untouched", "--done-when", "- stays the same")
        _run(runner, "comment", task_id, "One comment")
        digest = _insert_attachment(db_path, task_id, "notes.md", b"# Notes\n")
        before = _snapshot(db_path)

        with running(db_path) as server:
            for path in (
                "/",
                f"/{task_id}",
                f"/{task_id}.md",
                "/search?q=Untouched",
                f"/a/{digest}",
                f"/a/{digest}/download",
                "/quit",
                "/nope",
            ):
                request(server, path)

        assert _snapshot(db_path) == before


def test_write_methods_are_rejected():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Read only")
        with running(db_path) as server:
            for method in ("POST", "PUT", "DELETE"):
                status, headers, _ = request(server, f"/{task_id}", method=method)
                assert status == 405, method
                assert headers.get("Allow") == "GET, HEAD"


def test_there_is_no_route_that_stops_the_server():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Still here")
        with running(db_path) as server:
            for path in ("/quit", "/shutdown", "/health", "/exit"):
                status, _, _ = request(server, path)
                assert status == 404, path
            # Still answering afterwards.
            assert request(server, f"/{task_id}")[0] == 200


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------


def test_a_task_page_carries_its_identity_and_comments():
    with workspace() as (runner, db_path, _):
        task_id = _add(
            runner,
            "Cancellation hangs the pool",
            "--priority",
            "1",
            "--done-when",
            "- The pool stays usable",
        )
        _run(runner, "comment", task_id, "The pool holds the connection open.")

        with running(db_path) as server:
            status, headers, body = request(server, f"/{task_id}")

        text = body.decode()
        assert status == 200
        assert headers["Content-Type"] == "text/html; charset=utf-8"
        assert task_id in text
        assert "Cancellation hangs the pool" in text
        assert "The pool stays usable" in text
        assert "The pool holds the connection open." in text


def test_an_unknown_task_is_a_readable_404():
    with workspace() as (runner, db_path, _):
        _add(runner, "Something real")
        with running(db_path) as server:
            status, headers, body = request(server, "/vr-9999")

        assert status == 404
        assert b"vr-9999" in body
        assert b"Not found" in body
        assert headers["X-Content-Type-Options"] == "nosniff"


def test_a_malformed_task_id_is_a_404_not_a_crash():
    with workspace() as (runner, db_path, _):
        _add(runner, "Something real")
        with running(db_path) as server:
            for path in (
                "/%2e%2e%2f%2e%2e%2fetc%2fpasswd",
                "/..%2fsecrets",
                "/a/%2e%2e%2f%2e%2e%2fetc%2fpasswd",
                "/a/not-a-hash",
                "/one/two/three",
            ):
                status, _, _ = request(server, path)
                assert status == 404, path


def test_the_markdown_endpoint_returns_one_whole_document():
    with workspace() as (runner, db_path, _):
        task_id = _add(
            runner,
            "Paste me into a session",
            "--done-when",
            "- The document contains everything",
            "--description",
            "A description worth pasting.",
        )
        _run(runner, "comment", task_id, "An authored comment.")

        with running(db_path) as server:
            status, headers, body = request(server, f"/{task_id}.md")

        text = body.decode()
        assert status == 200
        assert headers["Content-Type"] == "text/markdown; charset=utf-8"
        assert f"# {task_id}: Paste me into a session" in text
        assert "The document contains everything" in text
        assert "A description worth pasting." in text
        assert "An authored comment." in text


def test_the_index_lists_recent_tasks_and_offers_search():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "On the index")
        with running(db_path) as server:
            status, _, body = request(server, "/")

        text = body.decode()
        assert status == 200
        assert "Recent" in text
        assert task_id in text
        assert 'action="/search"' in text


def test_search_covers_comment_bodies_not_just_titles():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "An unremarkable title")
        _run(runner, "comment", task_id, "The needle is buried in this comment.")
        other = _add(runner, "Another task entirely")

        with running(db_path) as server:
            status, _, body = request(server, "/search?q=needle")

        text = body.decode()
        assert status == 200
        assert task_id in text
        assert other not in text


def test_a_result_matched_off_title_shows_the_text_that_matched():
    """Otherwise a correct hit is indistinguishable from a broken search.

    The title is all a result row shows, so a task surfacing on a comment body
    looks unrelated to what was typed.
    """
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "An unremarkable title")
        _run(runner, "comment", task_id, "Deep in here the needle is buried, with context.")

        with running(db_path) as server:
            status, _, body = request(server, "/search?q=needle")

        text = body.decode()
        assert status == 200
        assert "comment:" in text
        assert "the needle is buried" in text


def test_a_result_matched_on_its_title_needs_no_excerpt():
    with workspace() as (runner, db_path, _):
        _add(runner, "The needle itself")
        with running(db_path) as server:
            _, _, body = request(server, "/search?q=needle")
        assert '<span class="row-note">' not in body.decode()


def test_the_focus_task_is_not_repeated_under_recent(monkeypatch):
    """Focus state lives in ``.claude/current-task`` relative to the cwd, which
    ``BLOON_DB_PATH`` does not isolate. Setting it for real would rewrite the
    focus of whatever project the suite is run from."""
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "The focused one")
        monkeypatch.setattr("bloon.cli.common.get_current_task", lambda: task_id)
        with running(db_path) as server:
            _, _, body = request(server, "/")
        text = body.decode()
        assert "Focus" in text
        # Once as Focus, and not again in the list of recently touched tasks.
        assert text.count(f">{task_id}<") == 1


def test_a_page_reflects_a_comment_committed_after_the_server_started():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Live view")
        with running(db_path) as server:
            first = request(server, f"/{task_id}")
            assert b"Committed while serving" not in first[2]

            _run(runner, "comment", task_id, "Committed while serving")

            status, headers, body = request(server, f"/{task_id}")

        assert status == 200
        assert b"Committed while serving" in body
        assert headers["Cache-Control"] == "no-store"


def test_every_response_carries_the_security_headers():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Headers everywhere")
        digest = _insert_attachment(db_path, task_id, "notes.md", b"# Notes\n")

        with running(db_path) as server:
            responses = [
                request(server, "/"),
                request(server, f"/{task_id}"),
                request(server, f"/{task_id}.md"),
                request(server, f"/a/{digest}"),
                request(server, "/vr-9999"),
                request(server, f"/{task_id}", host="evil.example"),
            ]

        for _status, headers, _body in responses:
            assert headers["X-Content-Type-Options"] == "nosniff"
            csp = headers["Content-Security-Policy"]
            assert "default-src 'none'" in csp
            # The served CSP admits the inline scripts by hash, never inline.
            assert "'unsafe-inline'" not in csp
            assert "script-src 'sha256-" in csp
            assert headers["Referrer-Policy"] == "no-referrer"
            assert headers["X-Frame-Options"] == "DENY"
            assert headers["Cache-Control"] == "no-store"


# ---------------------------------------------------------------------------
# Attachments
# ---------------------------------------------------------------------------


def test_html_and_svg_attachments_are_downloads_never_inline():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Hostile attachments")
        html_hash = _insert_attachment(
            db_path, task_id, "page.html", HTML_BOMB, mime="text/html"
        )
        svg_hash = _insert_attachment(db_path, task_id, "art.svg", SVG_BOMB, mime="image/svg+xml")

        with running(db_path) as server:
            for digest, name in ((html_hash, "page.html"), (svg_hash, "art.svg")):
                status, headers, body = request(server, f"/a/{digest}")

                assert status == 200, name
                assert headers["Content-Type"] == "application/octet-stream", name
                assert headers["Content-Disposition"].startswith("attachment;"), name
                assert name in headers["Content-Disposition"]
                assert headers["X-Content-Type-Options"] == "nosniff", name
                assert body  # the bytes are still delivered, just not rendered


def test_a_mislabelled_html_attachment_is_still_a_download():
    """The sniff may demote a file. It may never promote one."""
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Liar")
        digest = _insert_attachment(
            db_path, task_id, "innocent.md", HTML_BOMB, mime="text/markdown"
        )

        with running(db_path) as server:
            _status, headers, _body = request(server, f"/a/{digest}")

        assert headers["Content-Type"] == "application/octet-stream"
        assert headers["Content-Disposition"].startswith("attachment;")


def test_a_markdown_attachment_is_served_inline_as_markdown():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Readable attachment")
        digest = _insert_attachment(db_path, task_id, "brief.md", b"# Brief\n\nBody.\n")

        with running(db_path) as server:
            status, headers, body = request(server, f"/a/{digest}")

        assert status == 200
        assert headers["Content-Type"] == "text/markdown; charset=utf-8"
        assert headers["Content-Disposition"].startswith("inline;")
        assert body == b"# Brief\n\nBody.\n"


def test_content_type_resolves_when_the_stored_mime_is_null():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Null mime")
        digest = _insert_attachment(db_path, task_id, "notes.txt", b"plain words\n", mime=None)

        with running(db_path) as server:
            status, headers, body = request(server, f"/a/{digest}")

        assert status == 200
        assert headers["Content-Type"] == "text/plain; charset=utf-8"
        assert body == b"plain words\n"


def test_the_download_route_forces_an_attachment_disposition():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Downloadable")
        digest = _insert_attachment(db_path, task_id, "brief.md", b"# Brief\n")

        with running(db_path) as server:
            _s1, direct, _b1 = request(server, f"/a/{digest}/download")
            _s2, query, _b2 = request(server, f"/a/{digest}?download=1")

        for headers in (direct, query):
            assert headers["Content-Type"] == "application/octet-stream"
            assert headers["Content-Disposition"].startswith("attachment;")


def test_a_filename_with_crlf_cannot_inject_a_header():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Header injection")
        digest = _insert_attachment(
            db_path,
            task_id,
            "evil\r\nX-Injected: yes\r\n\r\n<h1>owned</h1>.md",
            b"# Brief\n",
        )

        with running(db_path) as server:
            wire = raw_request(server, f"/a/{digest}")

        head, _, body = wire.partition(b"\r\n\r\n")
        assert b"X-Injected" not in head
        assert b"X-Injected" not in wire
        assert body == b"# Brief\n"
        # Every header line is still a well-formed name: value pair.
        for line in head.split(b"\r\n")[1:]:
            assert b":" in line, line


def test_an_oversized_attachment_is_refused_with_413():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Too big")
        digest = _insert_attachment(db_path, task_id, "huge.md", b"x" * 4096)

        with running(db_path, max_attachment_bytes=1024) as server:
            status, _headers, body = request(server, f"/a/{digest}")

        assert status == 413
        assert b"1024" in body
        assert b"attachment export" in body


def test_a_missing_attachment_is_a_404():
    with workspace() as (runner, db_path, _):
        _add(runner, "No attachments here")
        with running(db_path) as server:
            status, _, _ = request(server, "/a/" + "0" * 64)
        assert status == 404


def test_an_in_flight_response_completes_when_the_server_stops():
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Big download")
        payload = b"y" * (4 * 1024 * 1024)
        digest = _insert_attachment(db_path, task_id, "big.bin", payload)

        server = create_server("127.0.0.1", 0, db_path=db_path, project=PROJECT)
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        thread.start()
        received: dict[str, bytes] = {}

        def reader() -> None:
            received["body"] = request(server, f"/a/{digest}")[2]

        client = threading.Thread(target=reader)
        client.start()
        time.sleep(0.02)

        server.shutdown()
        server.server_close()  # joins the handler thread rather than cutting it off
        client.join(timeout=15)
        thread.join(timeout=5)

        assert received.get("body") == payload


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------


def test_an_occupied_port_fails_without_disturbing_the_process_already_there():
    with workspace() as (runner, db_path, _):
        _add(runner, "Somebody else's port")
        squatter = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        squatter.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        squatter.bind(("127.0.0.1", 0))
        squatter.listen(1)
        port = squatter.getsockname()[1]
        try:
            with pytest.raises(OSError):
                create_server("127.0.0.1", port, db_path=db_path)

            # The squatter still owns the port and still accepts.
            with closing(socket.create_connection(("127.0.0.1", port), timeout=5)):
                conn, _ = squatter.accept()
                conn.close()
        finally:
            squatter.close()


def test_the_serve_command_reports_an_occupied_port_readably(monkeypatch):
    from bloon.view import server as server_module

    def _boom(*args, **kwargs):
        raise OSError(48, "Address already in use")

    monkeypatch.setattr(server_module, "create_server", _boom)

    with workspace() as (runner, _db_path, _):
        result = runner.invoke(main, ["serve", "--port", "8791"])

        assert result.exit_code != 0
        assert "Traceback" not in result.output
        assert "Address already in use" in result.output
        assert "left alone" in result.output


def test_probing_reports_false_when_nothing_is_listening():
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    assert probe_server("127.0.0.1", port, timeout=0.3) is False


def test_probing_recognizes_a_running_viewer():
    with workspace() as (runner, db_path, _):
        _add(runner, "Probe me")
        with running(db_path) as server:
            assert probe_server("127.0.0.1", server.port, timeout=2.0) is True


def test_probing_rejects_a_stranger_on_the_port():
    """Something else answering on 8791 is not a bloon server."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    def answer() -> None:
        try:
            conn, _ = listener.accept()
            conn.recv(4096)
            conn.sendall(b"HTTP/1.0 200 OK\r\nServer: nginx\r\nContent-Length: 0\r\n\r\n")
            conn.close()
        except OSError:  # pragma: no cover - the listener closed first
            pass

    thread = threading.Thread(target=answer, daemon=True)
    thread.start()
    try:
        assert probe_server("127.0.0.1", port, timeout=2.0) is False
    finally:
        listener.close()
        thread.join(timeout=2)


def test_the_server_finishes_what_it_started_by_configuration():
    """The two attributes that make ``server_close`` wait, stated once."""
    assert ViewHTTPServer.daemon_threads is False
    assert ViewHTTPServer.block_on_close is True


def test_a_wildcard_in_the_term_cannot_make_provenance_name_the_wrong_comment():
    """`_` and `%` are LIKE wildcards, and the excerpt is the one field whose
    whole job is explaining why a row matched."""
    with workspace() as (runner, db_path, _):
        task_id = _add(runner, "Unremarkable title")
        _run(runner, "comment", task_id, "Older decoy: core-sources is not the term.")
        _run(runner, "comment", task_id, "Exact match: core_sources is the term.")

        with running(db_path) as server:
            _, _, body = request(server, "/search?q=core_sources")

        text = body.decode()
        assert "Exact match: core_sources is the term." in text
        assert "Older decoy" not in text
