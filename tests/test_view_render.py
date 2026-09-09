"""Tests for :mod:`bloon.view.render`, :mod:`bloon.view.assets`, and
:mod:`bloon.view.resolver`.

Every assertion here is against **rendered output**. A renderer that produced
the right internal structure and the wrong document would pass a test written
against its helpers, so the tests read the HTML the reader would receive.

The fixtures are synthetic view models rather than database rows: the payload
layer has its own tests, and building tasks in memory is what makes the
pathological cases (25 subtasks, an all-checkpoint history, a 45 KB
``done_when``) cheap enough to cover.
"""

from __future__ import annotations

import re
import tempfile
from datetime import datetime
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.view.assets import (
    PAGE_CSS,
    PAGE_JS,
    THEME_BOOT_JS,
    asset_bytes,
)
from bloon.view.model import (
    AncestorView,
    AttachmentView,
    CommentView,
    LinkView,
    RefView,
    SubtaskView,
    TaskViewModel,
    rollup_from_statuses,
)
from bloon.view.render import (
    ATTACHMENT_GROUP_THRESHOLD,
    SUBTASK_GROUP_THRESHOLD,
    IndexRow,
    compact_url,
    middle_ellipsis,
    render_index_page,
    render_not_found,
    render_task_page,
    split_filename,
)
from bloon.view.resolver import (
    ContentAttachmentPolicy,
    MetadataAttachmentPolicy,
    ServedResolver,
    StaticResolver,
)
from bloon.view.status import normalize_priority, normalize_status

PROJECT = "viewrender"
PREFIX = "vr"

NOW = datetime(2026, 7, 20, 9, 12, 0)


@pytest.fixture(autouse=True)
def _never_touch_the_real_database(tmp_path, monkeypatch):
    """Belt and braces: nothing in this module can reach the user's DB."""
    monkeypatch.setenv("BLOON_DB_PATH", str(tmp_path / "guard.db"))


# ---------------------------------------------------------------------------
# Fixture builders
# ---------------------------------------------------------------------------


def comment(cid: int, body: str, *, minute: int = 0) -> CommentView:
    stamp = datetime(2026, 7, 20, 9, minute)
    return CommentView(
        id=cid,
        task_id="vr-1",
        body=body,
        created_at=stamp,
        created_at_raw=stamp.isoformat(),
        is_checkpoint=body.lstrip().lower().startswith("[checkpoint]"),
    )


def subtask(sid: str, title: str, status: str) -> SubtaskView:
    return SubtaskView(
        id=sid,
        title=title,
        status=normalize_status(status),
        priority=normalize_priority(2),
    )


def attachment(
    *,
    hash: str = "a" * 64,
    filename: str = "brief.md",
    mime: str | None = "text/markdown",
    size: int = 1200,
    primary: bool = False,
) -> AttachmentView:
    return AttachmentView(
        hash=hash,
        filename=filename,
        label="primary" if primary else None,
        mime_type=mime,
        size=size,
        size_display=f"{size}B",
        added_at=NOW,
        storage="db",
        status="ok",
        is_primary=primary,
    )


def make_task(**overrides) -> TaskViewModel:
    """A task with the shape most of these tests start from."""
    comments = overrides.pop("comments", ())
    subtasks = overrides.pop("subtasks", ())
    fields = {
        "id": "vr-1",
        "title": "Async DB read cancellation",
        "project": PROJECT,
        "status": normalize_status("open"),
        "priority": normalize_priority(1),
        "created_at": datetime(2026, 7, 18, 8, 0),
        "updated_at": NOW,
        "snapshot_at": NOW,
        "comments": tuple(comments),
        "subtasks": tuple(subtasks),
        "rollup": rollup_from_statuses([s.status for s in subtasks]),
    }
    if comments:
        substantive = [c for c in comments if not c.is_checkpoint]
        fields["latest_update"] = substantive[-1] if substantive else None
    for key, value in overrides.items():
        fields[key] = value
    return TaskViewModel(**fields)


def render(task: TaskViewModel, links=None, **kwargs) -> str:
    return render_task_page(task, links or ServedResolver(), **kwargs)


def section(html: str, anchor: str) -> str:
    """The markup of one section, by anchor."""
    start = html.index(f'id="{anchor}"')
    return html[start : html.index("</section>", start)]


def css_decls(css: str, selector: str) -> dict[str, str]:
    """Declarations that apply to ``selector``, parsed rather than substring-matched.

    ``assert ".refs .r-type{flex:none;" in BASE_CSS`` passes on the literal text
    and fails on a reformat, and it says nothing about whether the property
    reaches the element. Parsing the rules is barely more code and checks the
    thing the test claims to check.
    """
    found: dict[str, str] = {}
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    for block in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        selectors = [s.strip() for s in block.group(1).split(",")]
        if selector not in selectors:
            continue
        for decl in block.group(2).split(";"):
            if ":" in decl:
                prop, _, value = decl.partition(":")
                found[prop.strip()] = value.strip()
    return found


def topbar(html: str) -> str:
    """The sticky bar's markup, with the stylesheet excluded."""
    start = html.index('<header class="topbar">')
    return html[start : html.index("</header>", start)]


# ---------------------------------------------------------------------------
# Untrusted content
# ---------------------------------------------------------------------------


def test_script_in_title_does_not_survive_as_markup():
    html = render(make_task(title="<script>alert('xss')</script> boom"))
    assert "<script>alert" not in html
    assert "&lt;script&gt;alert" in html
    # Exactly the two the page ships: the theme boot and the page script.
    assert html.count("<script>") == 2


def test_script_in_comment_body_does_not_survive_as_markup():
    body = "before <script>alert(1)</script> <img src=x onerror=alert(2)> after"
    activity = section(render(make_task(comments=[comment(1, body)])), "activity")
    assert "<script>alert" not in activity
    assert "<img" not in activity
    # Present as visible text, absent as markup: escaped, not stripped.
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in activity
    assert "&lt;img src=x onerror=alert(2)&gt;" in activity


def test_javascript_ref_does_not_survive_as_href():
    task = make_task(
        refs=(
            RefView("link", "javascript:alert(1)", "Sneaky", None),
            RefView("link", "javascript://evil.example/%0Aalert(1)", "Sneakier", None),
            RefView("url", "https://example.test/ok", "Fine", None),
        )
    )
    html = render(task)
    rail = html[html.index('<ul class="refs">') : html.index("</ul>", html.index('class="refs"'))]
    assert "javascript" not in rail.lower().split("<a")[0] or "href" not in rail
    assert 'href="javascript' not in html.lower()
    # The rejected refs stay visible as inert text; nothing is silently dropped.
    assert "Sneaky" in rail and "Sneakier" in rail
    assert 'href="https://example.test/ok"' in rail
    assert 'rel="noopener noreferrer"' in rail


def _rail_refs(html: str) -> str:
    start = html.index('<ul class="refs">')
    return html[start : html.index("</ul>", start)]


def test_a_ref_does_not_print_its_type_twice():
    """The rail prints ``ref_type`` in its own column."""
    task = make_task(refs=(RefView("github", "example/repo#123", None, None),))
    rail = _rail_refs(render(task))
    assert ">example/repo#123<" in rail
    assert "github:agency-ai" not in rail


def test_an_opaque_url_ref_shows_what_it_is_rather_than_its_address():
    """A ~240px rail cannot show a UUID URL, and the UUID says nothing anyway."""
    url = "https://chatgpt.com/c/<id>"
    described = RefView("url", url, None, "ChatGPT review loop (2 iterations, approved)")
    bare = RefView("url", url, None, None)

    rail = _rail_refs(render(make_task(refs=(described, bare))))
    assert "ChatGPT review loop (2 iterations, approved)" in rail
    assert "chatgpt.com/c/00000000-000…" in rail
    # Elided for reading only: the link and the tooltip carry the whole address.
    assert f'href="{url}"' in rail
    assert f'title="{url}"' in rail


def test_the_ref_type_label_is_pinned_against_a_shrinking_flex_row():
    """``body{overflow-wrap:anywhere}`` let the flex label shrink to one
    character wide, so "url" rendered as three stacked letters.

    Two halves make the bug: the row is a flex container, and the label was
    allowed to shrink inside it. Both are asserted, because fixing either one
    alone would leave the defect reachable from the other.
    """
    assert css_decls(BASE_CSS, ".refs li")["display"] == "flex"
    assert css_decls(BASE_CSS, ".refs .r-type")["flex"] == "none"
    # The value, not the label, is what gives way when the row is too narrow.
    assert css_decls(BASE_CSS, ".refs .r-text")["text-overflow"] == "ellipsis"


def test_compact_url_keeps_the_host_and_a_readable_hint():
    assert compact_url("https://www.example.test/") == "example.test"
    assert compact_url("https://example.test/docs/api") == "example.test/docs/api"
    assert compact_url("https://example.test/" + "z" * 40).endswith("…")


def test_unsafe_markdown_link_renders_inert():
    html = render(make_task(description="[click me](javascript:alert(1))"))
    assert 'href="javascript' not in html
    assert "unsafe-link" in html


def test_bare_task_ids_link_only_within_the_known_neighborhood():
    task = make_task(
        subtasks=[subtask("vr-9", "Child", "open")],
        comments=[comment(1, "See vr-9 and vr-404 and `vr-9` in code")],
    )
    html = render(task)
    activity = section(html, "activity")
    assert '<a href="/vr-9" class="task-link">vr-9</a>' in activity
    # Unknown IDs stay plain text; an ID inside a code span stays literal.
    assert 'href="/vr-404"' not in html
    assert "<code>vr-9</code>" in activity


# ---------------------------------------------------------------------------
# done_when
# ---------------------------------------------------------------------------


def test_done_when_renders_no_checkboxes_without_literal_markers():
    task = make_task(
        done_when="- First criterion\n- Second criterion\n- Third criterion",
    )
    html = section(render(task), "done-when")
    assert "checkbox" not in html
    assert '<li id="dw-1">First criterion' in html


def test_done_when_on_a_completed_task_has_no_completion_indicators():
    task = make_task(
        status=normalize_status("done"),
        done_when="- First criterion\n- Second criterion",
    )
    html = section(render(task), "done-when")
    assert "checkbox" not in html
    assert "☐" not in html and "☑" not in html


def test_literal_task_list_markers_render_as_disabled_inputs():
    """The 2% of values that authored real state get it back, disabled."""
    task = make_task(done_when="- [x] Shipped\n- [ ] Not yet")
    html = section(render(task), "done-when")
    assert "checkbox" in html
    assert "disabled" in html


def test_single_line_done_when_renders_as_prose_not_a_broken_list():
    task = make_task(done_when="The FTS5 read path throws instead of hanging.")
    html = section(render(task), "done-when")
    assert "<p>The FTS5 read path throws instead of hanging.</p>" in html
    assert "<ul>" not in html and "<li>" not in html


def test_done_when_frontmatter_is_stripped_into_a_key_value_strip():
    task = make_task(done_when="---\nmode: behavioral\nowner: alex\n---\n- Ship it\n")
    html = section(render(task), "done-when")
    assert "frontmatter" in html
    assert "<dt>mode</dt><dd>behavioral</dd>" in html
    assert "<hr" not in html
    assert '<li id="dw-1">Ship it' in html


def test_verification_modes_render_as_chips_after_the_criterion():
    task = make_task(done_when="- [behavioral] Cancellation throws\n- [static] Socket is loopback")
    html = section(render(task), "done-when")
    assert "Cancellation throws<span class=\"mode-chip\">behavioral</span>" in html
    assert "[behavioral]" not in html
    # No private-use sentinel leaks into the document.
    assert "\ue000" not in html and "\ue001" not in html


def test_each_criterion_carries_a_stable_anchor():
    task = make_task(done_when="- First\n- Second\n- Third")
    html = section(render(task), "done-when")
    assert '<li id="dw-1">First' in html
    assert '<li id="dw-3">Third' in html
    assert html == section(render(task), "done-when")


def test_open_task_without_done_when_says_so():
    html = render(make_task())
    assert "No acceptance criteria" in html


def test_completed_task_without_done_when_stays_silent():
    html = render(make_task(status=normalize_status("done")))
    assert "No acceptance criteria" not in html
    assert 'id="done-when"' not in html


# ---------------------------------------------------------------------------
# Latest update and activity
# ---------------------------------------------------------------------------


def test_all_checkpoint_history_renders_without_a_latest_update_block():
    task = make_task(
        comments=[
            comment(1, "[Checkpoint] Git commit: abc123", minute=1),
            comment(2, "[Checkpoint] Completed task: vr-2", minute=2),
        ]
    )
    html = render(task)
    assert 'id="latest-update"' not in html
    assert "Latest update" not in html
    assert "(checkpoint)" in html
    assert "Git commit: abc123" in html


def test_latest_update_precedes_every_large_block():
    """The revision-2 fix: current state above documents, lists, and history."""
    task = make_task(
        done_when="- criterion",
        description="a description",
        subtasks=[subtask("vr-2", "Child", "open")],
        attachments=(attachment(primary=True),),
        primary_attachment=attachment(primary=True),
        comments=[
            comment(1, "[Checkpoint] Git commit", minute=1),
            comment(2, "Confirmed the hang reproduces.", minute=2),
        ],
    )
    html = render(task)
    order = re.findall(r'<section class="[^"]*" id="([a-z-]+)"', html)
    assert order == [
        "latest-update",
        "primary",
        "done-when",
        "description",
        "subtasks",
        "activity",
    ]
    assert "Confirmed the hang reproduces." in section(html, "latest-update")


def test_checkpoint_comments_are_demoted_not_dropped():
    task = make_task(
        comments=[
            comment(1, "Real analysis here.", minute=1),
            comment(2, "[Checkpoint] Git commit: deadbee", minute=2),
        ]
    )
    activity = section(render(task), "activity")
    assert 'class="comment cp"' in activity
    assert "(checkpoint)" in activity
    assert "Git commit: deadbee" in activity
    assert "[Checkpoint]" not in activity
    assert "Hide 1 checkpoint entry" in activity


def test_checkpoints_are_filtered_out_until_asked_for():
    """The filter starts on, because the noise is the majority of the section.

    pd-1213 carries 44 comments of which 38 are ``Completed task:`` bookkeeping.
    Defaulting the filter off meant the page opened on machine output and buried
    the six comments a person wrote.
    """
    task = make_task(
        comments=[comment(1, "Real analysis here.", minute=1)]
        + [comment(i, f"[Checkpoint] Completed task: ct-{i}", minute=i) for i in range(2, 8)]
    )
    activity = section(render(task), "activity")
    assert re.search(r'<input type="checkbox" class="cp-toggle" id="\w+" checked>', activity)
    assert "Hide 6 checkpoint entries" in activity
    # Filtered, never dropped: the history is still in the document.
    assert "Completed task: pd-7" in activity


def test_jump_to_latest_targets_the_newest_authored_comment():
    """A jump to a filtered-out checkpoint moves the page nowhere."""
    authored = comment(1, "The substantive one.", minute=1)
    task = make_task(
        comments=[authored, comment(2, "[Checkpoint] Git commit: deadbee", minute=2)]
    )
    activity = section(render(task), "activity")
    assert f'class="jump" href="#{authored.anchor}"' in activity


def test_comments_render_in_ascending_order_and_are_not_truncated():
    long_body = "x" * 4000
    task = make_task(
        comments=[
            comment(1, "first", minute=1),
            comment(2, long_body, minute=2),
            comment(3, "third", minute=3),
        ]
    )
    activity = section(render(task), "activity")
    assert activity.index("first") < activity.index("third")
    assert long_body in activity
    assert "…" not in activity.split("third")[0][-200:]


def test_zero_comments_says_no_activity_recorded():
    html = render(make_task())
    assert "No activity recorded" in html


def test_dates_carry_years():
    html = render(make_task(comments=[comment(1, "hello", minute=5)]))
    assert "Jul 20, 2026" in html
    assert not re.search(r">Jul 20<", html)


# ---------------------------------------------------------------------------
# Subtasks
# ---------------------------------------------------------------------------


def test_many_subtasks_group_completed_ones_into_details():
    children = [subtask(f"vr-{i}", f"Child {i}", "done") for i in range(2, 24)]
    children += [subtask(f"vr-{i}", f"Child {i}", "open") for i in range(24, 27)]
    assert len(children) > SUBTASK_GROUP_THRESHOLD
    html = section(render(make_task(subtasks=children)), "subtasks")

    assert "<details" in html
    summary_at = html.index("<summary>")
    assert "Completed (22)" in html
    # Completed rows are inside the disclosure, open ones above it.
    assert html.index("vr-24") < summary_at
    assert html.index("vr-2\"") > summary_at or html.index(">vr-2<") > summary_at


def test_a_fully_complete_parent_states_it_positively():
    """"0 of 7 subtasks open" states an achievement as an absence."""
    children = [subtask(f"vr-{i}", f"Child {i}", "done") for i in range(2, 9)]
    html = render(make_task(subtasks=children))
    assert "all 7 subtasks done" in html
    assert "0 of 7" not in html


def test_a_partly_complete_parent_still_counts_what_is_left():
    children = [subtask("vr-2", "a", "done"), subtask("vr-3", "b", "open")]
    assert "1 of 2 subtasks open" in render(make_task(subtasks=children))


def test_recursive_progress_says_it_counts_a_different_tree():
    """The rail recurses every descendant while the strip counts direct children.

    pd-389 shows "288/306 (94%)" beside "15 of 72 subtasks open". Both are
    right; unlabelled together they read as a contradiction.
    """
    children = [subtask("vr-2", "a", "done"), subtask("vr-3", "b", "open")]
    task = make_task(subtasks=children, progress_done=288, progress_total=306)
    rail = render(task)
    at = rail.index("<dt>Progress</dt>")
    row = rail[at : rail.index("</dd>", at)]
    assert "288/306" in row
    assert '<span class="qualifier">all levels</span>' in row


def test_progress_is_unqualified_when_the_trees_agree():
    children = [subtask("vr-2", "a", "done"), subtask("vr-3", "b", "open")]
    task = make_task(subtasks=children, progress_done=1, progress_total=2)
    assert "all levels" not in render(task)


def test_few_subtasks_stay_expanded():
    children = [subtask("vr-2", "Done child", "done"), subtask("vr-3", "Open child", "open")]
    html = section(render(make_task(subtasks=children)), "subtasks")
    assert "<details" not in html
    assert "Completed (1)" in html
    assert "vr-2" in html


def test_subtask_rollup_is_reported():
    children = [
        subtask("vr-2", "a", "done"),
        subtask("vr-3", "b", "open"),
        subtask("vr-4", "c", "in_progress"),
    ]
    html = render(make_task(subtasks=children))
    assert "2 open" in html and "1 done" in html
    assert "2 of 3 subtasks open" in html


# ---------------------------------------------------------------------------
# Status domain
# ---------------------------------------------------------------------------


def test_unrecognized_status_renders_raw_text_and_a_legible_indicator():
    html = render(make_task(status=normalize_status("quantum-flux")))
    assert "quantum-flux" in html
    assert "status-unknown" in html
    assert "Unrecognized" in html


def test_status_variants_share_one_indicator():
    a = render(make_task(status=normalize_status("in_progress")))
    b = render(make_task(status=normalize_status("in-progress")))
    assert 'class="pill status-in-progress"' in a
    assert 'class="pill status-in-progress"' in b


def test_status_is_conveyed_by_glyph_and_text_not_color_alone():
    html = render(make_task(status=normalize_status("blocked")))
    # Anchor the slice to the opening tag. Searching for the bare word finds
    # the ".pills" rule in the inlined stylesheet and slices the wrong element.
    start = html.index('<div class="pills">')
    pill = html[start : html.index("</div>", start)]
    assert "⊘" in pill
    assert "blocked</span>" in pill
    assert 'class="pill status-blocked"' in pill


def test_inferred_phase_is_labelled_metadata_not_a_pill():
    html = render(make_task(phase="defined"))
    assert "<dt>Inferred phase</dt><dd>Defined</dd>" in html
    assert 'class="pill">Defined' not in html
    assert "progress-bar" not in html


# ---------------------------------------------------------------------------
# Blockers and relations
# ---------------------------------------------------------------------------


def test_blockers_are_promoted_above_the_relations_section():
    blocker = LinkView(
        link_type="blocks",
        direction="inbound",
        other_id="vr-99",
        other_title="Pool lifetime",
        other_status=normalize_status("open"),
        created_at=NOW,
    )
    relates = LinkView(
        link_type="relates_to",
        direction="outbound",
        other_id="vr-50",
        other_title="Related work",
        other_status=normalize_status("open"),
        created_at=NOW,
    )
    html = render(make_task(inbound_links=(blocker,), outbound_links=(relates,)))
    assert html.index("blocked by") < html.index('id="relations"')
    relations = section(html, "relations")
    assert "vr-50" in relations
    assert "vr-99" not in relations


def test_inbound_links_are_navigable():
    inbound = LinkView(
        link_type="duplicates",
        direction="inbound",
        other_id="vr-7",
        other_title="Earlier report",
        other_status=normalize_status("done"),
        created_at=NOW,
    )
    relations = section(render(make_task(inbound_links=(inbound,))), "relations")
    assert 'href="/vr-7"' in relations
    assert "duplicated by" in relations


# ---------------------------------------------------------------------------
# Chrome and parent navigation
# ---------------------------------------------------------------------------


def test_parent_control_is_present_and_navigable_when_a_parent_exists():
    task = make_task(
        parent_id="vr-100",
        ancestors=(
            AncestorView("vr-90", "Root umbrella", PROJECT),
            AncestorView("vr-100", "Immediate parent", PROJECT),
        ),
    )
    bar = topbar(render(task))
    assert 'class="bar-btn parent-link" href="/vr-100"' in bar
    assert "Immediate parent" in bar
    # Only the immediate parent is titled; the full chain lives in contents.
    assert "Root umbrella" not in bar


def test_parent_control_is_absent_not_disabled_when_there_is_no_parent():
    bar = topbar(render(make_task()))
    assert "parent-link" not in bar
    assert "disabled" not in bar
    assert "vr-1" in bar


def test_parent_control_is_inert_when_the_parent_is_not_materialized():
    task = make_task(
        parent_id="vr-100",
        ancestors=(AncestorView("vr-100", "Immediate parent", PROJECT),),
    )
    bar = topbar(render(task, StaticResolver()))
    assert "parent-link" not in bar
    assert "vr-100" in bar


# ---------------------------------------------------------------------------
# Attachments
# ---------------------------------------------------------------------------


def test_primary_markdown_attachment_renders_inline():
    primary = attachment(filename="brief.md", size=42, primary=True)
    policy = ContentAttachmentPolicy(lambda a: b"# Heading\n\nBody text.")
    html = render(
        make_task(attachments=(primary,), primary_attachment=primary),
        attachments_policy=policy,
    )
    doc = section(html, "primary")
    assert "<h1>Heading</h1>" in doc
    assert "Body text." in doc
    assert 'class="chip">primary</span>' in doc


def test_html_attachment_is_never_rendered_inline():
    primary = attachment(filename="evil.html", mime=None, size=64, primary=True)
    policy = ContentAttachmentPolicy(lambda a: b"<html><script>alert(1)</script></html>")
    html = render(
        make_task(attachments=(primary,), primary_attachment=primary),
        attachments_policy=policy,
    )
    assert "<script>alert" not in html
    assert "alert(1)" not in html
    assert "Not displayed inline" in html
    assert "?download=1" in html


def test_primary_attachment_is_not_relisted_in_other_attachments():
    primary = attachment(hash="p" * 64, filename="brief.md", primary=True)
    other = attachment(hash="o" * 64, filename="notes.txt", mime="text/plain")
    html = render(
        make_task(attachments=(primary, other), primary_attachment=primary),
    )
    others = section(html, "attachments")
    assert "notes.txt" in others
    assert "brief.md" not in others


def test_a_long_attachment_list_collapses_like_a_long_subtask_list():
    """pd-82 carries 30 files; flat, the manifest outweighs the task."""
    files = [
        attachment(hash=f"{i:064d}", filename=f"agent-{i}.jsonl", mime="application/json")
        for i in range(ATTACHMENT_GROUP_THRESHOLD + 3)
    ]
    html = section(render(make_task(attachments=tuple(files))), "attachments")
    assert "<details" in html
    assert f"All {len(files)} files" in html
    assert "agent-0.jsonl" in html


def test_a_short_attachment_list_stays_open():
    files = [attachment(hash=f"{i:064d}", filename=f"note-{i}.md") for i in range(3)]
    html = section(render(make_task(attachments=tuple(files))), "attachments")
    assert "<details" not in html


def test_unreachable_attachments_say_where_the_bytes_are():
    """A static artifact carries no blob store, so every row is inert.

    Thirty filenames that silently do nothing read as a broken page rather than
    as a deliberate limit of the format.
    """
    files = (attachment(hash="c" * 64, filename="research.json", mime="application/json"),)
    html = section(
        render(make_task(attachments=files), links=StaticResolver(materialized=())),
        "attachments",
    )
    assert "bloon serve" in html
    assert "bloon attachment export" in html


def test_reachable_attachments_carry_no_such_note():
    files = (attachment(hash="c" * 64, filename="research.json", mime="application/json"),)
    html = section(render(make_task(attachments=files)), "attachments")
    assert "bloon serve" not in html


def test_long_attachment_filename_keeps_its_extension():
    """The stem is what gives way, and it gives way to the column, not to a constant.

    Shortening server-side shortened by the same amount at every viewport, so a
    name with room to spare on a desktop header still rendered elided. The
    extension now sits in its own span that is excluded from eliding, and the
    whole name stays addressable through ``title``.
    """
    name = "extremely-long-technical-briefing-document-name-v3-final.markdown"
    stem = "extremely-long-technical-briefing-document-name-v3-final"
    primary = attachment(filename=name, primary=True)
    doc = section(
        render(make_task(attachments=(primary,), primary_attachment=primary)), "primary"
    )
    assert f'<span class="fn-stem">{stem}</span>' in doc
    assert '<span class="fn-ext">.markdown</span>' in doc
    assert f'title="{name}"' in doc


def test_split_filename_isolates_the_extension():
    assert split_filename("brief.md") == ("brief", ".md")
    assert split_filename("no-extension") == ("no-extension", "")
    # A trailing dotted segment that is not plausibly an extension stays in the
    # stem, so a version-suffixed name does not lose most of itself to the tail.
    assert split_filename("archive.2026-07-24-snapshot") == (
        "archive.2026-07-24-snapshot",
        "",
    )


def test_middle_ellipsis_preserves_the_extension():
    assert middle_ellipsis("short.md", 40) == "short.md"
    shortened = middle_ellipsis("a-very-long-attachment-filename-indeed.md", 24)
    assert len(shortened) <= 24
    assert shortened.endswith(".md")
    assert "…" in shortened


# ---------------------------------------------------------------------------
# Empty states
# ---------------------------------------------------------------------------


def test_bare_task_renders_a_coherent_page_without_empty_scaffolding():
    html = render(make_task(status=normalize_status("done")))
    for absent in ("id=\"description\"", 'id="relations"', 'id="subtasks"', 'id="attachments"'):
        assert absent not in html
    assert "Tags" not in html
    assert "Refs" not in html
    assert "Due" not in html
    assert html.rstrip().endswith("</html>")


# ---------------------------------------------------------------------------
# Self-containment
# ---------------------------------------------------------------------------


def test_page_references_no_external_resource():
    task = make_task(
        done_when="- criterion",
        description="Some **description** text.",
        comments=[
            comment(1, "A comment with `code` and a table\n\n| a | b |\n|---|---|\n| 1 | 2 |")
        ],
        subtasks=[subtask("vr-2", "Child", "open")],
    )
    html = render(task)
    assert "http://" not in html
    assert "https://" not in html
    assert "@import" not in html
    assert "<link" not in html
    assert not re.search(r'(?:src|href)\s*=\s*"//', html)


def test_inline_asset_budget_is_under_20kb():
    # The message matters as much as the assertion. This number is not a
    # preference about page weight: it is what made "self-contained" mean
    # something, and it is why search is server-rendered rather than a palette
    # filtering 7,601 tasks in the page. Someone who hits this ceiling should
    # end up arguing with that reason, not quietly raising a constant until the
    # test passes again.
    assert asset_bytes() < 20 * 1024, (
        f"Inline CSS+JS is {asset_bytes()} bytes, over the 20,480-byte budget.\n"
        "That budget is load-bearing: it is what forced server-rendered search "
        "instead of an in-page palette over the whole corpus, and it is the "
        "reason a page is self-contained rather than merely small.\n"
        "Buy the space by removing something, or raise the number deliberately "
        "and record why the argument it won no longer applies."
    )
    assert asset_bytes() == len((PAGE_CSS + PAGE_JS + THEME_BOOT_JS).encode("utf-8"))


def test_tables_and_code_get_their_own_scroll_containers():
    body = "| header | header |\n|---|---|\n| a | b |\n\n```\n" + "x" * 300 + "\n```"
    html = section(render(make_task(comments=[comment(1, body)])), "activity")
    assert '<div class="table-wrap"><table>' in html
    assert "</table></div>" in html
    assert "<pre>" in html


# ---------------------------------------------------------------------------
# Stylesheet: mobile-first authoring
# ---------------------------------------------------------------------------


def split_css(css: str) -> tuple[str, dict[str, str]]:
    """Split a stylesheet into base rules and per-condition media blocks."""
    base: list[str] = []
    media: dict[str, str] = {}
    index = 0
    while True:
        found = css.find("@media", index)
        if found == -1:
            base.append(css[index:])
            break
        base.append(css[index:found])
        brace = css.index("{", found)
        condition = css[found + len("@media") : brace].strip()
        depth, position = 1, brace + 1
        while depth:
            if css[position] == "{":
                depth += 1
            elif css[position] == "}":
                depth -= 1
            position += 1
        media[condition] = media.get(condition, "") + css[brace + 1 : position - 1]
        index = position
    return "".join(base), media


BASE_CSS, MEDIA_CSS = split_css(PAGE_CSS)


def test_base_rules_produce_the_phone_layout():
    assert ".layout{display:block}" in BASE_CSS
    assert "grid-template-columns:minmax(0,1fr) 260px" not in BASE_CSS
    assert "260px" not in BASE_CSS


def test_wider_layouts_exist_only_inside_min_width_queries():
    rail = MEDIA_CSS["(min-width:900px)"]
    assert "grid-template-columns:minmax(0,1fr) 260px" in rail
    assert ".rail{grid-column:2" in rail
    assert "position:sticky" in rail
    for condition in MEDIA_CSS:
        assert "max-width" not in condition, condition
        assert condition.startswith("(min-width:") or condition in {
            "print",
            "(prefers-color-scheme:dark)",
            "(prefers-reduced-motion:reduce)",
        }


def test_no_global_overflow_mask():
    """A body-level mask would hide the defects a 320px check exists to find."""
    assert "overflow-x:hidden" not in PAGE_CSS
    assert "overflow:hidden" not in BASE_CSS.split(".clamp{")[0].split("body{")[1][:200]


def test_body_text_is_16px_on_every_viewport():
    assert "font:400 16px/1.58" in BASE_CSS
    for condition, block in MEDIA_CSS.items():
        if condition == "print":
            continue
        assert not re.search(r"\.prose\{[^}]*font-size:1[0-5]px", block)


def test_mobile_platform_requirements_are_present():
    assert "-webkit-text-size-adjust:100%" in BASE_CSS
    assert "touch-action:manipulation" in BASE_CSS
    assert "env(safe-area-inset" in BASE_CSS
    assert "100vh" not in PAGE_CSS
    assert "dvh" in PAGE_CSS
    assert "min-width:0" in BASE_CSS
    assert "overflow-wrap:anywhere" in BASE_CSS


def test_focus_ring_is_never_suppressed():
    assert "outline:2px solid var(--accent)" in BASE_CSS
    assert "outline:none" not in PAGE_CSS
    assert "outline:0" not in PAGE_CSS


def test_reduced_motion_disables_transitions():
    assert "transition:none!important" in MEDIA_CSS["(prefers-reduced-motion:reduce)"]


def test_theme_works_from_the_system_and_from_the_override():
    assert "--accent:#b8472a" in BASE_CSS
    assert "--accent:#f0845c" in MEDIA_CSS["(prefers-color-scheme:dark)"]
    assert ":root[data-theme=dark]" in BASE_CSS
    assert ":root:not([data-theme=light])" in PAGE_CSS


def test_collapse_and_filtering_work_without_javascript():
    assert ".clamp-toggle:checked~.clamp{max-height:none}" in BASE_CSS
    assert ".cp-toggle:checked~.timeline .cp{display:none}" in BASE_CSS
    assert ".contents:target{display:block}" in BASE_CSS


def test_meta_tags_and_landmarks():
    html = render(make_task(comments=[comment(1, "hi")]))
    assert (
        'name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"'
    ) in html
    assert 'name="color-scheme" content="light dark"' in html
    assert "<header" in html and "<main" in html and "<nav" in html
    assert "<article>" in html
    assert 'href="#main"' in html


def test_contents_navigation_is_plain_anchors():
    task = make_task(done_when="- one", comments=[comment(1, "hi")])
    html = render(task)
    contents = html[html.index('id="contents"') : html.index("</nav>", html.index('id="contents"'))]
    assert 'href="#done-when"' in contents
    assert 'href="#activity"' in contents
    assert "onclick" not in contents
    assert "<button" not in contents


# ---------------------------------------------------------------------------
# Resolvers
# ---------------------------------------------------------------------------


def test_static_resolver_renders_inert_markup_for_a_non_materialized_task():
    task = make_task(subtasks=[subtask("vr-2", "Materialized", "open"),
                              subtask("vr-3", "Not materialized", "open")])
    static = render(task, StaticResolver({"vr-2"}))
    served = render(task, ServedResolver())

    assert 'href="vr-2.html"' in static
    assert "vr-3.html" not in static
    assert 'class="row inert"' in static
    assert 'href="/vr-2"' in served and 'href="/vr-3"' in served


def test_static_resolver_has_no_search_and_no_attachment_routes():
    primary = attachment(primary=True)
    task = make_task(attachments=(primary,), primary_attachment=primary)
    document = render(task, StaticResolver())
    body = document.split("</head>", 1)[1].split("<script>", 1)[0]
    assert "/search" not in body
    assert "search-form" not in body
    assert "?download=1" not in body
    # No attachment route exists, so the header carries no actions at all.
    assert 'class="doc-actions"' not in body


def test_static_resolver_embeds_a_raster_image_as_a_data_uri():
    png = (
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 8 + b"IHDR" + b"\x00" * 32
    )
    image = attachment(filename="shot.png", mime="image/png", size=len(png), primary=True)
    task = make_task(attachments=(image,), primary_attachment=image)
    resolver = StaticResolver({"vr-1"}, image_loader=lambda a: png)
    html = render(
        task,
        resolver,
        attachments_policy=ContentAttachmentPolicy(lambda a: png),
    )
    assert 'src="data:image/png;base64,' in html
    assert 'alt="shot.png"' in html


def test_static_resolver_refuses_to_embed_a_mislabelled_svg():
    svg = b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"
    image = attachment(filename="shot.png", mime="image/png", size=len(svg), primary=True)
    resolver = StaticResolver({"vr-1"}, image_loader=lambda a: svg)
    assert resolver.image_src(image) is None


def test_served_resolver_routes():
    resolver = ServedResolver()
    assert resolver.task_href("bl-152") == "/bl-152"
    assert resolver.attachment_href("abc") == "/a/abc"
    assert resolver.attachment_href("abc", download=True) == "/a/abc?download=1"
    assert resolver.search_href() == "/search"
    assert resolver.search_href("pool lifetime") == "/search?q=pool%20lifetime"


def test_metadata_policy_never_loads_content():
    policy = MetadataAttachmentPolicy()
    resolved = policy.resolve(attachment(filename="brief.md", size=10))
    assert resolved.text is None
    assert resolved.has_body is False


# ---------------------------------------------------------------------------
# Index, search, and not-found
# ---------------------------------------------------------------------------


def test_index_page_has_focus_recent_and_a_search_form():
    rows = [
        IndexRow("vr-1", "First", normalize_status("open"), PROJECT, NOW),
        IndexRow("vr-2", "Second", normalize_status("done"), PROJECT, NOW),
    ]
    html = render_index_page(ServedResolver(), focus=rows[0], recent=rows)
    assert 'id="focus"' in html
    assert 'id="recent"' in html
    assert 'action="/search"' in html
    assert 'href="/vr-2"' in html
    # The four-column dashboard is cut.
    assert "Queue" not in html and "Ready" not in html


def test_index_page_renders_search_results():
    rows = [IndexRow("vr-5", "Match", normalize_status("open"))]
    html = render_index_page(ServedResolver(), results=rows, query="pool")
    assert "Results for pool" in html
    assert 'href="/vr-5"' in html


def test_not_found_page_is_readable():
    html = render_not_found("vr-999", ServedResolver())
    assert "Not found" in html
    assert "vr-999" in html
    assert html.rstrip().endswith("</html>")


# ---------------------------------------------------------------------------
# End to end, over a real (temporary) database
# ---------------------------------------------------------------------------


def _extract_task_id(output: str) -> str:
    for line in output.splitlines():
        if "Created" in line:
            return line.split()[1].rstrip(":")
    return output.split()[1].rstrip(":")


def test_renders_a_task_assembled_from_a_real_database():
    """The mandated isolation pattern: a temp dir plus BLOON_DB_PATH."""
    from bloon.view.payload import load_task_view

    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        result = runner.invoke(
            main,
            ["add", "Parent task", "-p", PROJECT, "--prefix", PREFIX, "--done-when", "- Ship it"],
        )
        assert result.exit_code == 0, result.output
        parent_id = _extract_task_id(result.output)

        result = runner.invoke(
            main, ["add", "Child task", "-p", PROJECT, "--parent", parent_id]
        )
        assert result.exit_code == 0, result.output
        child_id = _extract_task_id(result.output)

        result = runner.invoke(main, ["comment", parent_id, "A real comment about vr-1."])
        assert result.exit_code == 0, result.output

        task = load_task_view(parent_id, db_path)
        assert task is not None
        html = render_task_page(task, ServedResolver())

    assert f">{parent_id}</button>" in html
    assert "Parent task" in html
    assert child_id in html
    assert "A real comment about" in html
    assert "Ship it" in html
    assert "http://" not in html and "https://" not in html


def test_a_static_page_does_not_offer_to_reload_itself():
    """Re-reading a file returns the same bytes it already showed."""
    html = render(make_task(), links=StaticResolver(materialized=("vr-1",)))
    assert ">reload</a>" not in html
    assert "bloon view vr-1" in html


def test_a_served_page_can_offer_to_reload():
    html = render(make_task(), links=ServedResolver())
    assert ">reload</a>" in html


def test_a_page_carries_its_snapshot_time_and_a_hidden_staleness_banner():
    """A link pasted into a transcript gets clicked hours later.

    Age is only knowable at read time, so the page ships the banner hidden with
    the timestamp it was rendered at, and the script reveals it when the gap is
    wide enough to matter.
    """
    html = render(make_task(), links=StaticResolver(materialized=("vr-1",)))

    stamp = re.search(r'data-snapshot-ms="(\d+)"', html)
    assert stamp, "the page must carry the moment it was rendered, as an integer"
    # An ISO string would hand the contract to Date.parse: a naive isoformat()
    # has no offset and six fractional digits, which is outside the format
    # ECMAScript defines, reads as local time on new engines and UTC on old
    # ones, and is an hour wrong across a DST boundary. Each failure is silent,
    # because NaN >= 15 is false and the banner just never appears.
    assert int(stamp.group(1)) == int(NOW.astimezone().timestamp() * 1000)
    assert "Date.parse" not in PAGE_JS

    assert '<div class="stale" id="stale" role="status" hidden>' in html
    assert 'class="stale-age"' in html


def test_the_refresh_command_is_click_to_copy_not_a_dead_string():
    """A file cannot regenerate itself, so copying the command is the honest
    substitute for a refresh button."""
    html = render(make_task(), links=StaticResolver(materialized=("vr-1",)))

    # The page's delegated handler fires on any ancestor carrying [data-copy],
    # so what matters is that the attribute holds the command verbatim and that
    # both places offering a refresh carry it: the banner and the footer.
    assert html.count('data-copy="bloon view vr-1"') == 2
    assert 'data-copied="Copied the refresh command"' in html
    # A real button, so it is focusable and works from the keyboard. A styled
    # <code> looked the same to a mouse and was inert to everything else.
    assert '<button type="button" class="cmd-copy"' in html
    assert "<code data-copy" not in html

    # A served page can genuinely reload, so its footer links instead of
    # offering a command. The banner keeps its copyable command for the case
    # where the page is restored from history rather than refetched, but the
    # two surfaces must not both claim to be the way to refresh.
    served = render(make_task(), links=ServedResolver())
    start = served.index('<footer class="foot">')
    foot = served[start : served.index("</footer>", start)]
    assert ">reload</a>" in foot
    assert "data-copy" not in foot
    # The banner keeps its copyable command either way, since a page restored
    # from history is stale even when it was served.
    assert served.count('data-copy="bloon view vr-1"') == 1


# --------------------------------------------------------------------------
# Content-Security-Policy on the static artifact
# --------------------------------------------------------------------------


def test_static_document_carries_a_csp_meta_tag() -> None:
    """A file:// page has no response headers, so the CSP rides in a <meta>."""
    from bloon.view.safety import CONTENT_SECURITY_POLICY, escape_html

    html = render(make_task())
    assert 'http-equiv="Content-Security-Policy"' in html
    assert escape_html(CONTENT_SECURITY_POLICY) in html
    assert "'unsafe-inline'" not in html.split("</head>", 1)[0]


def test_static_csp_meta_precedes_the_first_inline_script() -> None:
    """A meta CSP governs only what follows it, so it must come first."""
    html = render(make_task())
    csp_at = html.index("Content-Security-Policy")
    script_at = html.index("<script>")
    assert csp_at < script_at


def test_static_csp_admits_both_inline_scripts_by_hash() -> None:
    from bloon.view.assets import PAGE_JS, THEME_BOOT_JS
    from bloon.view.safety import csp_source_hash, escape_html

    html = render(make_task())
    for source in (THEME_BOOT_JS, PAGE_JS):
        assert escape_html(csp_source_hash(source)) in html
