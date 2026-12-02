"""Serialize a whole task to one markdown document.

This backs ``bloon read --markdown`` and the ``/<id>.md`` route. Its purpose is
narrow and load-bearing: the primary consumer of task context is an agent
session, so pasting an entire task (identity, contract, brief, activity) into a
conversation has to be one action rather than four commands and a content hash.

Three rules shape the output.

**Vertical order answers the reader's questions.** Identity and state, then the
latest substantive update, the primary attachment, the acceptance contract, the
description, relations, subtasks, other attachments, and finally the full
activity log. Current state first, history last.

**Absence is sometimes information.** Empty optional sections are omitted, with
two deliberate exceptions: an open task with no ``done_when`` says so, and a
task with no comments says so. Silently omitting everything makes an
underdefined task look complete.

**Nothing is truncated and nothing is dropped.** Checkpoint comments are marked,
never removed; the document is the whole task or it is not worth pasting.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from bloon.view.model import (
    AttachmentView,
    CommentView,
    LinkView,
    RefView,
    SubtaskView,
    TaskViewModel,
    format_day,
    format_stamp,
)
from bloon.view.safety import (
    DEFAULT_INLINE_SIZE_LIMIT,
    AttachmentDisposition,
    Disposition,
    classify_attachment,
)

#: Loads an attachment's bytes. The caller owns database access, so this module
#: stays pure and can be exercised without a database.
AttachmentLoader = Callable[[AttachmentView], bytes | None]

#: Leading bytes handed to the classifier. Enough for magic numbers, a doctype,
#: and a JSON opening, without materializing a second copy of a large blob.
SNIFF_BYTES = 4096

#: Dispositions that can be shown as text in a document made of text. An image
#: is an inline disposition in HTML and is still not renderable here.
TEXT_DISPOSITIONS: frozenset[Disposition] = frozenset(
    {Disposition.INLINE_MARKDOWN, Disposition.INLINE_TEXT, Disposition.INLINE_JSON}
)

NO_CRITERIA_NOTE = "_No acceptance criteria recorded._"
NO_ACTIVITY_NOTE = "_No activity recorded._"

#: Section keys in vertical order, so a renderer can assert on order without
#: matching heading text.
SECTION_ORDER: tuple[str, ...] = (
    "identity",
    "latest-update",
    "primary-attachment",
    "done-when",
    "description",
    "relations",
    "subtasks",
    "attachments",
    "activity",
)


@dataclass(frozen=True, slots=True)
class Section:
    """One block of the document.

    ``key`` is stable and machine-facing; ``title`` is the rendered heading and
    carries counts. The identity block has no heading because it sits directly
    under the document title.
    """

    key: str
    title: str | None
    body: str


@dataclass(frozen=True, slots=True)
class PrimaryAttachment:
    """The rendered primary, plus what a caller needs to report it as data.

    ``text`` is None, with a ``reason``, when the content is not inlined.
    """

    section: Section
    text: str | None
    available: bool
    reason: str | None


# ---------------------------------------------------------------------------
# Small formatting helpers
# ---------------------------------------------------------------------------


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _collapse(text: str) -> str:
    """Flatten a multi-line value so it cannot break a bullet list."""
    return " ".join(text.split())


def _fence(text: str, language: str = "") -> str:
    """Fence text, widening the fence past any backtick run inside it."""
    longest = 0
    run = 0
    for char in text:
        run = run + 1 if char == "`" else 0
        longest = max(longest, run)
    ticks = "`" * max(3, longest + 1)
    return f"{ticks}{language}\n{text.rstrip()}\n{ticks}"


def render_body(text: str) -> str:
    """Prepare stored markdown for inclusion in the document.

    Leading YAML frontmatter is fenced rather than left bare. Bare frontmatter
    renders as a horizontal rule followed by stray key-value text in every
    markdown renderer, including ``rich``; fencing keeps every byte and renders
    correctly. Attachment briefs and a measured 15 ``done_when`` values carry
    frontmatter, so this is not hypothetical.
    """
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized.startswith("---\n"):
        return normalized

    lines = normalized.split("\n")
    for index in range(1, len(lines)):
        if lines[index].rstrip() in ("---", "..."):
            frontmatter = "\n".join(lines[1:index]).strip()
            remainder = "\n".join(lines[index + 1 :]).strip()
            if not frontmatter:
                return normalized
            fenced = _fence(frontmatter, "yaml")
            return f"{fenced}\n\n{remainder}" if remainder else fenced
    return normalized


def task_ref(task_id: str, title: str | None = None) -> str:
    """A bare ID followed by its title.

    The ID is left bare rather than wrapped in a code span: more than half of
    all comment bodies already carry bare IDs, and the reading surfaces linkify
    that form. Wrapping it would opt this document out of its own convention.
    """
    return f"{task_id} ({title})" if title else task_id


def status_text(status) -> str:
    """Glyph plus the raw stored status.

    The raw string is always what is shown. The bucket label is appended only
    when the status is unrecognized, where the raw value alone explains nothing.
    """
    text = f"{status.glyph} {status.text}"
    if not status.is_known:
        text = f"{text} ({status.label})"
    return text


def priority_text(priority) -> str:
    if priority.is_known:
        return priority.label
    return f"{priority.label} (stored: {priority.raw})"


def ref_text(ref: RefView) -> str:
    target = f"{ref.ref_type}:{ref.ref_value}"
    return f"{ref.label} ({target})" if ref.label else target


def comment_label(comment: CommentView) -> str:
    """Timestamp, with checkpoints marked rather than hidden."""
    stamp = format_stamp(comment.created_at) or "unknown time"
    return f"{stamp} (checkpoint)" if comment.is_checkpoint else stamp


def rollup_summary(tv: TaskViewModel) -> str:
    """``2 open · 1 in progress · 6 done`` over direct children."""
    rollup = tv.rollup
    parts = [
        (rollup.open, "open"),
        (rollup.in_progress, "in progress"),
        (rollup.blocked, "blocked"),
        (rollup.done, "done"),
        (rollup.dropped, "dropped"),
        (rollup.unknown, "unrecognized"),
    ]
    return " · ".join(f"{count} {label}" for count, label in parts if count)


def _subtask_line(subtask: SubtaskView) -> str:
    return f"- {subtask.status.glyph} {task_ref(subtask.id, subtask.title)} · {subtask.status.text}"


def _link_line(link: LinkView) -> str:
    line = f"- **{link.label}** {task_ref(link.other_id, link.other_title)}"
    if link.other_status:
        line = f"{line} · {link.other_status.text}"
    return line


def _attachment_line(attachment: AttachmentView, disposition: AttachmentDisposition) -> str:
    parts = [
        f"`{attachment.display_name}`",
        attachment.size_display,
        disposition.label,
        f"`{attachment.short_hash}`",
    ]
    if attachment.label and not attachment.is_primary:
        parts.append(f"label: {attachment.label}")
    return " · ".join(part for part in parts if part)


def _export_hint(attachment: AttachmentView) -> str:
    return f"Export it with `bloon attachment export {attachment.short_hash} <dest>`."


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------


def build_metadata_lines(tv: TaskViewModel, *, include_claim: bool = True) -> list[str]:
    """The identity and state block, as a bullet list.

    Status, priority, project, phase, created and updated are always present.
    Everything else appears only when it has a value; there is never a
    ``Due: -`` row. Blockers live here rather than in the relations section,
    because a blocked task's most important fact is what is blocking it.
    """
    rows: list[tuple[str, str]] = [
        ("Status", status_text(tv.status)),
        ("Priority", priority_text(tv.priority)),
        ("Project", tv.project),
        ("Phase", f"{tv.phase} (inferred)"),
        ("Created", tv.created_display or "unknown"),
        ("Updated", tv.updated_display or "unknown"),
    ]

    optional: list[tuple[str, str]] = [
        ("Started", format_day(tv.started_at)),
        ("Completed", format_day(tv.completed_at)),
        ("Due", format_day(tv.due)),
        ("Deferred until", format_day(tv.defer)),
        ("Claimed machine", tv.claimed_machine or ""),
        ("Claimed session", tv.claimed_session or ""),
        ("Claimed agent", tv.claimed_agent or ""),
        ("Claimed at", format_stamp(tv.claimed_at)),
        ("Owner", tv.owner or ""),
        ("Tags", ", ".join(tv.tags)),
    ]
    if not include_claim:
        optional = [pair for pair in optional if not pair[0].startswith("Claimed ")]
    rows.extend((label, value) for label, value in optional if value)

    if tv.parent:
        rows.append(("Parent", task_ref(tv.parent.id, tv.parent.title)))
    if tv.depth > 1:
        rows.append(("Path", " > ".join(ancestor.id for ancestor in tv.ancestors)))
    if tv.blockers:
        rows.append(
            (
                "Blocked by",
                ", ".join(task_ref(link.other_id, link.other_title) for link in tv.blockers),
            )
        )
    if tv.blocked_by_note:
        rows.append(("Blocked note", _collapse(tv.blocked_by_note)))
    if tv.refs:
        rows.append(("Refs", ", ".join(ref_text(ref) for ref in tv.refs)))
    if tv.redirected_from:
        rows.append(("Redirected from", tv.redirected_from))

    return [f"- **{label}:** {value}" for label, value in rows]


def render_primary_attachment(
    attachment: AttachmentView | None,
    load_content: AttachmentLoader | None,
    inline_size_limit: int = DEFAULT_INLINE_SIZE_LIMIT,
) -> PrimaryAttachment | None:
    """The designated canonical document, rendered inline when it is text.

    Inlining is what removes the export step this whole surface exists to
    remove. It happens only when :func:`classify_attachment` says the content is
    safe to show *and* the disposition is one a text document can carry; an
    image is inline in HTML and is still a listing here.
    """
    if attachment is None:
        return None

    content = load_content(attachment) if load_content else None
    head = content[:SNIFF_BYTES] if content else b""
    disposition = classify_attachment(
        attachment.filename,
        attachment.mime_type,
        attachment.size,
        head,
        inline_size_limit=inline_size_limit,
    )

    lines = [_attachment_line(attachment, disposition), ""]

    text = None
    reason = None
    if disposition.is_download:
        reason = f"Download only: {disposition.reason}"
    elif disposition.disposition not in TEXT_DISPOSITIONS:
        reason = f"Not renderable as text ({disposition.label})"
    elif content is None:
        reason = "Attachment content is unavailable"
    else:
        text = content.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
        if disposition.disposition is Disposition.INLINE_MARKDOWN:
            lines.append(render_body(text))
        elif disposition.disposition is Disposition.INLINE_JSON:
            lines.append(_fence(text, "json"))
        else:
            lines.append(_fence(text))

    if reason:
        lines.extend([f"_{reason}._", "", _export_hint(attachment)])

    return PrimaryAttachment(
        section=Section(
            key="primary-attachment",
            title=f"Primary attachment: {attachment.display_name}",
            body="\n".join(lines).rstrip(),
        ),
        text=text,
        available=content is not None,
        reason=reason,
    )


def _relations_section(tv: TaskViewModel) -> Section | None:
    """Typed relations, minus the blockers already promoted into identity."""
    links = [*tv.outbound_links, *(link for link in tv.inbound_links if not link.is_blocker)]
    if not links:
        return None
    return Section(
        key="relations",
        title="Relations",
        body="\n".join(_link_line(link) for link in links),
    )


def _subtasks_section(tv: TaskViewModel) -> Section | None:
    if not tv.subtasks:
        return None

    open_items = [s for s in tv.subtasks if not s.is_complete]
    closed_items = [s for s in tv.subtasks if s.is_complete]

    lines = [_subtask_line(s) for s in open_items]
    if closed_items:
        if lines:
            lines.append("")
        lines.append(f"**Completed ({len(closed_items)})**")
        lines.append("")
        lines.extend(_subtask_line(s) for s in closed_items)

    summary = rollup_summary(tv)
    title = f"Subtasks ({summary})" if summary else "Subtasks"
    return Section(key="subtasks", title=title, body="\n".join(lines))


def _other_attachments_section(
    tv: TaskViewModel,
    load_content: AttachmentLoader | None,
    inline_size_limit: int,
) -> Section | None:
    """Non-primary attachments, listed but never inlined.

    The primary is not repeated here; its content is already above, and
    re-listing it pads the document without adding information.
    """
    others = [a for a in tv.attachments if not a.is_primary]
    if not others:
        return None

    lines = []
    for attachment in others:
        content = load_content(attachment) if load_content else None
        head = content[:SNIFF_BYTES] if content else b""
        disposition = classify_attachment(
            attachment.filename,
            attachment.mime_type,
            attachment.size,
            head,
            inline_size_limit=inline_size_limit,
        )
        lines.append(f"- {_attachment_line(attachment, disposition)}")
    return Section(key="attachments", title="Other attachments", body="\n".join(lines))


def _activity_section(tv: TaskViewModel) -> Section:
    """The full comment history, chronological, nothing truncated.

    Checkpoints are a quarter of the corpus. They are bookkeeping and are marked
    as such, but they are also real history, so they are never dropped.
    """
    if not tv.comments:
        return Section(key="activity", title="Activity", body=NO_ACTIVITY_NOTE)

    blocks = []
    for comment in tv.comments:
        heading = f"### {comment_label(comment)}"
        body = comment.body.strip()
        blocks.append(f"{heading}\n\n{body}" if body else heading)

    counts = _plural(tv.comment_count, "comment")
    if tv.checkpoint_count:
        counts = f"{counts}, {_plural(tv.checkpoint_count, 'checkpoint')}"

    return Section(key="activity", title=f"Activity ({counts})", body="\n\n".join(blocks))


def build_sections(
    tv: TaskViewModel,
    *,
    load_content: AttachmentLoader | None = None,
    inline_size_limit: int = DEFAULT_INLINE_SIZE_LIMIT,
    include_claim: bool = True,
) -> list[Section]:
    """Every section the task actually has, in reading order.

    Both the markdown document and the terminal renderer are built from this
    one list, so they cannot drift in ordering or in what they omit.
    """
    sections: list[Section] = [
        Section(
            key="identity",
            title=None,
            body="\n".join(build_metadata_lines(tv, include_claim=include_claim)),
        )
    ]

    if tv.latest_update is not None:
        stamp = format_stamp(tv.latest_update.created_at)
        sections.append(
            Section(
                key="latest-update",
                title=f"Latest update ({stamp})" if stamp else "Latest update",
                body=tv.latest_update.body.strip(),
            )
        )

    primary = render_primary_attachment(tv.primary_attachment, load_content, inline_size_limit)
    if primary is not None:
        sections.append(primary.section)

    done_when = (tv.done_when or "").strip()
    if done_when:
        sections.append(Section(key="done-when", title="Done when", body=render_body(done_when)))
    elif not tv.status.is_terminal:
        sections.append(Section(key="done-when", title="Done when", body=NO_CRITERIA_NOTE))

    description = (tv.description or "").strip()
    if description:
        sections.append(
            Section(key="description", title="Description", body=render_body(description))
        )

    relations = _relations_section(tv)
    if relations is not None:
        sections.append(relations)

    subtasks = _subtasks_section(tv)
    if subtasks is not None:
        sections.append(subtasks)

    others = _other_attachments_section(tv, load_content, inline_size_limit)
    if others is not None:
        sections.append(others)

    sections.append(_activity_section(tv))
    return sections


def render_task_markdown(
    tv: TaskViewModel,
    *,
    load_content: AttachmentLoader | None = None,
    inline_size_limit: int = DEFAULT_INLINE_SIZE_LIMIT,
    include_claim: bool = False,
) -> str:
    """Serialize a whole task to one markdown document.

    Args:
        tv: The assembled payload.
        load_content: Materializes an attachment's bytes. Without it the
            primary attachment is listed and its content reported unavailable,
            which is honest rather than silently empty.
        inline_size_limit: Passed through to the attachment classifier.
        include_claim: Emit the claiming machine, session and agent. Off by
            default because the document is meant to be pasted elsewhere and
            the machine name would leak with it.

    Returns:
        A complete markdown document ending in a newline. No ANSI, no terminal
        control sequences: the output is meant to be piped and pasted.
    """
    lines = [f"# {tv.id}: {tv.title}", ""]

    for section in build_sections(
        tv,
        load_content=load_content,
        inline_size_limit=inline_size_limit,
        include_claim=include_claim,
    ):
        if section.title:
            lines.append(f"## {section.title}")
            lines.append("")
        lines.append(section.body.rstrip())
        lines.append("")

    if tv.snapshot_at is not None:
        lines.append(f"_Read {format_stamp(tv.snapshot_at)}._")

    return "\n".join(lines).rstrip() + "\n"
