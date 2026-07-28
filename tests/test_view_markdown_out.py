"""Tests for :mod:`bloon.view.markdown_out`.

The serializer is pure: it consumes a :class:`TaskViewModel` and an optional
attachment loader, so these tests build payloads directly rather than through
the database. The autouse fixture still redirects ``BLOON_DB_PATH`` at a temp
file, so nothing here can reach the real database even by accident.
"""

from datetime import datetime

import pytest

from bloon.view.markdown_out import (
    NO_ACTIVITY_NOTE,
    NO_CRITERIA_NOTE,
    SECTION_ORDER,
    build_sections,
    render_body,
    render_task_markdown,
)
from bloon.view.model import (
    AncestorView,
    AttachmentView,
    CommentView,
    LinkView,
    RefView,
    SubtaskView,
    TaskViewModel,
    is_checkpoint_body,
    rollup_from_statuses,
)
from bloon.view.status import normalize_priority, normalize_status

PNG_MAGIC = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


@pytest.fixture(autouse=True)
def _never_touch_the_real_database(tmp_path, monkeypatch):
    """Belt and braces: nothing in this module can reach the user's DB."""
    monkeypatch.setenv("BLOON_DB_PATH", str(tmp_path / "guard.db"))


def _task(**overrides) -> TaskViewModel:
    fields = {
        "id": "md-1",
        "title": "Async cancellation hangs the pool",
        "project": "mdproj",
        "status": normalize_status("open"),
        "priority": normalize_priority(1),
        "created_at": datetime(2026, 7, 18, 16, 40),
        "updated_at": datetime(2026, 7, 20, 9, 12),
        "snapshot_at": datetime(2026, 7, 21, 10, 5),
    }
    fields.update(overrides)
    if fields.get("subtasks") and "rollup" not in overrides:
        fields["rollup"] = rollup_from_statuses([s.status for s in fields["subtasks"]])
    return TaskViewModel(**fields)


def _comment(comment_id: int, body: str, when: datetime) -> CommentView:
    return CommentView(
        id=comment_id,
        task_id="md-1",
        body=body,
        created_at=when,
        created_at_raw=when.isoformat(),
        is_checkpoint=is_checkpoint_body(body),
    )


def _attachment(
    filename: str,
    *,
    mime: str | None = None,
    size: int = 64,
    label: str | None = None,
    file_hash: str = "0123456789abcdef" * 4,
) -> AttachmentView:
    return AttachmentView(
        hash=file_hash,
        filename=filename,
        label=label,
        mime_type=mime,
        size=size,
        size_display=f"{size}B",
        added_at=datetime(2026, 7, 19, 8, 0),
        storage="db",
        status="present",
        is_primary=label == "primary",
    )


def _subtask(task_id: str, title: str, status: str) -> SubtaskView:
    return SubtaskView(
        id=task_id,
        title=title,
        status=normalize_status(status),
        priority=normalize_priority(2),
    )


def _section_keys(tv: TaskViewModel, **kwargs) -> list[str]:
    return [section.key for section in build_sections(tv, **kwargs)]


def _section(tv: TaskViewModel, key: str, **kwargs):
    for section in build_sections(tv, **kwargs):
        if section.key == key:
            return section
    raise AssertionError(f"section {key!r} not present")


# ---------------------------------------------------------------------------
# Identity and state
# ---------------------------------------------------------------------------


def test_document_carries_identity_state_and_dates():
    document = render_task_markdown(_task())

    assert document.startswith("# md-1: Async cancellation hangs the pool\n")
    assert "- **Status:** ○ open" in document
    assert "- **Priority:** P1" in document
    assert "- **Project:** mdproj" in document
    assert "- **Created:** Jul 18, 2026" in document
    assert "- **Updated:** Jul 20, 2026" in document


def test_every_rendered_date_carries_a_year():
    document = render_task_markdown(
        _task(
            due=datetime(2026, 8, 1),
            completed_at=datetime(2026, 7, 20, 11, 0),
            comments=(_comment(1, "A note", datetime(2026, 7, 19, 9, 12)),),
            latest_update=_comment(1, "A note", datetime(2026, 7, 19, 9, 12)),
        )
    )

    for stamp in ("Jul 18, 2026", "Jul 20, 2026", "Aug 1, 2026", "Jul 19, 2026 09:12"):
        assert stamp in document
    # A bare "Jul 18" with no year would be ambiguous across a multi-year corpus.
    assert "Jul 18," in document
    assert "Jul 18 " not in document


def test_unrecognized_status_shows_the_raw_value_and_a_legible_label():
    document = render_task_markdown(_task(status=normalize_status("half-baked")))

    assert "half-baked" in document
    assert "(Unrecognized)" in document


def test_absent_optional_metadata_leaves_no_empty_rows():
    document = render_task_markdown(_task())

    for label in ("Due:", "Owner:", "Tags:", "Parent:", "Refs:", "Blocked by:"):
        assert label not in document


def test_optional_metadata_appears_when_present():
    document = render_task_markdown(
        _task(
            owner="alex",
            tags=("behavioral", "wb3"),
            ancestors=(
                AncestorView(id="md-0", title="Umbrella"),
                AncestorView(id="md-9", title="Parent task"),
            ),
            refs=(
                RefView(
                    ref_type="github", ref_value="o/r#12", label="Upstream", description=None
                ),
            ),
        )
    )

    assert "- **Owner:** alex" in document
    assert "- **Tags:** behavioral, wb3" in document
    assert "- **Parent:** md-9 (Parent task)" in document
    assert "- **Path:** md-0 > md-9" in document
    assert "- **Refs:** Upstream (github:o/r#12)" in document


# ---------------------------------------------------------------------------
# Empty states
# ---------------------------------------------------------------------------


def test_bare_task_renders_coherently():
    """No comments, attachments, subtasks or description is still a document."""
    document = render_task_markdown(_task())

    assert "# md-1:" in document
    assert "- **Status:** ○ open" in document
    assert NO_CRITERIA_NOTE in document
    assert NO_ACTIVITY_NOTE in document
    assert _section_keys(_task()) == ["identity", "done-when", "activity"]


def test_open_task_without_criteria_says_so():
    document = render_task_markdown(_task(status=normalize_status("in_progress")))

    assert "## Done when" in document
    assert NO_CRITERIA_NOTE in document


def test_completed_task_without_criteria_stays_silent():
    document = render_task_markdown(_task(status=normalize_status("done")))

    assert "## Done when" not in document
    assert NO_CRITERIA_NOTE not in document


def test_dropped_task_without_criteria_stays_silent():
    assert "done-when" not in _section_keys(_task(status=normalize_status("wontfix")))


def test_task_with_no_comments_says_no_activity_recorded():
    document = render_task_markdown(_task())

    assert "## Activity" in document
    assert NO_ACTIVITY_NOTE in document


# ---------------------------------------------------------------------------
# done_when and description
# ---------------------------------------------------------------------------


def test_single_line_done_when_renders_as_prose_not_a_malformed_list():
    document = render_task_markdown(_task(done_when="The pool stays usable after cancellation."))

    assert "The pool stays usable after cancellation." in document
    assert "- The pool stays usable" not in document


def test_done_when_frontmatter_is_fenced_rather_than_left_as_a_rule():
    tv = _task(done_when="---\nmode: behavioral\n---\n\n- One criterion")
    body = _section(tv, "done-when").body

    assert body.startswith("```yaml\nmode: behavioral\n```")
    assert "- One criterion" in body


def test_render_body_leaves_ordinary_markdown_untouched():
    assert render_body("- a\n- b") == "- a\n- b"
    assert render_body("---\nunterminated") == "---\nunterminated"


def test_description_is_omitted_when_empty_and_present_when_set():
    assert "description" not in _section_keys(_task(description="   "))
    assert "description" in _section_keys(_task(description="Some prose."))


# ---------------------------------------------------------------------------
# Latest update and activity
# ---------------------------------------------------------------------------


def test_latest_update_precedes_criteria_description_and_activity():
    latest = _comment(3, "Confirmed the hang reproduces.", datetime(2026, 7, 20, 9, 12))
    keys = _section_keys(
        _task(
            done_when="- One",
            description="Prose",
            comments=(latest,),
            latest_update=latest,
        )
    )

    assert keys.index("latest-update") < keys.index("done-when")
    assert keys.index("latest-update") < keys.index("description")
    assert keys.index("latest-update") < keys.index("activity")


def test_latest_update_carries_its_timestamp():
    latest = _comment(3, "Confirmed the hang reproduces.", datetime(2026, 7, 20, 9, 12))
    section = _section(_task(comments=(latest,), latest_update=latest), "latest-update")

    assert section.title == "Latest update (Jul 20, 2026 09:12)"
    assert section.body == "Confirmed the hang reproduces."


def test_all_checkpoint_comments_still_render_and_are_marked():
    comments = (
        _comment(1, "[Checkpoint] Git commit: abc123", datetime(2026, 7, 19, 9, 0)),
        _comment(2, "[Checkpoint] Completed task: md-2", datetime(2026, 7, 19, 10, 0)),
    )
    tv = _task(comments=comments, latest_update=None)
    document = render_task_markdown(tv)

    # Present, marked, and not mistaken for an update.
    assert "[Checkpoint] Git commit: abc123" in document
    assert "[Checkpoint] Completed task: md-2" in document
    assert document.count("(checkpoint)") == 2
    assert "latest-update" not in _section_keys(tv)
    assert "## Activity (2 comments, 2 checkpoints)" in document


def test_comments_appear_in_order_and_are_not_truncated():
    long_body = "x" * 9000
    comments = (
        _comment(1, "first", datetime(2026, 7, 18, 9, 0)),
        _comment(2, long_body, datetime(2026, 7, 19, 9, 0)),
        _comment(3, "[Checkpoint] Git commit", datetime(2026, 7, 20, 9, 0)),
    )
    tv = _task(comments=comments, latest_update=comments[1])
    activity = _section(tv, "activity").body

    assert long_body in activity
    assert activity.index("first") < activity.index(long_body) < activity.index("Git commit")
    assert "..." not in activity
    assert long_body in render_task_markdown(tv)


def test_activity_heading_counts_comments_and_checkpoints():
    comments = (
        _comment(1, "authored", datetime(2026, 7, 18, 9, 0)),
        _comment(2, "[Checkpoint] Git commit", datetime(2026, 7, 19, 9, 0)),
    )
    section = _section(_task(comments=comments, latest_update=comments[0]), "activity")

    assert section.title == "Activity (2 comments, 1 checkpoint)"


# ---------------------------------------------------------------------------
# Attachments
# ---------------------------------------------------------------------------


def test_primary_markdown_attachment_is_inlined_without_an_export_step():
    attachment = _attachment("brief.md", mime="text/markdown", size=42, label="primary")
    tv = _task(attachments=(attachment,), primary_attachment=attachment)
    document = render_task_markdown(tv, load_content=lambda a: b"# Brief\n\nThe whole story.")

    assert "## Primary attachment: brief.md" in document
    assert "`brief.md` · 42B · text/markdown · `0123456789ab`" in document
    assert "The whole story." in document
    assert "bloon attachment export" not in document


def test_primary_json_attachment_is_fenced():
    attachment = _attachment("data.json", mime="application/json", size=20, label="primary")
    tv = _task(attachments=(attachment,), primary_attachment=attachment)
    document = render_task_markdown(tv, load_content=lambda a: b'{"a": 1}')

    assert '```json\n{"a": 1}\n```' in document


def test_content_containing_a_fence_gets_a_wider_fence():
    attachment = _attachment("notes.txt", mime="text/plain", size=30, label="primary")
    tv = _task(attachments=(attachment,), primary_attachment=attachment)
    document = render_task_markdown(tv, load_content=lambda a: b"```\ncode\n```")

    assert "````\n```\ncode\n```\n````" in document


def test_html_primary_attachment_is_never_inlined():
    attachment = _attachment("report.html", mime="text/html", size=30, label="primary")
    tv = _task(attachments=(attachment,), primary_attachment=attachment)
    document = render_task_markdown(tv, load_content=lambda a: b"<script>alert(1)</script>")

    assert "<script>" not in document
    assert "_Download only: active content type (text/html)._" in document
    assert "bloon attachment export 0123456789ab <dest>" in document


def test_binary_primary_attachment_is_listed_with_a_download_note():
    attachment = _attachment("archive.bin", mime=None, size=30, label="primary")
    tv = _task(attachments=(attachment,), primary_attachment=attachment)
    document = render_task_markdown(tv, load_content=lambda a: b"\x00\x01\x02binary")

    assert "## Primary attachment: archive.bin" in document
    assert "_Download only:" in document
    assert "bloon attachment export" in document


def test_image_primary_attachment_is_listed_not_rendered():
    attachment = _attachment("shot.png", mime="image/png", size=40, label="primary")
    tv = _task(attachments=(attachment,), primary_attachment=attachment)
    document = render_task_markdown(tv, load_content=lambda a: PNG_MAGIC)

    assert "_Not renderable as text (image/png)._" in document
    assert "bloon attachment export" in document


def test_primary_attachment_without_a_loader_reports_unavailable_content():
    attachment = _attachment("brief.md", mime="text/markdown", size=42, label="primary")
    tv = _task(attachments=(attachment,), primary_attachment=attachment)
    document = render_task_markdown(tv)

    assert "## Primary attachment: brief.md" in document
    assert "_Attachment content is unavailable._" in document


def test_other_attachments_are_listed_and_the_primary_is_not_repeated():
    primary = _attachment("brief.md", mime="text/markdown", size=42, label="primary")
    other = _attachment(
        "log.txt", mime="text/plain", size=9, label="notes", file_hash="f" * 64
    )
    tv = _task(attachments=(primary, other), primary_attachment=primary)
    document = render_task_markdown(tv, load_content=lambda a: b"content")

    assert "## Other attachments" in document
    assert "- `log.txt` · 9B · text/plain · `ffffffffffff` · label: notes" in document
    assert document.count("`brief.md` · 42B") == 1


def test_attachments_section_is_absent_when_only_a_primary_exists():
    primary = _attachment("brief.md", mime="text/markdown", size=42, label="primary")
    tv = _task(attachments=(primary,), primary_attachment=primary)

    assert "attachments" not in _section_keys(tv, load_content=lambda a: b"content")


# ---------------------------------------------------------------------------
# Relations and subtasks
# ---------------------------------------------------------------------------


def test_blockers_are_promoted_into_identity_and_not_repeated_in_relations():
    blocker = LinkView(
        link_type="blocks",
        direction="inbound",
        other_id="md-7",
        other_title="The blocker",
        other_status=normalize_status("open"),
        created_at=None,
    )
    relates = LinkView(
        link_type="relates_to",
        direction="outbound",
        other_id="md-8",
        other_title="Related work",
        other_status=normalize_status("done"),
        created_at=None,
    )
    tv = _task(
        inbound_links=(blocker,),
        outbound_links=(relates,),
        blocked_by_note="waiting on md-7",
    )
    document = render_task_markdown(tv)

    assert "- **Blocked by:** md-7 (The blocker)" in document
    assert "- **Blocked note:** waiting on md-7" in document
    relations = _section(tv, "relations").body
    assert "md-8" in relations
    assert "md-7" not in relations


def test_relations_section_is_absent_without_relations():
    assert "relations" not in _section_keys(_task())


def test_subtasks_group_completed_children_under_a_count():
    subtasks = (
        _subtask("md-2", "Open child", "open"),
        _subtask("md-3", "Working child", "in_progress"),
        _subtask("md-4", "Finished child", "done"),
        _subtask("md-5", "Also finished", "closed"),
    )
    section = _section(_task(subtasks=subtasks), "subtasks")

    assert section.title == "Subtasks (1 open · 1 in progress · 2 done)"
    assert "**Completed (2)**" in section.body
    assert section.body.index("Open child") < section.body.index("**Completed (2)**")
    assert section.body.index("**Completed (2)**") < section.body.index("Finished child")
    assert "- ○ md-2 (Open child) · open" in section.body


# ---------------------------------------------------------------------------
# Document shape
# ---------------------------------------------------------------------------


def test_section_order_follows_the_design():
    primary = _attachment("brief.md", mime="text/markdown", size=10, label="primary")
    other = _attachment("log.txt", mime="text/plain", size=9, file_hash="e" * 64)
    latest = _comment(1, "An update", datetime(2026, 7, 20, 9, 12))
    tv = _task(
        done_when="- One",
        description="Prose",
        comments=(latest,),
        latest_update=latest,
        attachments=(primary, other),
        primary_attachment=primary,
        subtasks=(_subtask("md-2", "Child", "open"),),
        outbound_links=(
            LinkView(
                link_type="blocks",
                direction="outbound",
                other_id="md-9",
                other_title="Downstream",
                other_status=normalize_status("open"),
                created_at=None,
            ),
        ),
    )

    keys = _section_keys(tv, load_content=lambda a: b"content")
    assert keys == list(SECTION_ORDER)


def test_document_is_plain_markdown_with_no_control_sequences():
    latest = _comment(1, "An update", datetime(2026, 7, 20, 9, 12))
    document = render_task_markdown(
        _task(done_when="- One", comments=(latest,), latest_update=latest)
    )

    assert "\x1b" not in document
    assert document.endswith("\n")
    assert "_Read Jul 21, 2026 10:05._" in document
