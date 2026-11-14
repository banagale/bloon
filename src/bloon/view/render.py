"""HTML rendering for the reading surfaces.

Pure functions over a :class:`~bloon.view.model.TaskViewModel` and the policy
pair in :mod:`bloon.view.resolver`. No I/O, no database, no transport
conditionals: the renderer asks the resolver for a URL and renders inert markup
whenever it does not get one, which is the same code path in served and static
modes.

The page answers four questions in order -- what is true now, what remains,
what is blocking this, what changed since I last looked -- and only then offers
reference material and history. That ordering is the whole design, so it is
stated once here and enforced by :meth:`_TaskPage.render`:

    identity -> state strip -> latest update -> primary attachment ->
    done_when -> description -> relations -> subtasks -> other attachments ->
    activity

The latest-update block sits above every large document and list on every
viewport. A quarter of the comment corpus is machine ``[Checkpoint]``
bookkeeping, so "the last comment" is usually ``[Checkpoint] Git commit``;
:func:`bloon.view.payload.select_latest_update` has already excluded those.

Three renderings are deliberate and easy to get wrong:

* ``done_when`` renders as **markdown with no synthetic checkboxes**. The data
  model has no per-item completion state, so ``in a done task`` a column of
  empty boxes would contradict the task's own status. Literal ``[x]``/``[ ]``
  in the source is authored state and renders through mistune's task-list
  plugin as natively disabled inputs.
* **Checkpoint comments are demoted, never dropped.** They are real history.
* **Completed subtasks group into a native ``<details>``** past the grouping
  threshold. That is grouping, not virtualization: nothing measures anything.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

from bloon.view.assets import GLYPHS, PAGE_CSS, PAGE_JS, THEME_BOOT_JS
from bloon.view.model import (
    AttachmentView,
    CommentView,
    LinkView,
    RefView,
    TaskViewModel,
    format_day,
    format_stamp,
)
from bloon.view.resolver import (
    AttachmentPolicy,
    LinkResolver,
    MetadataAttachmentPolicy,
    ResolvedAttachment,
)
from bloon.view.safety import (
    CONTENT_SECURITY_POLICY,
    Disposition,
    autolink_task_ids,
    escape_html,
    render_markdown,
)
from bloon.view.status import StatusDisplay

__all__ = [
    "CLAMP_ATTACHMENT",
    "CLAMP_CRITERIA",
    "CLAMP_UPDATE",
    "SUBTASK_GROUP_THRESHOLD",
    "IndexRow",
    "compact_url",
    "middle_ellipsis",
    "split_filename",
    "render_index_page",
    "render_not_found",
    "render_task_page",
]

#: Rendered-height thresholds, in px, above which a block is presented
#: collapsed with a reveal control. Height is estimated server-side (see
#: :func:`_estimate_height`) because nothing here measures a live layout.
CLAMP_UPDATE = 240
CLAMP_CRITERIA = 320
CLAMP_ATTACHMENT = 400

#: Subtask count past which completed children collapse into a ``<details>``.
#: 28 parents in the corpus exceed it, several of them 100% complete; rendered
#: flat, a 39/39 parent is 39 identical rows conveying one bit.
SUBTASK_GROUP_THRESHOLD = 20

#: A primary attachment opens expanded on a task with fewer comments than this,
#: where the document is unambiguously the point of the page.
ATTACHMENT_EXPANDED_BELOW_COMMENTS = 3

#: Attachment count past which the file list collapses, matching the subtask
#: rule. One corpus task carries 30 files; listed flat they outweigh the task.
ATTACHMENT_GROUP_THRESHOLD = 12

#: Verification modes bloon writes into ``done_when`` bullets.
VERIFICATION_MODES = ("behavioral", "static", "manual", "recon", "governance")

_MODE_RE = re.compile(
    r"^(?P<lead>\s*(?:[-*+]|\d+[.)])\s+|\s*)\[(?P<mode>"
    + "|".join(VERIFICATION_MODES)
    + r")\]\s*(?P<rest>.*)$"
)

#: Private-use sentinels. A verification chip cannot be expressed in markdown,
#: so the mode marker is lifted out of the source, carried through the markdown
#: renderer as inert text, and swapped for a chip afterwards. Any sentinel
#: already present in stored content is stripped first, so no task text can
#: manufacture a chip.
_CHIP_OPEN = "\ue000"
_CHIP_CLOSE = "\ue001"
_SENTINEL_RE = re.compile("[\ue000\ue001]")
_CHIP_RE = re.compile(_CHIP_OPEN + r"([a-z]+)" + _CHIP_CLOSE)

_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+\S")
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*(?:\n|$)", re.DOTALL)
_CHECKPOINT_PREFIX_RE = re.compile(r"^\s*\[checkpoint\]\s*", re.IGNORECASE)

_RELATION_ORDER = ("blocks", "duplicates", "relates_to", "spawned_from")


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------


def middle_ellipsis(name: str, limit: int = 40) -> str:
    """Shorten a filename from the middle, preserving its extension.

    CSS has no middle-ellipsis primitive and doing it in JavaScript would break
    the no-JavaScript guarantee, so it happens here. The extension is the part
    a reader needs (it says what the file is), which is why the tail is kept.
    """
    name = (name or "").strip()
    if limit < 8 or len(name) <= limit:
        return name
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem or len(ext) > 8:
        stem, dot, ext = name, "", ""
    budget = limit - len(ext) - len(dot) - 1
    if budget < 4:
        return name[: limit - 1] + "…"
    head = (budget + 1) // 2
    tail = budget - head
    return stem[:head] + "…" + (stem[-tail:] if tail else "") + dot + ext


def split_filename(name: str) -> tuple[str, str]:
    """Split a filename into the part that may be elided and the part that may not.

    Truncating server-side to a fixed character budget shortens the name by the
    same amount at 320px and at 1440px, so a name that fits a desktop header
    twice over still renders as ``bloon-web-issu…iewer-briefing.md``. Emitting
    both halves lets CSS elide the stem against the *actual* column width while
    the extension stays pinned, which is a middle ellipsis that responds to the
    viewport rather than guessing at it.
    """
    name = (name or "").strip()
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem or len(ext) > 8:
        return name, ""
    return stem, dot + ext


def _filename(name: str) -> str:
    """Filename markup whose stem elides against the column and whose extension does not."""
    stem, ext = split_filename(name)
    tail = f'<span class="fn-ext">{escape_html(ext)}</span>' if ext else ""
    return f'<span class="fn"><span class="fn-stem">{escape_html(stem)}</span>{tail}</span>'


def compact_url(url: str) -> str:
    """A URL shortened to what a reader can act on: host and a hint of path.

    Refs live in a ~240px rail. Opaque conversation URLs are the common case in
    the corpus and carry no readable path, so the address itself is reduced to
    an identifier and the full value is carried in ``title``.
    """
    # urlsplit().hostname, not hand-parsing: everything before the first slash
    # includes userinfo, so "https://example.com@evil.test/" would display as
    # "example.com@evil.test" and then elide from the right to "example.com…".
    # Refs are agent-authored from web-ingested text, and the rail is exactly
    # where a reader decides whether to follow a link.
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.")
    path = parts.path.rstrip("/").lstrip("/")
    if not path:
        return host
    return f"{host}/{path}" if len(path) <= 16 else f"{host}/{path[:14]}…"


def _estimate_height(text: str) -> int:
    """Rough rendered height in px for a block of markdown.

    A heuristic, and named as one: roughly 72 characters per line at the page's
    measure, roughly 26px per line. It decides only whether a block opens
    collapsed, so being off by a line costs nothing.
    """
    if not text:
        return 0
    lines = 0
    for line in text.splitlines():
        lines += max(1, (len(line) // 72) + 1)
    return lines * 26


def _wrap_tables(html: str) -> str:
    """Give every table its own horizontal scroll container.

    92 comments in the corpus contain a markdown table, and a wide one would
    otherwise widen the whole document at phone width.
    """
    if "<table>" not in html:
        return html
    return html.replace("<table>", '<div class="table-wrap"><table>').replace(
        "</table>", "</table></div>"
    )


def _time_attr(value: datetime | None) -> str:
    return value.isoformat(timespec="seconds") if value else ""


def _plural(count: int, singular: str, plural: str | None = None) -> str:
    return singular if count == 1 else (plural or singular + "s")


@dataclass(frozen=True, slots=True)
class _Section:
    """One rendered page section, plus what the contents navigator needs."""

    anchor: str
    label: str
    html: str
    mode: str


@dataclass(frozen=True, slots=True)
class IndexRow:
    """One row on the index or search page.

    A deliberately thin shape: the index does not need a whole
    :class:`TaskViewModel` per row, and asking for one would make the index
    query expensive for no reader benefit.
    """

    id: str
    title: str
    status: StatusDisplay
    project: str | None = None
    updated_at: datetime | None = None
    #: Why this row is here, when the title does not show it. Search matches
    #: description and comment bodies too, and a result whose title has nothing
    #: to do with the query otherwise looks like a broken search.
    note: str | None = None


# --------------------------------------------------------------------------
# Task page
# --------------------------------------------------------------------------


class _TaskPage:
    """Renders one task. Instance state is a per-render id counter only."""

    def __init__(
        self,
        task: TaskViewModel,
        links: LinkResolver,
        attachments_policy: AttachmentPolicy,
        known_task_ids: Iterable[str] | None,
    ) -> None:
        self.task = task
        self.links = links
        self.policy = attachments_policy
        self.known_ids = (
            {str(t).lower() for t in known_task_ids}
            if known_task_ids is not None
            else self._neighborhood_ids()
        )
        self._uid = 0

    # -- infrastructure ----------------------------------------------------

    def _neighborhood_ids(self) -> set[str]:
        """IDs this page can vouch for without a database.

        Autolinking is only honest against real IDs. Absent a caller-supplied
        set, the renderer knows exactly the neighborhood in its own model, and
        every other bare ID degrades to plain text.
        """
        task = self.task
        ids = {task.id.lower()}
        ids.update(a.id.lower() for a in task.ancestors)
        ids.update(s.id.lower() for s in task.subtasks)
        ids.update(link.other_id.lower() for link in task.outbound_links)
        ids.update(link.other_id.lower() for link in task.inbound_links)
        if task.parent_id:
            ids.add(task.parent_id.lower())
        return ids

    def _next_id(self, prefix: str) -> str:
        self._uid += 1
        return f"{prefix}{self._uid}"

    def _prose(self, text: str | None) -> str:
        """Markdown -> escaped HTML -> autolinked IDs -> table containers."""
        if not text:
            return ""
        html = render_markdown(text)
        html = autolink_task_ids(html, self.known_ids, self.links.task_href)
        return _wrap_tables(html)

    def _clampable(self, body_html: str, source: str, threshold: int) -> str:
        """Wrap a block in a CSS-only collapse when it is likely to be long.

        The toggle is a checkbox and a label, so revealing the rest works with
        scripting disabled. A block under the threshold is emitted plain: a
        reveal control over three lines of text is noise.
        """
        if _estimate_height(source) <= threshold:
            return body_html
        uid = self._next_id("x")
        return (
            '<div class="clampable">'
            f'<input type="checkbox" class="clamp-toggle" id="{uid}">'
            f'<div class="clamp c{threshold}">{body_html}</div>'
            f'<label class="expand" for="{uid}">'
            '<span class="more">Show more</span><span class="less">Show less</span>'
            "</label></div>"
        )

    def _task_ref(self, task_id: str, title: str | None = None, *, css: str = "") -> str:
        """A task reference: a link when reachable, inert text when not.

        This is the only place transport reachability is expressed. In a static
        artifact a non-materialized task has no file, and a link to it would be
        broken; inert text says so honestly.
        """
        href = self.links.task_href(task_id)
        label = escape_html(task_id)
        if title:
            label += f' <span class="row-title">{escape_html(title)}</span>'
        classes = f"{css} " if css else ""
        if not href:
            return f'<span class="{classes}inert">{label}</span>'
        return f'<a class="{classes}" href="{escape_html(href)}">{label}</a>'

    def _status_pill(self, status: StatusDisplay) -> str:
        """Status as glyph plus raw text. Never color alone, never a guess.

        The raw stored string is the visible text: the bucket only picks a hue
        and a glyph, so a status this renderer has never seen still reads.
        """
        return (
            f'<span class="pill {status.css_class}" title="{escape_html(status.label)}">'
            f'<span class="g g-{status.bucket.value.replace("_", "-")}" aria-hidden="true">'
            f"{escape_html(status.glyph)}</span>"
            f'<span class="vh">Status: {escape_html(status.label)},</span> '
            f"{escape_html(status.text)}</span>"
        )

    # -- chrome ------------------------------------------------------------

    def _topbar(self, sections: Sequence[_Section]) -> str:
        """One sticky bar: parent, ID, search, contents, theme.

        The parent control is *absent* when there is no parent, never disabled.
        37% of tasks have no parent and a dead target is worse than no target.
        """
        task = self.task
        # The separator carries the project's visibility class: at phone width
        # the project name is dropped, and a leading orphan "." would remain.
        parts = [
            f'<span class="crumb-proj">{escape_html(task.project)}</span>'
            f'<span class="sep crumb-proj" aria-hidden="true">{GLYPHS["separator"]}</span>'
        ]
        parent = task.parent
        if parent:
            href = self.links.task_href(parent.id)
            crumb = (
                f'<span class="crumb-title">{escape_html(parent.title)}</span>'
                if parent.title
                else ""
            )
            if href:
                parts.append(
                    f'<a class="bar-btn parent-link" href="{escape_html(href)}" '
                    f'title="Up to {escape_html(parent.id)}">'
                    f'<span aria-hidden="true">{GLYPHS["parent"]}</span>&nbsp;'
                    f"{escape_html(parent.id)}{crumb}</a>"
                )
            else:
                parts.append(f'<span class="crumb-cur">{escape_html(parent.id)}</span>')
            parts.append(f'<span class="sep" aria-hidden="true">{GLYPHS["separator"]}</span>')
        parts.append(f'<span class="crumb-cur">{escape_html(task.id)}</span>')

        actions: list[str] = []
        search = self.links.search_href()
        if search:
            action = escape_html(search)
            actions.append(
                f'<form class="search-form" role="search" method="get" action="{action}">'
                '<label class="vh" for="q">Search tasks</label>'
                '<input id="q" type="search" name="q" placeholder="Search"></form>'
                f'<a class="bar-btn search-link" href="{action}" aria-label="Search">'
                f'<span aria-hidden="true">{GLYPHS["search"]}</span></a>'
            )
        if sections:
            actions.append(
                '<a class="bar-btn contents-link" href="#contents" aria-label="Contents">'
                f'<span aria-hidden="true">{GLYPHS["contents"]}</span></a>'
            )
        actions.append(
            '<button type="button" class="bar-btn theme-toggle" '
            'aria-label="Switch color theme">'
            f'<span aria-hidden="true">{GLYPHS["theme"]}</span></button>'
        )
        return (
            '<header class="topbar">'
            f'<nav class="crumbs" aria-label="Breadcrumb">{"".join(parts)}</nav>'
            f"{''.join(actions)}</header>"
        )

    # -- 1 & 2: identity and state strip -----------------------------------

    def _identity(self) -> str:
        task = self.task
        out = [
            '<div class="identity">',
            f'<p class="task-id"><button type="button" class="copy-id" '
            f'data-copy="{escape_html(task.id)}" data-copied="Copied {escape_html(task.id)}" '
            f'aria-label="Copy task ID {escape_html(task.id)}">{escape_html(task.id)}</button></p>',
            f'<h1 class="title">{escape_html(task.title)}</h1>',
            '<div class="pills">',
            self._status_pill(task.status),
            f'<span class="pill pill-priority">'
            f'<span class="vh">Priority </span>{escape_html(task.priority.label)}</span>',
            "</div>",
        ]

        blockers = task.blockers
        if blockers or task.blocked_by_note:
            out.append('<ul class="blockers">')
            for link in blockers:
                out.append(
                    f'<li><span aria-hidden="true">{GLYPHS["blocked"]}</span> blocked by '
                    + self._task_ref(link.other_id)
                    + (
                        f' <span class="b-title">{escape_html(link.other_title)}</span>'
                        if link.other_title
                        else ""
                    )
                    + "</li>"
                )
            if task.blocked_by_note:
                out.append(
                    f'<li><span aria-hidden="true">{GLYPHS["blocked"]}</span> '
                    f"{escape_html(task.blocked_by_note)}</li>"
                )
            out.append("</ul>")

        facts: list[str] = []
        rollup = task.rollup
        if rollup.total:
            # "0 of 7 subtasks open" states the achievement as an absence and
            # reads as a double negative on exactly the tasks that are finished.
            facts.append(
                f"all {rollup.total} {_plural(rollup.total, 'subtask')} done"
                if rollup.remaining == 0
                else f"{rollup.remaining} of {rollup.total} {_plural(rollup.total, 'subtask')} open"
            )
        criteria = self._criteria_count()
        if criteria:
            facts.append(f"{criteria} {_plural(criteria, 'criterion', 'criteria')}")
        if task.comments:
            facts.append(f"{len(task.comments)} {_plural(len(task.comments), 'comment')}")
        if task.updated_at:
            facts.append(f"updated {format_day(task.updated_at)}")
        if facts:
            sep = f'<span class="sep" aria-hidden="true">{GLYPHS["separator"]}</span>'
            out.append(f'<p class="statestrip">{sep.join(escape_html(f) for f in facts)}</p>')

        out.append("</div>")
        return "".join(out)

    def _criteria_count(self) -> int:
        """Countable acceptance criteria, or zero when it is not a list.

        41% of ``done_when`` values are a single unbulleted line. Reporting
        "1 criterion" for a paragraph would be an invented count, so prose
        simply contributes nothing to the state strip.
        """
        text = self._criteria_text()
        if not text:
            return 0
        return sum(1 for line in text.splitlines() if _LIST_ITEM_RE.match(line))

    def _criteria_text(self) -> str:
        body, _ = _split_frontmatter(self.task.done_when or "")
        return body

    # -- rail --------------------------------------------------------------

    def _rail(self, sections: Sequence[_Section]) -> str:
        """Core metadata, tags, refs, and the contents navigator.

        Only *core* metadata is unconditional. An absent optional value is
        omitted; there is never a ``Due --`` row. Inferred phase appears here
        as labelled metadata, never as a pill beside the stored status and
        never as a progression bar: phase is a heuristic over stored state, and
        tasks regress, skip phases, and get decomposed before being defined.
        """
        task = self.task
        rows: list[tuple[str, str]] = [
            ("Status", self._status_pill(task.status)),
            ("Priority", escape_html(task.priority.label)),
            ("Created", escape_html(format_day(task.created_at)) or "&mdash;"),
            ("Updated", escape_html(format_day(task.updated_at)) or "&mdash;"),
            ("Inferred phase", escape_html(task.phase.replace("_", " ").capitalize())),
        ]
        optional = [
            ("Project", escape_html(task.project)),
            ("Claimed machine", escape_html(task.claimed_machine or "")),
            ("Claimed session", escape_html(task.claimed_session or "")),
            ("Claimed agent", escape_html(task.claimed_agent or "")),
            ("Claimed at", escape_html(format_stamp(task.claimed_at))),
            ("Owner", escape_html(task.owner or "")),
            ("Due", escape_html(format_day(task.due))),
            ("Deferred to", escape_html(format_day(task.defer))),
            ("Started", escape_html(format_day(task.started_at))),
            ("Completed", escape_html(format_day(task.completed_at))),
        ]
        rows.extend((label, value) for label, value in optional if value)
        if task.progress_total:
            # This count recurses the whole descendant tree while the state
            # strip counts direct children, so a task can read "288/306" beside
            # "15 of 72 subtasks open". Same task, two denominators: say which.
            scope = (
                ' <span class="qualifier">all levels</span>'
                if task.progress_total != task.rollup.total
                else ""
            )
            rows.append(
                (
                    "Progress",
                    f"{task.progress_done}/{task.progress_total} ({task.progress_percent}%){scope}",
                )
            )

        out = ['<aside class="rail" aria-label="Task metadata"><dl class="meta">']
        for label, value in rows:
            out.append(f"<dt>{label}</dt><dd>{value}</dd>")
        out.append("</dl>")

        if task.tags:
            out.append('<div class="rail-block"><p class="rail-label">Tags</p><ul class="tags">')
            out.extend(f"<li>{escape_html(tag)}</li>" for tag in task.tags)
            out.append("</ul></div>")

        if task.refs:
            out.append('<div class="rail-block"><p class="rail-label">Refs</p><ul class="refs">')
            for ref in task.refs:
                out.append(f"<li>{self._ref_link(ref)}</li>")
            out.append("</ul></div>")

        out.append(self._contents(sections))
        out.append("</aside>")
        return "".join(out)

    def _ref_link(self, ref: RefView) -> str:
        """An external ref, linked only when its scheme survives the allowlist.

        A ref that is not a URL at all (an issue key, a commit) is text, which
        is what it is. A ref that *is* a URL is shown by what it means rather
        than by its address: the rail is a narrow column, and a raw
        ``https://chatgpt.com/c/<uuid>`` wraps over three lines and says
        nothing. The full address stays in ``title`` and in the href.
        """
        from bloon.view.safety import safe_url

        value = ref.ref_value
        kind = f'<span class="r-type">{escape_html(ref.ref_type)}</span>'
        url = safe_url(value) if "//" in value or value.startswith("mailto:") else None
        if url and url.split(":", 1)[0].lower() in {"http", "https", "mailto"}:
            text = ref.label or ref.description or compact_url(url)
            # The label elides; the outbound marker does not, or the one cue
            # that the ref leaves the machine is the first thing cut.
            return (
                f'{kind}<a href="{escape_html(url)}" rel="noopener noreferrer" '
                f'target="_blank" title="{escape_html(value)}">'
                f'<span class="r-text">{escape_html(text)}</span>'
                f'<span class="r-ext" aria-hidden="true">{GLYPHS["external"]}</span></a>'
            )
        # Same class as the linked branch's label. Eliding used to be selected by
        # `span:last-child`, which only ever matched here: a linked ref's last
        # child is the <a>, so that rule described a shape rather than a role.
        title = f' title="{escape_html(ref.description)}"' if ref.description else ""
        return f'{kind}<span class="r-text"{title}>{escape_html(ref.display)}</span>'

    def _contents(self, sections: Sequence[_Section]) -> str:
        """Plain anchors, built only from sections that exist.

        Hidden at phone width until targeted, shown always from 900px. It is
        ``<a href="#...">`` and CSS ``:target`` throughout, so section
        navigation works with JavaScript disabled.
        """
        if not sections:
            return ""
        items = "".join(
            f'<li><a href="#{s.anchor}">{escape_html(s.label)}</a></li>' for s in sections
        )
        return (
            '<nav class="contents" id="contents" aria-label="Contents">'
            '<p class="rail-label">Contents</p>'
            f"<ul>{items}</ul>"
            '<a class="close" href="#main">Close</a></nav>'
        )

    # -- 3: latest update --------------------------------------------------

    def _latest_update(self) -> _Section | None:
        """The newest non-checkpoint comment, labelled as an update.

        Never labelled "current state": it is one entry in a log and may itself
        have been superseded. Omitted entirely when every comment is a
        checkpoint or there are none.
        """
        comment = self.task.latest_update
        if comment is None:
            return None
        body = self._clampable(self._prose(comment.body), comment.body, CLAMP_UPDATE)
        html = (
            '<h2 class="section-label">Latest update'
            f'<time class="section-meta" datetime="{_time_attr(comment.created_at)}">'
            f"{escape_html(comment.created_display)}</time>"
            f'<a class="permalink" href="#{comment.anchor}" '
            f'aria-label="Permalink to this update">{GLYPHS["permalink"]}</a></h2>'
            f'<div class="card prose">{body}</div>'
        )
        return _Section("latest-update", "Latest update", html, "summary")

    # -- 4: primary attachment --------------------------------------------

    def _primary_attachment(self) -> _Section | None:
        attachment = self.task.primary_attachment
        if attachment is None:
            return None
        expanded = len(self.task.comments) < ATTACHMENT_EXPANDED_BELOW_COMMENTS
        card = self._attachment_card(attachment, primary=True, expanded=expanded)
        html = '<h2 class="section-label">Primary attachment</h2>' + card
        return _Section("primary", "Primary attachment", html, "reference")

    def _attachment_card(self, attachment: AttachmentView, *, primary: bool, expanded: bool) -> str:
        resolved = self.policy.resolve(attachment)
        name = attachment.display_name
        head = ['<div class="doc"><div class="doc-head">']
        if primary:
            head.append('<span class="chip">primary</span>')
        head.append(
            f'<span class="doc-name" title="{escape_html(name)}">{_filename(name)}</span>'
            f'<span class="doc-size">{escape_html(attachment.size_display)}</span>'
        )
        head.append(self._attachment_actions(attachment, resolved))
        head.append("</div>")
        head.append(self._attachment_body(attachment, resolved, expanded=expanded))
        head.append("</div>")
        return "".join(head)

    def _attachment_actions(self, attachment: AttachmentView, resolved: ResolvedAttachment) -> str:
        open_href = self.links.attachment_href(attachment.hash)
        download_href = self.links.attachment_href(attachment.hash, download=True)
        if not open_href and not download_href:
            return ""
        actions = ['<div class="doc-actions">']
        if open_href and resolved.disposition.is_inline:
            actions.append(
                f'<a class="doc-action" href="{escape_html(open_href)}">Open '
                f'<span aria-hidden="true">{GLYPHS["external"]}</span></a>'
            )
        if download_href:
            actions.append(
                f'<a class="doc-action" href="{escape_html(download_href)}" download>Download '
                f'<span aria-hidden="true">{GLYPHS["download"]}</span></a>'
            )
        actions.append("</div>")
        return "".join(actions)

    def _attachment_body(
        self, attachment: AttachmentView, resolved: ResolvedAttachment, *, expanded: bool
    ) -> str:
        """Render an attachment through a closed allowlist, never a sniff.

        The disposition comes from :func:`bloon.view.safety.classify_attachment`
        and this method has no branch that can promote content to markup: HTML,
        SVG, XML, unknown binaries and oversized blobs all land on the
        header-only path.
        """
        kind = resolved.kind
        if kind is Disposition.INLINE_IMAGE:
            src = self.links.image_src(attachment)
            if src:
                alt = escape_html(attachment.display_name)
                return (
                    '<div class="doc-body doc-image">'
                    f'<img src="{escape_html(src)}" alt="{alt}"></div>'
                )
            return self._attachment_note("Image not embedded in this view.")

        if resolved.text is None:
            if resolved.disposition.is_download:
                return self._attachment_note(
                    f"Not displayed inline: {resolved.disposition.reason}."
                )
            return self._attachment_note("Content not loaded in this view.")

        source = resolved.text
        if kind is Disposition.INLINE_MARKDOWN:
            # Same reason frontmatter is stripped from done_when: markdown
            # renders the opening `---` as a horizontal rule and the keys as a
            # setext heading, which reads as a corrupt document. Every artifact
            # the agent workflow attaches carries this header.
            source, frontmatter = _split_frontmatter(source)
            body = _frontmatter_html(frontmatter) + self._prose(source)
        elif kind is Disposition.INLINE_JSON:
            body = f"<pre><code>{escape_html(_pretty_json(source))}</code></pre>"
        else:
            body = f"<pre><code>{escape_html(source)}</code></pre>"

        if not expanded:
            body = self._clampable(body, source, CLAMP_ATTACHMENT)
        return f'<div class="doc-body prose">{body}</div>'

    def _attachment_note(self, message: str) -> str:
        return f'<p class="doc-why">{escape_html(message)}</p>'

    # -- 5: done_when ------------------------------------------------------

    def _done_when(self) -> _Section | None:
        """The acceptance contract, as markdown. No checkboxes, ever.

        Presented with a 3px accent left rule on a transparent background and a
        mono header: a contract, not a docs-site note admonition.

        An open task with no criteria says so. That is the one place where
        absence is itself information, and silently omitting it would let an
        underdefined task look complete.
        """
        task = self.task
        raw = task.done_when or ""
        body, frontmatter = _split_frontmatter(raw)
        if not body.strip():
            if task.status.is_terminal:
                return None
            html = (
                '<h2 class="section-label">Done when</h2>'
                '<p class="empty">No acceptance criteria recorded for this open task.</p>'
            )
            return _Section("done-when", "Done when", html, "reference")

        source, chips = _lift_verification_modes(body)
        rendered = self._prose(source)
        if chips:
            rendered = _CHIP_RE.sub(
                lambda m: f'<span class="mode-chip">{escape_html(m.group(1))}</span>', rendered
            )
        rendered = _SENTINEL_RE.sub("", rendered)
        rendered = _anchor_criteria(rendered)

        parts = ['<h2 class="section-label">Done when</h2><div class="criteria">']
        parts.append(_frontmatter_html(frontmatter))
        parts.append(f'<div class="prose">{self._clampable(rendered, body, CLAMP_CRITERIA)}</div>')
        parts.append("</div>")
        return _Section("done-when", "Done when", "".join(parts), "reference")

    # -- 6: description ----------------------------------------------------

    def _description(self) -> _Section | None:
        text = (self.task.description or "").strip()
        if not text:
            return None
        html = (
            '<h2 class="section-label">Description</h2>'
            f'<div class="prose">{self._prose(text)}</div>'
        )
        return _Section("description", "Description", html, "reference")

    # -- 7: relations ------------------------------------------------------

    def _relations(self) -> _Section | None:
        """Typed links in both directions. Blockers are not repeated here.

        Inbound links matter as much as outbound: a task blocking three others
        should say so on its own page, since that is often why it was opened.
        """
        task = self.task
        links = [link for link in task.outbound_links] + [
            link for link in task.inbound_links if not link.is_blocker
        ]
        if not links:
            return None
        links.sort(
            key=lambda link: (
                _RELATION_ORDER.index(link.link_type) if link.link_type in _RELATION_ORDER else 9,
                link.direction,
                link.other_id,
            )
        )
        rows = "".join(self._relation_row(link) for link in links)
        html = (
            '<h2 class="section-label">Relations'
            f'<span class="section-meta">{len(links)} '
            f"{_plural(len(links), 'link')}</span></h2>"
            f'<ul class="rows">{rows}</ul>'
        )
        return _Section("relations", "Relations", html, "structure")

    def _relation_row(self, link: LinkView) -> str:
        glyph = GLYPHS.get(link.link_type, GLYPHS["relates_to"])
        href = self.links.task_href(link.other_id)
        inner = (
            f'<span class="row-kind">{escape_html(link.label)}</span>'
            f'<span class="g" aria-hidden="true">{glyph}</span>'
            f'<span class="row-id">{escape_html(link.other_id)}</span>'
            f'<span class="row-title">{escape_html(link.other_title or "")}</span>'
        )
        if link.other_status:
            inner += f'<span class="row-status">{escape_html(link.other_status.text)}</span>'
        if href:
            return f'<li><a class="row" href="{escape_html(href)}">{inner}</a></li>'
        return f'<li><span class="row inert">{inner}</span></li>'

    # -- 8: subtasks -------------------------------------------------------

    def _subtasks(self) -> _Section | None:
        task = self.task
        if not task.subtasks:
            return None
        active = [s for s in task.subtasks if not s.is_complete]
        complete = [s for s in task.subtasks if s.is_complete]
        rollup = task.rollup

        parts = [
            '<h2 class="section-label">Subtasks'
            f'<span class="section-meta">{rollup.remaining} open '
            f"{GLYPHS['separator']} {rollup.done + rollup.dropped} done</span></h2>"
        ]
        if active:
            parts.append(
                '<ul class="rows">' + "".join(self._subtask_row(s) for s in active) + "</ul>"
            )
        if complete:
            rows = "".join(self._subtask_row(s) for s in complete)
            if len(task.subtasks) > SUBTASK_GROUP_THRESHOLD:
                # Grouping, not virtualization: a native <details>, no
                # measurement and no scroll handling.
                parts.append(
                    f'<details class="group"><summary>Completed ({len(complete)})</summary>'
                    f'<ul class="rows">{rows}</ul></details>'
                )
            else:
                parts.append(
                    f'<p class="rail-label">Completed ({len(complete)})</p>'
                    f'<ul class="rows">{rows}</ul>'
                )
        return _Section("subtasks", "Subtasks", "".join(parts), "structure")

    def _subtask_row(self, subtask) -> str:
        status = subtask.status
        bucket = status.bucket.value.replace("_", "-")
        href = self.links.task_href(subtask.id)
        inner = (
            f'<span class="g g-{bucket}" aria-hidden="true">{escape_html(status.glyph)}</span>'
            f'<span class="row-id">{escape_html(subtask.id)}</span>'
            f'<span class="row-title">{escape_html(subtask.title)}</span>'
            f'<span class="row-status">{escape_html(status.text)}</span>'
        )
        css = "row done-row" if subtask.is_complete else "row"
        if href:
            return f'<li><a class="{css}" href="{escape_html(href)}">{inner}</a></li>'
        return f'<li><span class="{css} inert">{inner}</span></li>'

    # -- 9: other attachments ---------------------------------------------

    def _attachments(self) -> _Section | None:
        """Non-primary attachments only.

        The primary is not re-listed: its own card already carries the actions,
        and repeating it pads the page without adding information.
        """
        others = [a for a in self.task.attachments if not a.is_primary]
        if not others:
            return None
        rows = []
        reachable = False
        for attachment in others:
            resolved = self.policy.resolve(attachment)
            href = self.links.attachment_href(attachment.hash, download=True)
            name = attachment.display_name
            inner = (
                f'<span class="row-title" title="{escape_html(name)}">{_filename(name)}</span>'
                f'<span class="row-kind">{escape_html(resolved.disposition.label)}</span>'
                f'<span class="row-status">{escape_html(attachment.size_display)}</span>'
            )
            if href:
                reachable = True
                rows.append(
                    f'<li><a class="row" href="{escape_html(href)}" download>{inner}</a></li>'
                )
            else:
                rows.append(f'<li><span class="row inert">{inner}</span></li>')

        listing = f'<ul class="rows">{"".join(rows)}</ul>'
        if len(others) > ATTACHMENT_GROUP_THRESHOLD:
            listing = (
                f'<details class="group"><summary>All {len(others)} files</summary>'
                f"{listing}</details>"
            )
        note = ""
        if not reachable:
            # A static artifact carries no blob store, so these rows go nowhere.
            # Saying so beats thirty filenames that silently do nothing.
            note = (
                '<p class="empty">Bytes are not carried in this file. '
                "Use <code>bloon serve</code>, or "
                "<code>bloon attachment export</code>, to open them.</p>"
            )
        html = (
            '<h2 class="section-label">Attachments'
            f'<span class="section-meta">{len(others)} '
            f"{_plural(len(others), 'file')}</span></h2>"
            f"{note}{listing}"
        )
        return _Section("attachments", "Attachments", html, "structure")

    # -- 10: activity ------------------------------------------------------

    def _activity(self) -> _Section:
        """Full comment history, chronological, nothing truncated.

        Chronological because that is the direction in which a sequence is
        understood; the latest-update block already answers the current-state
        question at the top of the page.
        """
        task = self.task
        if not task.comments:
            html = (
                '<h2 class="section-label">Activity</h2><p class="empty">No activity recorded.</p>'
            )
            return _Section("activity", "Activity", html, "activity")

        checkpoints = task.checkpoint_count
        label = [
            '<h2 class="section-label">Activity'
            f'<span class="section-meta">{len(task.comments)} '
            f"{_plural(len(task.comments), 'comment')}</span>"
        ]
        # Jump to the latest thing a person wrote. With checkpoints filtered out
        # the last comment is usually hidden, and an anchor to a hidden element
        # moves the page nowhere.
        authored = [c for c in task.comments if not c.is_checkpoint]
        latest = (authored or list(task.comments))[-1]
        label.append(f'<a class="jump" href="#{latest.anchor}">Jump to latest</a></h2>')

        parts = ["".join(label)]
        if checkpoints:
            # CSS-only: the filter works with scripting disabled. Checked by
            # default, because these are machine bookkeeping and they are the
            # majority of the section on exactly the tasks with the most history
            # worth reading: a task may have 38 of 44 comments that are all "Completed task:".
            #
            # Only when something survives it. On an all-checkpoint task the
            # filter hides every row, leaving an empty list under a header
            # counting comments: total content loss, which is the same defect
            # this default was added to fix, inverted.
            uid = self._next_id("cp")
            on = " checked" if authored else ""
            parts.append(
                f'<input type="checkbox" class="cp-toggle" id="{uid}"{on}>'
                f'<label class="filter" for="{uid}">'
                '<span class="box" aria-hidden="true"></span>'
                f"Hide {checkpoints} checkpoint {_plural(checkpoints, 'entry', 'entries')}</label>"
            )
        parts.append('<ol class="timeline">')
        parts.extend(self._comment(comment) for comment in task.comments)
        parts.append("</ol>")
        return _Section("activity", "Activity", "".join(parts), "activity")

    def _comment(self, comment: CommentView) -> str:
        """One comment. Checkpoints are demoted to a single muted line.

        A quarter of the corpus is machine bookkeeping. It is real history and
        is never deleted, but it must not compete with prose.
        """
        meta = (
            f'<div class="c-meta">'
            f'<time datetime="{_time_attr(comment.created_at)}">'
            f"{escape_html(comment.created_display)}</time>"
            f'<a class="permalink" href="#{comment.anchor}" data-copy="#{comment.anchor}" '
            f'aria-label="Permalink to this comment">{GLYPHS["permalink"]}</a>'
        )
        if comment.is_checkpoint:
            # Plain text, not markdown: a checkpoint is one line of machine
            # bookkeeping, and rendering it as prose would give it weight the
            # entry does not carry. IDs inside it still link.
            body = escape_html(_CHECKPOINT_PREFIX_RE.sub("", comment.body).strip())
            body = autolink_task_ids(body, self.known_ids, self.links.task_href)
            return (
                f'<li class="comment cp" id="{comment.anchor}"><article>'
                f'{meta}<span class="cp-tag">(checkpoint)</span></div>'
                f'<div class="c-body"><span aria-hidden="true">{GLYPHS["checkpoint"]}</span> '
                f"{body}</div></article></li>"
            )
        return (
            f'<li class="comment" id="{comment.anchor}"><article>'
            f"{meta}</div>"
            f'<div class="c-body prose">{self._prose(comment.body)}</div>'
            "</article></li>"
        )

    # -- assembly ----------------------------------------------------------

    def render(self) -> str:
        task = self.task
        sections = [
            section
            for section in (
                self._latest_update(),
                self._primary_attachment(),
                self._done_when(),
                self._description(),
                self._relations(),
                self._subtasks(),
                self._attachments(),
                self._activity(),
            )
            if section is not None
        ]

        body: list[str] = []
        previous_mode = "summary"
        for section in sections:
            # A full-width hairline plus 44px separates reading modes;
            # sections inside one mode are 32px apart.
            css = "section mode-break" if section.mode != previous_mode else "section"
            previous_mode = section.mode
            body.append(
                f'<section class="{css}" id="{section.anchor}" '
                f'aria-label="{escape_html(section.label)}">{section.html}</section>'
            )

        # A file: page cannot run a command to regenerate itself, and nothing
        # here pretends otherwise. Clicking the command copies it, which is the
        # honest version of a refresh button: one click, then paste.
        # A button, not a styled <code>. The delegated handler fires on click
        # from anywhere, so a <code> looked identical to a mouse and was inert
        # to a keyboard: no focus, no Enter, nothing for a screen reader to
        # announce as actionable. The page enforces 44px targets and ships four
        # keyboard shortcuts, so a mouse-only control is out of step with it.
        cmd = f"bloon view {escape_html(task.id)}"
        refresh = (
            f'<button type="button" class="cmd-copy" data-copy="{cmd}" '
            f'data-copied="Copied the refresh command">{cmd}</button>'
        )
        foot = f"as of {escape_html(task.snapshot_display or format_stamp(datetime.now()))}"
        reload_href = self.links.task_href(task.id)
        if reload_href and self.links.is_live:
            foot += f' <a href="{escape_html(reload_href)}">reload</a>'
        else:
            # A file cannot fetch newer bytes, so "reload" beside a snapshot
            # time promised something re-reading the same file cannot deliver.
            foot += f" {GLYPHS['separator']} {refresh} to refresh"
        if task.redirected_from:
            origin = escape_html(task.redirected_from)
            foot = f"redirected from {origin} {GLYPHS['separator']} {foot}"

        # The snapshot age is only knowable when the page is read, not when it
        # is written, so the banner ships hidden and the script reveals it. A
        # link emitted into a transcript gets clicked hours later, and until
        # this the page gave no sign at the top that it was a frozen copy.
        stale = (
            '<div class="stale" id="stale" role="status" hidden>'
            'Snapshot from <span class="stale-age"></span> ago. '
            f"The task may have changed since. {refresh} to refresh.</div>"
        )
        content = (
            '<main id="main" class="wrap">'
            + stale
            + '<div class="layout">'
            + self._identity()
            + self._rail(sections)
            + f'<div class="col-main">{"".join(body)}</div>'
            + "</div></main>"
            + f'<footer class="foot">{foot}</footer>'
        )
        # Epoch milliseconds, not an ISO string. A naive isoformat() carries no
        # offset and six fractional digits: outside the format ECMAScript
        # defines, read as local time by newer engines and as UTC by older ones,
        # and an hour wrong across a DST boundary. Each of those yields NaN or a
        # skewed age, both of which fail silently by leaving the banner hidden.
        # An integer has one reading everywhere and needs no Date.parse.
        snapshot = (task.snapshot_at or datetime.now()).astimezone()
        return _document(
            title=f"{task.id} · {task.title}",
            body=self._topbar(sections) + content,
            root_attrs=(
                f' data-task-id="{escape_html(task.id)}"'
                f' data-snapshot-ms="{int(snapshot.timestamp() * 1000)}"'
            ),
        )


# --------------------------------------------------------------------------
# done_when text handling
# --------------------------------------------------------------------------


def _split_frontmatter(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Split leading YAML frontmatter off a ``done_when`` value.

    15 tasks carry it. Left in place, markdown renders the opening ``---`` as a
    horizontal rule followed by stray ``key: value`` text, which reads as
    corruption. Parsing is deliberately shallow: flat ``key: value`` pairs, and
    anything else is left in the body rather than guessed at.
    """
    if not text:
        return "", []
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return text, []
    pairs: list[tuple[str, str]] = []
    for line in match.group(1).splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip() and not key.startswith((" ", "\t", "-")):
            pairs.append((key.strip(), value.strip()))
        elif line.strip():
            return text, []
    return text[match.end() :], pairs


def _anchor_criteria(html: str) -> str:
    """Give every rendered criterion a stable in-page anchor.

    A reference to "criterion 3" has to survive the comment stream growing
    underneath it, so the anchor is positional in the criteria list rather than
    positional in the document.
    """
    counter = iter(range(1, 10_000))
    return re.sub(r"<li>", lambda _: f'<li id="dw-{next(counter)}">', html)


def _frontmatter_html(pairs: Sequence[tuple[str, str]]) -> str:
    """Render stripped frontmatter as a quiet key-value strip."""
    if not pairs:
        return ""
    rows = "".join(
        f"<dt>{escape_html(key)}</dt><dd>{escape_html(value)}</dd>" for key, value in pairs
    )
    return f'<dl class="frontmatter">{rows}</dl>'


def _lift_verification_modes(text: str) -> tuple[str, bool]:
    """Move a leading ``[behavioral]`` marker to the end of its criterion.

    The chip is secondary information: it says how a criterion is verified, not
    what it requires, so it belongs after the text rather than in front of it.
    Sentinels already present in the source are stripped first so stored content
    cannot manufacture a chip.
    """
    cleaned = _SENTINEL_RE.sub("", text)
    if "[" not in cleaned:
        return cleaned, False
    found = False
    out: list[str] = []
    for line in cleaned.split("\n"):
        match = _MODE_RE.match(line)
        if match and match.group("rest").strip():
            found = True
            out.append(
                f"{match.group('lead')}{match.group('rest')}"
                f"{_CHIP_OPEN}{match.group('mode')}{_CHIP_CLOSE}"
            )
        else:
            out.append(line)
    return "\n".join(out), found


def _pretty_json(text: str) -> str:
    """Pretty-print JSON for display, falling back to the raw text."""
    import json

    try:
        return json.dumps(json.loads(text), indent=2, ensure_ascii=False)
    except ValueError:
        return text


# --------------------------------------------------------------------------
# Document shell
# --------------------------------------------------------------------------


def _document(*, title: str, body: str, root_attrs: str = "") -> str:
    """Wrap rendered body markup in a complete, self-contained document.

    Nothing here references the network. ``color-scheme`` and the paired
    ``theme-color`` values keep browser chrome in step with the page, so a
    dark-mode phone never flashes white.
    """
    # Placed before the first inline <script> so it governs both of them. The
    # static artifact has no response headers, so this <meta> is the only place
    # a file:// page carries a CSP at all; the served page sends the identical
    # policy as a header too.
    csp = escape_html(CONTENT_SECURITY_POLICY)
    return (
        "<!DOCTYPE html>\n"
        f'<html lang="en"{root_attrs}>\n<head>\n'
        '<meta charset="utf-8">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{csp}">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1, '
        'viewport-fit=cover">\n'
        '<meta name="color-scheme" content="light dark">\n'
        '<meta name="theme-color" content="#fbfaf8" media="(prefers-color-scheme: light)">\n'
        '<meta name="theme-color" content="#17171a" media="(prefers-color-scheme: dark)">\n'
        '<meta name="referrer" content="no-referrer">\n'
        f"<title>{escape_html(title)}</title>\n"
        f"<script>{THEME_BOOT_JS}</script>\n"
        f"<style>{PAGE_CSS}</style>\n"
        "</head>\n<body>\n"
        '<a class="skip" href="#main">Skip to content</a>\n'
        f"{body}\n"
        f"<script>{PAGE_JS}</script>\n"
        "</body>\n</html>\n"
    )


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------


def render_task_page(
    task: TaskViewModel,
    links: LinkResolver,
    *,
    attachments_policy: AttachmentPolicy | None = None,
    known_task_ids: Iterable[str] | None = None,
) -> str:
    """Render one task as a complete, self-contained HTML document.

    ``links`` decides where every destination lives and whether it exists at
    all; ``attachments_policy`` decides what an attachment may show and
    supplies its content. Without a policy, attachments render as headers with
    download actions, which is the correct result for a caller that cannot read
    blobs.

    ``known_task_ids`` is the set a bare task ID in prose may link to. It
    defaults to the neighborhood present in ``task``, so a false positive
    degrades to plain text instead of a dead link.
    """
    page = _TaskPage(
        task,
        links,
        attachments_policy or MetadataAttachmentPolicy(),
        known_task_ids,
    )
    return page.render()


def render_index_page(
    links: LinkResolver,
    *,
    focus: IndexRow | None = None,
    recent: Sequence[IndexRow] = (),
    results: Sequence[IndexRow] | None = None,
    query: str = "",
    heading: str = "bloon",
) -> str:
    """Render the index: Focus, Recent, and a search form.

    One column of lists. The four-column Focus/Recent/Queue/Ready dashboard is
    cut: queue and ready are work-surface concepts, and four dense columns is
    the worst possible phone screen.
    """
    search = links.search_href()
    parts = [
        '<main id="main" class="wrap"><div class="layout"><div class="col-main">',
        f'<h1 class="title">{escape_html(heading)}</h1>',
    ]
    if search:
        parts.append(
            f'<form class="big-search" role="search" method="get" action="{escape_html(search)}">'
            '<label class="vh" for="q">Search tasks</label>'
            f'<input id="q" type="search" name="q" placeholder="Search tasks" '
            f'value="{escape_html(query)}">'
            '<button type="submit">Search</button></form>'
        )

    def _list(anchor: str, label: str, rows: Sequence[IndexRow], empty: str) -> str:
        body = "".join(_index_row(links, row) for row in rows)
        inner = (
            f'<ul class="index-list">{body}</ul>'
            if rows
            else f'<p class="empty">{escape_html(empty)}</p>'
        )
        return (
            f'<section class="section" id="{anchor}">'
            f'<h2 class="section-label">{escape_html(label)}</h2>{inner}</section>'
        )

    if results is not None:
        parts.append(
            _list(
                "results",
                f"Results for {query}" if query else "Results",
                results,
                "No matching tasks.",
            )
        )
    else:
        if focus is not None:
            parts.append(_list("focus", "Focus", [focus], ""))
        parts.append(_list("recent", "Recent", recent, "No recent tasks."))

    parts.append("</div></div></main>")
    topbar = (
        '<header class="topbar"><nav class="crumbs" aria-label="Breadcrumb">'
        f'<span class="crumb-cur">{escape_html(heading)}</span></nav>'
        '<button type="button" class="bar-btn theme-toggle" aria-label="Switch color theme">'
        f'<span aria-hidden="true">{GLYPHS["theme"]}</span></button></header>'
    )
    return _document(title=heading, body=topbar + "".join(parts))


def _index_row(links: LinkResolver, row: IndexRow) -> str:
    bucket = row.status.bucket.value.replace("_", "-")
    title = escape_html(row.title)
    if row.note:
        title += f'<span class="row-note">{escape_html(row.note)}</span>'
    inner = (
        f'<span class="g g-{bucket}" aria-hidden="true">{escape_html(row.status.glyph)}</span>'
        f'<span class="row-id">{escape_html(row.id)}</span>'
        f'<span class="row-title">{title}</span>'
    )
    if row.project:
        inner += f'<span class="row-kind">{escape_html(row.project)}</span>'
    inner += f'<span class="row-status">{escape_html(row.status.text)}</span>'
    href = links.task_href(row.id)
    if href:
        return f'<li><a class="row" href="{escape_html(href)}">{inner}</a></li>'
    return f'<li><span class="row inert">{inner}</span></li>'


def render_not_found(task_id: str, links: LinkResolver | None = None) -> str:
    """A readable 404 body. Never a stack trace, never a blank page."""
    search = links.search_href() if links else None
    body = [
        '<main id="main" class="wrap"><div class="layout"><div class="col-main">',
        '<h1 class="title">Not found</h1>',
        f'<p class="empty">No task {escape_html(task_id)} in this database.</p>',
    ]
    if search:
        body.append(f'<p><a href="{escape_html(search)}">Search for it</a></p>')
    body.append("</div></div></main>")
    topbar = (
        '<header class="topbar"><nav class="crumbs" aria-label="Breadcrumb">'
        f'<span class="crumb-cur">{escape_html(task_id)}</span></nav>'
        '<button type="button" class="bar-btn theme-toggle" aria-label="Switch color theme">'
        f'<span aria-hidden="true">{GLYPHS["theme"]}</span></button></header>'
    )
    return _document(title=f"{task_id} not found", body=topbar + "".join(body))
