"""Security fixture suite for :mod:`bloon.view.safety`.

This file is a release gate. Every assertion here defends against stored
content -- comment bodies, task titles, attachment filenames -- reaching a
browser as markup, as an active URL scheme, or as a response header.

The XSS fixtures assert on rendered output, not on implementation details, and
the inert-HTML check parses the output rather than grepping it, so an escaped
``onerror=`` in visible text does not read as a live attribute and a live one
cannot hide behind unusual spacing.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import tempfile
from html.parser import HTMLParser
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.view.safety import (
    CONTENT_SECURITY_POLICY,
    DEFAULT_INLINE_SIZE_LIMIT,
    AttachmentDisposition,
    Disposition,
    autolink_task_ids,
    build_content_security_policy,
    classify_attachment,
    content_disposition,
    csp_source_hash,
    escape_html,
    render_markdown,
    safe_url,
    sanitize_filename,
    sanitize_header_value,
    security_headers,
    strip_terminal_sequences,
)

# --------------------------------------------------------------------------
# Inert-HTML verification
# --------------------------------------------------------------------------

# Tags that can execute script, load remote content, navigate, or change the
# document base. None may ever appear in rendered output.
FORBIDDEN_TAGS = frozenset(
    {
        "applet",
        "base",
        "embed",
        "form",
        "frame",
        "frameset",
        "iframe",
        "link",
        "math",
        "meta",
        "object",
        "script",
        "style",
        "svg",
    }
)

# Attributes whose value is fetched or navigated to, and must therefore survive
# the URL allowlist.
URL_ATTRIBUTES = frozenset(
    {
        "action",
        "background",
        "data",
        "formaction",
        "href",
        "poster",
        "src",
        "srcset",
        "xlink:href",
    }
)


class _InertChecker(HTMLParser):
    """Collect every tag and attribute a browser would actually act on."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.violations: list[str] = []

    def _check(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in FORBIDDEN_TAGS:
            self.violations.append(f"forbidden tag <{tag}>")
        for name, value in attrs:
            lowered = name.lower()
            if lowered.startswith("on"):
                self.violations.append(f"event attribute {name}= on <{tag}>")
            if lowered in URL_ATTRIBUTES and value is not None:
                if safe_url(value) is None:
                    self.violations.append(f"unsafe {name}={value!r} on <{tag}>")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._check(tag, attrs)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._check(tag, attrs)


def assert_inert(html: str) -> None:
    """Fail if rendered output contains anything a browser would execute."""
    lowered = html.lower()
    assert "<script" not in lowered, f"raw script tag survived: {html!r}"
    assert "</script" not in lowered, f"raw script close tag survived: {html!r}"

    checker = _InertChecker()
    checker.feed(html)
    checker.close()
    assert not checker.violations, f"{checker.violations} in {html!r}"

    for match in re.finditer(r'(?:href|src|action|data)\s*=\s*"([^"]*)"', html, re.IGNORECASE):
        assert safe_url(match.group(1)) is not None, f"unsafe URL {match.group(1)!r} in {html!r}"


# --------------------------------------------------------------------------
# The XSS fixture corpus
# --------------------------------------------------------------------------

_SVG_ALERT_B64 = base64.b64encode(b"<svg onload=alert(1)></svg>").decode()
_HTML_ALERT_B64 = base64.b64encode(b"<script>alert(1)</script>").decode()

XSS_FIXTURES: list[tuple[str, str]] = [
    ("script_tag", "<script>alert(1)</script>"),
    ("script_tag_uppercase", "<SCRIPT>ALERT(1)</SCRIPT>"),
    ("script_src_remote", '<script src="http://evil.example/x.js"></script>'),
    ("script_unclosed", "<script>alert(1)"),
    ("script_split_by_comment", "<scr<!---->ipt>alert(1)</script>"),
    ("img_onerror_bare", "<img src=x onerror=alert(1)>"),
    ("img_onerror_quoted", '<img src="x" onerror="alert(1)">'),
    ("img_onerror_newline", '<img src="x"\nonerror="alert(1)">'),
    ("body_onload", "<body onload=alert(1)>"),
    ("details_ontoggle", "<details open ontoggle=alert(1)>x</details>"),
    ("svg_onload", "<svg onload=alert(1)>"),
    ("svg_nested_script", "<svg><script>alert(1)</script></svg>"),
    ("svg_animate", '<svg><animate onbegin="alert(1)" attributeName="x" /></svg>'),
    ("iframe_javascript", '<iframe src="javascript:alert(1)"></iframe>'),
    ("iframe_srcdoc", '<iframe srcdoc="<script>alert(1)</script>"></iframe>'),
    ("object_data_html", f'<object data="data:text/html;base64,{_HTML_ALERT_B64}"></object>'),
    ("embed_svg", f'<embed src="data:image/svg+xml;base64,{_SVG_ALERT_B64}" />'),
    ("meta_refresh", '<meta http-equiv="refresh" content="0;url=javascript:alert(1)">'),
    ("base_tag", '<base href="http://evil.example/">'),
    ("form_javascript_action", '<form action="javascript:alert(1)"><input></form>'),
    ("style_block", '<style>body{background:url("javascript:alert(1)")}</style>'),
    ("link_stylesheet", '<link rel="stylesheet" href="http://evil.example/x.css">'),
    ("math_xlink", '<math><maction xlink:href="javascript:alert(1)">x</maction></math>'),
    ("md_link_javascript", "[click](javascript:alert(1))"),
    ("md_link_javascript_mixed_case", "[click](JaVaScRiPt:alert(1))"),
    ("md_link_javascript_padded", "[click](   javascript:alert(1)   )"),
    ("md_link_javascript_named_entity", "[click](javascript&colon;alert(1))"),
    ("md_link_javascript_numeric_entity", "[click](&#106;avascript:alert(1))"),
    ("md_link_javascript_hex_entity", "[click](&#x6a;avascript:alert(1))"),
    ("md_link_javascript_percent", "[click](%6a%61vascript:alert(1))"),
    ("md_link_javascript_zero_width", "[click](java​script:alert(1))"),
    ("md_link_vbscript", "[click](vbscript:msgbox(1))"),
    ("md_link_data_html", f"[click](data:text/html;base64,{_HTML_ALERT_B64})"),
    ("md_link_file_scheme", "[click](file:///etc/passwd)"),
    ("md_link_title_breakout", '[click](https://ok.example "x\\" onmouseover=alert(1) y")'),
    ("md_image_javascript", "![alt](javascript:alert(1))"),
    ("md_image_data_svg", f"![alt](data:image/svg+xml;base64,{_SVG_ALERT_B64})"),
    ("md_image_alt_breakout", '![" onerror="alert(1)](https://ok.example/a.png)'),
    ("md_autolink_javascript_text", "javascript:alert(1)"),
    ("raw_html_block", "<div>\n<p>hello</p>\n<script>alert(1)</script>\n</div>"),
    ("raw_html_in_list", "- item\n- <img src=x onerror=alert(1)>"),
    ("raw_html_in_blockquote", "> <script>alert(1)</script>"),
    ("raw_html_in_table", "| a |\n|---|\n| <script>alert(1)</script> |"),
    ("raw_html_in_heading", "# <script>alert(1)</script>"),
    ("malformed_nesting", "<div><p>unbalanced</div><script>alert(1)"),
    ("malformed_attribute_quote", '<img src="x onerror=alert(1)>'),
    ("attribute_breakout", '"><script>alert(1)</script>'),
    ("double_encoded_entities", "&amp;lt;script&amp;gt;alert(1)&amp;lt;/script&amp;gt;"),
    ("preencoded_entities", "&lt;script&gt;alert(1)&lt;/script&gt;"),
    ("fenced_code_with_script", "```html\n<script>alert(1)</script>\n```"),
    ("code_span_with_script", "`<script>alert(1)</script>`"),
    ("null_byte_in_tag", "<scr\x00ipt>alert(1)</scr\x00ipt>"),
    ("cdata_section", "<![CDATA[<script>alert(1)</script>]]>"),
    ("comment_breakout", "<!--><script>alert(1)</script>-->"),
]

XSS_FIXTURE_COUNT = len(XSS_FIXTURES)


@pytest.mark.parametrize("name,payload", XSS_FIXTURES, ids=[n for n, _ in XSS_FIXTURES])
def test_xss_fixture_renders_inert(name: str, payload: str) -> None:
    assert_inert(render_markdown(payload))


@pytest.mark.parametrize("name,payload", XSS_FIXTURES, ids=[n for n, _ in XSS_FIXTURES])
def test_xss_fixture_inert_after_autolinking(name: str, payload: str) -> None:
    """Autolinking runs over rendered output and must not reopen a hole."""
    rendered = render_markdown(f"{payload}\n\nsee bl-1")
    assert_inert(autolink_task_ids(rendered, ["bl-1"], lambda task_id: f"/{task_id}"))


@pytest.mark.parametrize("name,payload", XSS_FIXTURES, ids=[n for n, _ in XSS_FIXTURES])
def test_xss_fixture_inert_as_escaped_title(name: str, payload: str) -> None:
    """Task titles are rendered as escaped text, not markdown."""
    assert_inert(f"<h1>{escape_html(payload)}</h1>")


def test_fixture_suite_is_not_silently_empty() -> None:
    """A truncated fixture list would make the gate pass by doing nothing."""
    assert XSS_FIXTURE_COUNT >= 40
    assert len({name for name, _ in XSS_FIXTURES}) == XSS_FIXTURE_COUNT


def test_inert_checker_catches_a_live_payload() -> None:
    """The gate must be able to fail; otherwise it proves nothing."""
    with pytest.raises(AssertionError):
        assert_inert("<script>alert(1)</script>")
    with pytest.raises(AssertionError):
        assert_inert('<img src="x" onerror="alert(1)">')
    with pytest.raises(AssertionError):
        assert_inert('<a href="javascript:alert(1)">x</a>')


# --------------------------------------------------------------------------
# render_markdown
# --------------------------------------------------------------------------


def test_render_markdown_escapes_raw_html_as_visible_text() -> None:
    out = render_markdown("<script>alert(1)</script>")
    assert "&lt;script&gt;" in out
    assert "<script" not in out


def test_render_markdown_empty_input() -> None:
    assert render_markdown("") == ""
    assert render_markdown(None) == ""


def test_render_markdown_keeps_safe_link() -> None:
    out = render_markdown("[docs](https://example.com/a?b=1&c=2)")
    assert 'href="https://example.com/a?b=1&amp;c=2"' in out
    assert 'rel="noopener noreferrer"' in out


def test_render_markdown_relative_and_anchor_links_survive() -> None:
    assert 'href="/bl-1"' in render_markdown("[parent](/bl-1)")
    assert 'href="#comments"' in render_markdown("[jump](#comments)")


def test_render_markdown_unsafe_link_becomes_inert_text() -> None:
    out = render_markdown("[click me](javascript:alert(1))")
    assert "<a " not in out
    assert "click me" in out
    assert "javascript" not in out.lower()


def test_render_markdown_renders_tables() -> None:
    out = render_markdown("| a | b |\n|---|---|\n| 1 | 2 |")
    assert "<table>" in out
    assert "<th>a</th>" in out


def test_render_markdown_renders_fenced_code_with_language_class() -> None:
    out = render_markdown("```python\nprint('x')\n```")
    assert '<pre><code class="language-python">' in out


def test_render_markdown_task_lists_are_disabled_inputs() -> None:
    out = render_markdown("- [ ] todo\n- [x] done")
    assert 'type="checkbox" disabled' in out


def test_render_markdown_permits_base64_raster_data_image() -> None:
    out = render_markdown("![x](data:image/png;base64,iVBORw0KGgo=)")
    assert 'src="data:image/png;base64,iVBORw0KGgo="' in out


def test_render_markdown_is_thread_safe() -> None:
    """The threading server renders concurrently; one shared parser is not safe."""
    import threading

    results: list[str] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            for _ in range(50):
                results.append(render_markdown("# h\n\n<script>alert(1)</script>\n\n- a\n- b"))
        except BaseException as exc:  # pragma: no cover - only on a real race
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    assert len(results) == 400
    assert len(set(results)) == 1
    assert_inert(results[0])


# --------------------------------------------------------------------------
# safe_url
# --------------------------------------------------------------------------

SAFE_URLS = [
    "http://example.com",
    "https://example.com/path?q=1#frag",
    "HTTPS://EXAMPLE.COM",
    "mailto:someone@example.com",
    "/bl-152",
    "bl-152.html",
    "./relative/path",
    "../up/one",
    "#anchor",
    "?query=1",
    "data:image/png;base64,iVBORw0KGgo=",
    "data:image/jpeg;base64,AAAA",
    "data:image/gif;base64,AAAA",
    "data:image/webp;base64,AAAA",
    "DATA:IMAGE/PNG;BASE64,AAAA",
]

UNSAFE_URLS = [
    "javascript:alert(1)",
    "JavaScript:alert(1)",
    "JaVaScRiPt:alert(1)",
    "  javascript:alert(1)",
    "javascript:alert(1)   ",
    "java\nscript:alert(1)",
    "java\rscript:alert(1)",
    "java\tscript:alert(1)",
    "java\x00script:alert(1)",
    "\x01javascript:alert(1)",
    "java​script:alert(1)",
    "java﻿script:alert(1)",
    "javascript&colon;alert(1)",
    "&#106;avascript:alert(1)",
    "&#x6a;avascript:alert(1)",
    "&amp;#106;avascript:alert(1)",
    "%6a%61vascript:alert(1)",
    "%256a%2561vascript:alert(1)",
    "vbscript:msgbox(1)",
    "VBScript:msgbox(1)",
    "file:///etc/passwd",
    "data:text/html;base64,PHNjcmlwdD4=",
    "data:text/html,<script>alert(1)</script>",
    "data:image/svg+xml;base64,PHN2Zz4=",
    "data:image/svg+xml,<svg onload=alert(1)>",
    "data:application/javascript,alert(1)",
    "tel:+15551234567",
    "ftp://example.com/x",
    "irc://example.com",
    "chrome://settings",
    "about:blank",
    "blob:https://example.com/uuid",
    "",
    "   ",
]


@pytest.mark.parametrize("url", SAFE_URLS)
def test_safe_url_allows(url: str) -> None:
    assert safe_url(url) is not None


@pytest.mark.parametrize("url", UNSAFE_URLS)
def test_safe_url_rejects(url: str) -> None:
    assert safe_url(url) is None


def test_safe_url_returns_control_free_value() -> None:
    assert safe_url("https://example.com/\x01a\nb") == "https://example.com/ab"


def test_safe_url_handles_none() -> None:
    assert safe_url(None) is None


# --------------------------------------------------------------------------
# classify_attachment
# --------------------------------------------------------------------------

PNG_HEAD = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
JPEG_HEAD = b"\xff\xd8\xff\xe0\x00\x10JFIF"
GIF_HEAD = b"GIF89a\x01\x00"
WEBP_HEAD = b"RIFF\x24\x00\x00\x00WEBPVP8 "


def test_html_attachment_is_never_inline() -> None:
    """23 stored HTML attachments exist in the live corpus."""
    for filename, mime in [
        ("report.html", "text/html"),
        ("report.html", None),
        ("report.md", "text/html"),
        ("report", "text/html; charset=utf-8"),
        ("report.htm", None),
        ("report.xhtml", None),
    ]:
        result = classify_attachment(filename, mime, 1024, b"<!DOCTYPE html><html></html>")
        assert result.disposition is Disposition.DOWNLOAD, (filename, mime)
        assert result.content_type == "application/octet-stream"


def test_svg_attachment_is_never_inline() -> None:
    for filename, mime in [
        ("logo.svg", "image/svg+xml"),
        ("logo.svg", None),
        ("logo.png", "image/svg+xml"),
        ("logo", None),
    ]:
        result = classify_attachment(filename, mime, 512, b"<svg onload=alert(1)></svg>")
        assert result.disposition is Disposition.DOWNLOAD, (filename, mime)


def test_xml_attachment_is_download() -> None:
    result = classify_attachment("data.xml", None, 512, b"<?xml version='1.0'?><a/>")
    assert result.disposition is Disposition.DOWNLOAD


def test_javascript_attachment_is_download() -> None:
    result = classify_attachment("payload.js", None, 512, b"alert(1)")
    assert result.disposition is Disposition.DOWNLOAD


def test_content_sniff_demotes_a_trusted_text_label() -> None:
    """Sniffing may only demote. A markdown label over HTML bytes is a download."""
    result = classify_attachment("brief.md", "text/markdown", 1024, b"<!DOCTYPE html><html>")
    assert result.disposition is Disposition.DOWNLOAD
    assert "active content type" in result.reason

    svg_bodied = classify_attachment("brief.md", "text/markdown", 1024, b"<svg onload=alert(1)>")
    assert svg_bodied.disposition is Disposition.DOWNLOAD
    assert "image/svg+xml" in svg_bodied.reason


def test_content_sniff_never_promotes_to_inline() -> None:
    """Bytes that look like markdown cannot rescue a type off the allowlist."""
    result = classify_attachment("archive.zip", "application/zip", 1024, b"# looks like markdown")
    assert result.disposition is Disposition.DOWNLOAD


def test_classifier_never_emits_an_active_content_type() -> None:
    """No input may produce a servable HTML or SVG content type."""
    heads = [b"<html>", b"<svg>", b"# md", PNG_HEAD, b"\x00\x01", b"{}"]
    names = ["a.md", "a.html", "a.svg", "a.png", "a.bin", None, "a.json"]
    mimes = ["text/html", "image/svg+xml", "text/markdown", "image/png", None, "application/xml"]
    for head in heads:
        for name in names:
            for mime in mimes:
                result = classify_attachment(name, mime, 100, head)
                assert "html" not in result.content_type
                assert "svg" not in result.content_type
                assert "xml" not in result.content_type


def test_markdown_attachment_inlines() -> None:
    result = classify_attachment("brief.md", "text/markdown", 4096, b"# Heading\n")
    assert result.disposition is Disposition.INLINE_MARKDOWN
    assert result.is_inline


def test_null_stored_mime_resolves_by_extension() -> None:
    """1,097 of 1,835 stored attachments have a NULL mime_type."""
    result = classify_attachment("brief.md", None, 4096, b"# Heading\n")
    assert result.disposition is Disposition.INLINE_MARKDOWN
    assert result.label == "text/markdown"


def test_null_mime_and_no_extension_falls_back_to_sniff() -> None:
    result = classify_attachment("NOTES", None, 40, b"just some prose\n")
    assert result.disposition is Disposition.INLINE_TEXT
    assert result.label == "text/plain"


def test_json_attachment_inlines() -> None:
    result = classify_attachment("data.json", None, 40, b'{"a": 1}')
    assert result.disposition is Disposition.INLINE_JSON


@pytest.mark.parametrize(
    "filename,head,expected",
    [
        ("a.png", PNG_HEAD, "image/png"),
        ("a.jpg", JPEG_HEAD, "image/jpeg"),
        ("a.gif", GIF_HEAD, "image/gif"),
        ("a.webp", WEBP_HEAD, "image/webp"),
    ],
)
def test_raster_images_inline_when_content_matches(
    filename: str, head: bytes, expected: str
) -> None:
    result = classify_attachment(filename, None, 2048, head)
    assert result.disposition is Disposition.INLINE_IMAGE
    assert result.content_type == expected


def test_image_extension_with_mismatched_content_is_download() -> None:
    """A renamed SVG must not ride an image extension into the page."""
    result = classify_attachment("logo.png", "image/png", 512, b"<svg onload=alert(1)></svg>")
    assert result.disposition is Disposition.DOWNLOAD


def test_image_without_content_head_is_download() -> None:
    result = classify_attachment("logo.png", "image/png", 512, b"")
    assert result.disposition is Disposition.DOWNLOAD


def test_binary_under_a_text_type_is_download() -> None:
    result = classify_attachment("notes.md", "text/markdown", 512, b"\x00\x01\x02\x03binary")
    assert result.disposition is Disposition.DOWNLOAD


def test_unknown_binary_is_download() -> None:
    result = classify_attachment("archive.bin", None, 512, b"PK\x03\x04\x00\x00")
    assert result.disposition is Disposition.DOWNLOAD


def test_pdf_is_download() -> None:
    result = classify_attachment("doc.pdf", "application/pdf", 512, b"%PDF-1.7\n")
    assert result.disposition is Disposition.DOWNLOAD


def test_oversize_attachment_is_download() -> None:
    """Largest observed attachment is 19.7 MB, which is not a ceiling."""
    result = classify_attachment("huge.md", "text/markdown", 19_700_000, b"# big\n")
    assert result.disposition is Disposition.DOWNLOAD
    assert "exceeds inline limit" in result.reason


def test_size_limit_boundary() -> None:
    at_limit = classify_attachment("a.md", "text/markdown", DEFAULT_INLINE_SIZE_LIMIT, b"# x")
    over_limit = classify_attachment("a.md", "text/markdown", DEFAULT_INLINE_SIZE_LIMIT + 1, b"# x")
    assert at_limit.disposition is Disposition.INLINE_MARKDOWN
    assert over_limit.disposition is Disposition.DOWNLOAD


def test_size_limit_is_configurable() -> None:
    result = classify_attachment("a.md", "text/markdown", 2048, b"# x", inline_size_limit=1024)
    assert result.disposition is Disposition.DOWNLOAD
    bigger = classify_attachment("a.md", "text/markdown", 2048, b"# x", inline_size_limit=4096)
    assert bigger.disposition is Disposition.INLINE_MARKDOWN


def test_unknown_size_is_download() -> None:
    result = classify_attachment("a.md", "text/markdown", None, b"# x")
    assert result.disposition is Disposition.DOWNLOAD


def test_disposition_always_reports_a_content_type() -> None:
    result = classify_attachment(None, None, None, None)
    assert isinstance(result, AttachmentDisposition)
    assert result.content_type
    assert result.is_download


def test_extension_case_is_ignored() -> None:
    assert classify_attachment("A.HTML", None, 100, b"<html>").is_download
    assert classify_attachment("A.MD", None, 100, b"# x").is_inline


def test_path_traversal_in_filename_does_not_change_extension_handling() -> None:
    result = classify_attachment("../../etc/passwd.html", None, 100, b"<html>")
    assert result.is_download


# --------------------------------------------------------------------------
# Header sanitization
# --------------------------------------------------------------------------

HEADER_INJECTION_FILENAME = 'evil"\r\nSet-Cookie: x=y.md'


def test_sanitize_header_value_strips_crlf() -> None:
    assert "\r" not in sanitize_header_value("a\r\nb")
    assert "\n" not in sanitize_header_value("a\r\nb")
    assert sanitize_header_value("a\r\nX-Injected: 1") == "aX-Injected: 1"


def test_sanitize_header_value_strips_all_control_characters() -> None:
    value = sanitize_header_value("a\x00b\x1fc\x7fd\x85e")
    assert value == "abcde"


def test_sanitize_header_value_handles_empty() -> None:
    assert sanitize_header_value("") == ""
    assert sanitize_header_value(None) == ""


def test_attachment_filename_cannot_inject_headers() -> None:
    """`send_header` writes values through unvalidated, so the value must be clean."""
    header = content_disposition(HEADER_INJECTION_FILENAME)
    assert "\r" not in header
    assert "\n" not in header
    assert header.count('"') == 2, header

    # Exactly what BaseHTTPRequestHandler.send_header() puts on the wire.
    wire = f"Content-Disposition: {header}\r\n".encode("latin-1")
    assert wire.count(b"\r\n") == 1
    assert wire.endswith(b"\r\n")
    assert len(wire.split(b"\r\n")[0].split(b": ", 1)) == 2


def test_content_disposition_forces_attachment_by_default() -> None:
    assert content_disposition("notes.md").startswith("attachment;")
    assert content_disposition("notes.md", inline=True).startswith("inline;")


def test_content_disposition_encodes_non_ascii_names() -> None:
    header = content_disposition("résumé 履歴書.md")
    header.encode("latin-1")
    assert "filename*=UTF-8''" in header
    assert "%" in header.split("filename*=UTF-8''")[1]


def test_content_disposition_escapes_quotes_and_semicolons() -> None:
    header = content_disposition('a";b;c\\d.md')
    ascii_part = header.split('filename="')[1].split('"')[0]
    assert '"' not in ascii_part
    assert ";" not in ascii_part
    assert "\\" not in ascii_part


def test_sanitize_filename_strips_paths_and_controls() -> None:
    assert sanitize_filename("../../etc/passwd") == "passwd"
    assert sanitize_filename("dir\\sub\\file.md") == "file.md"
    assert sanitize_filename("a\r\nb.md") == "ab.md"
    assert sanitize_filename("") == "attachment"
    assert sanitize_filename(None) == "attachment"
    assert sanitize_filename("..") == "attachment"


# --------------------------------------------------------------------------
# Security headers
# --------------------------------------------------------------------------


def test_security_headers_present() -> None:
    headers = security_headers()
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["Content-Security-Policy"] == CONTENT_SECURITY_POLICY


def test_csp_is_restrictive() -> None:
    assert CONTENT_SECURITY_POLICY.startswith("default-src 'none'")
    assert "img-src 'self' data:" in CONTENT_SECURITY_POLICY
    assert "form-action 'self'" in CONTENT_SECURITY_POLICY
    assert "frame-ancestors 'none'" in CONTENT_SECURITY_POLICY
    assert "*" not in CONTENT_SECURITY_POLICY
    assert "http:" not in CONTENT_SECURITY_POLICY
    assert "https:" not in CONTENT_SECURITY_POLICY


def test_csp_carries_no_unsafe_inline() -> None:
    """script-src is admitted by hash, never by 'unsafe-inline'."""
    assert "'unsafe-inline'" not in CONTENT_SECURITY_POLICY
    assert "'unsafe-eval'" not in CONTENT_SECURITY_POLICY
    assert "script-src 'sha256-" in CONTENT_SECURITY_POLICY


def test_csp_script_hashes_match_the_shipped_inline_scripts() -> None:
    """The policy's hashes are exactly those of the document's inline scripts."""
    from bloon.view.assets import PAGE_JS, THEME_BOOT_JS

    for source in (THEME_BOOT_JS, PAGE_JS):
        assert csp_source_hash(source) in CONTENT_SECURITY_POLICY


def test_csp_style_hash_matches_the_shipped_inline_style() -> None:
    from bloon.view.assets import PAGE_CSS

    assert csp_source_hash(PAGE_CSS) in CONTENT_SECURITY_POLICY


def test_csp_source_hash_is_sha256_base64() -> None:
    token = csp_source_hash("alert(1)")
    assert token.startswith("'sha256-") and token.endswith("'")
    payload = token[len("'sha256-") : -1]
    expected = base64.b64encode(hashlib.sha256(b"alert(1)").digest()).decode("ascii")
    assert payload == expected


def test_build_csp_collapses_missing_directives_to_none() -> None:
    policy = build_content_security_policy(script_sources=(), style_sources=())
    assert "script-src 'none'" in policy
    assert "style-src 'none'" in policy
    assert "'unsafe-inline'" not in policy


# --------------------------------------------------------------------------
# Terminal control-sequence stripping (read / comment --list output boundary)
# --------------------------------------------------------------------------


def test_strip_terminal_sequences_removes_esc_and_osc52() -> None:
    # An OSC 52 clipboard-write payload wrapped around plain text. Only the
    # control bytes (ESC and the BEL terminator) are removed; the literal ASCII
    # that made up the sequence is left inert, so it can never re-arm.
    payload = "before\x1b]52;c;ZXZpbA==\x07after"
    cleaned = strip_terminal_sequences(payload)
    assert "\x1b" not in cleaned
    assert "\x07" not in cleaned
    assert cleaned == "before]52;c;ZXZpbA==after"


def test_strip_terminal_sequences_removes_c1_controls() -> None:
    # An 8-bit CSI (\x9b) and a raw DEL (\x7f) are removed; ordinary text stays.
    assert strip_terminal_sequences("a\x9b31mb\x7fc") == "a31mbc"


def test_strip_terminal_sequences_preserves_tab_and_newline() -> None:
    assert strip_terminal_sequences("a\tb\nc") == "a\tb\nc"


def test_strip_terminal_sequences_drops_carriage_return() -> None:
    # A lone CR can rewrite the current line; it is a control, not layout.
    assert "\r" not in strip_terminal_sequences("done\rHIDDEN")


def test_strip_terminal_sequences_handles_none() -> None:
    assert strip_terminal_sequences(None) == ""


def test_no_cors_header_of_any_kind() -> None:
    """Loopback is not a boundary against the browser the user already has open."""
    for name in security_headers():
        assert not name.lower().startswith("access-control-")


def test_security_headers_are_header_safe() -> None:
    for name, value in security_headers().items():
        assert sanitize_header_value(value) == value
        assert "\r" not in name and "\n" not in name


# --------------------------------------------------------------------------
# Task ID autolinking
# --------------------------------------------------------------------------


def _href(task_id: str) -> str:
    return f"/{task_id}"


def test_autolink_links_known_id() -> None:
    out = autolink_task_ids("<p>see bl-152 now</p>", ["bl-152"], _href)
    assert '<a href="/bl-152" class="task-link">bl-152</a>' in out


def test_autolink_ignores_unknown_id() -> None:
    out = autolink_task_ids("<p>see zz-999 now</p>", ["bl-152"], _href)
    assert "<a " not in out
    assert "zz-999" in out


def test_autolink_does_not_fire_inside_code_span() -> None:
    rendered = render_markdown("literal `bl-152` here")
    out = autolink_task_ids(rendered, ["bl-152"], _href)
    assert "<code>bl-152</code>" in out
    assert "<a " not in out


def test_autolink_does_not_fire_inside_fenced_code_block() -> None:
    rendered = render_markdown("```\nbloon show bl-152\n```")
    out = autolink_task_ids(rendered, ["bl-152"], _href)
    assert "<a " not in out
    assert "bloon show bl-152" in out


def test_autolink_fires_outside_but_not_inside_a_fence() -> None:
    rendered = render_markdown("before bl-152\n\n```\nbl-152\n```\n\nafter bl-152")
    out = autolink_task_ids(rendered, ["bl-152"], _href)
    assert out.count('class="task-link"') == 2
    assert "<pre><code>bl-152\n</code></pre>" in out


def test_autolink_does_not_nest_inside_existing_anchor() -> None:
    html = '<p><a href="/x">bl-152</a> and bl-152</p>'
    out = autolink_task_ids(html, ["bl-152"], _href)
    assert out.count("<a ") == 2


def test_autolink_does_not_touch_attribute_values() -> None:
    html = '<p><img src="/img/bl-152.png" alt="bl-152" /> bl-152</p>'
    out = autolink_task_ids(html, ["bl-152"], _href)
    assert 'src="/img/bl-152.png"' in out
    assert 'alt="bl-152"' in out
    assert out.count('class="task-link"') == 1


def test_autolink_respects_token_boundaries() -> None:
    html = "<p>bl-152 some-bl-152-thing xbl-152 bl-152x bl-152.</p>"
    out = autolink_task_ids(html, ["bl-152"], _href)
    assert out.count('class="task-link"') == 2  # the bare one and the sentence-final one
    assert "some-bl-152-thing" in out
    assert "xbl-152" in out


def test_autolink_degrades_when_href_is_unavailable() -> None:
    """Static mode: a neighbor that was not materialized stays inert text."""
    out = autolink_task_ids("<p>bl-152</p>", ["bl-152"], lambda _task_id: None)
    assert "<a " not in out
    assert "bl-152" in out


def test_autolink_rejects_unsafe_href() -> None:
    out = autolink_task_ids("<p>bl-152</p>", ["bl-152"], lambda t: f"javascript:alert('{t}')")
    assert "<a " not in out
    assert "javascript" not in out


def test_autolink_handles_empty_inputs() -> None:
    assert autolink_task_ids("", ["bl-1"], _href) == ""
    assert autolink_task_ids("<p>bl-1</p>", [], _href) == "<p>bl-1</p>"


def test_autolink_matches_prefix_lengths_two_to_four() -> None:
    known = ["bl-1", "ctx-2", "wksp-3", "a-4", "abcde-5"]
    out = autolink_task_ids("<p>bl-1 ctx-2 wksp-3 a-4 abcde-5</p>", known, _href)
    assert out.count('class="task-link"') == 3
    assert "a-4" in out and "abcde-5" in out


def test_autolink_output_stays_inert() -> None:
    rendered = render_markdown("bl-1 <script>alert(1)</script>")
    assert_inert(autolink_task_ids(rendered, ["bl-1"], _href))


# --------------------------------------------------------------------------
# End to end: content stored through the CLI renders inert
# --------------------------------------------------------------------------


def _extract_task_id(output: str) -> str:
    for line in output.splitlines():
        if "Created" in line:
            return line.split()[1].rstrip(":")
    return output.split()[1].rstrip(":")


def _load_json(output: str) -> dict:
    """Parse JSON output, skipping any warning banner the CLI printed first."""
    start = output.index("{")
    return json.loads(output[start:])


def test_stored_title_and_comment_render_inert() -> None:
    """The end-to-end claim: no stored task content produces executable markup."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        title = "Fix <script>alert(1)</script> in parser"
        result = runner.invoke(main, ["add", title, "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0, result.output
        task_id = _extract_task_id(result.output)

        body = "\n\n".join(payload for _name, payload in XSS_FIXTURES)
        result = runner.invoke(main, ["comment", task_id, body])
        assert result.exit_code == 0, result.output

        result = runner.invoke(main, ["show", task_id, "--json"])
        assert result.exit_code == 0, result.output

        task = _load_json(result.output)
        assert "<script>" in task["title"]

        assert_inert(f"<h1>{escape_html(task['title'])}</h1>")
        for comment in task["comments"]:
            rendered = render_markdown(comment["body"])
            assert_inert(rendered)
            assert_inert(autolink_task_ids(rendered, [task_id], _href))
