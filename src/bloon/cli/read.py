"""``bloon read`` - the terminal reading surface.

Reaching a task's canonical brief used to take four commands and a content
hash: ``show``, ``attachment list``, ``attachment export``, then an editor.
This command is the whole task in one screen, and ``--markdown`` is the whole
task in one paste.

Everything in :mod:`bloon.view` is imported inside the command body, never at
module import time. ``bloon.view.payload`` pulls in the database accessors and
``bloon.cli.common``; dragging that stack into general CLI startup would make
every unrelated command pay for the reading surface, and would let a viewer
dependency break commands that have nothing to do with it.
"""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING, NoReturn

import click
from rich.console import Console
from rich.markdown import Markdown
from rich.text import Text

from bloon.cli.common import error_console
from bloon.cli.main import main

if TYPE_CHECKING:  # pragma: no cover - typing only
    from bloon.view.markdown_out import Section
    from bloon.view.model import AttachmentView, TaskViewModel

#: Terminal style per status bucket, keyed by the bucket's value so this module
#: never imports the view stack at load time. Chosen to survive both light and
#: dark terminal backgrounds, and always paired with the bucket's glyph.
STATUS_STYLES: dict[str, str] = {
    "open": "bold",
    "in_progress": "bold blue",
    "blocked": "bold red",
    "done": "bold green",
    "dropped": "dim",
    "unknown": "bold yellow",
}

#: git's own default. ``R`` keeps the styling the pager was given, ``F`` skips
#: paging output that already fits, ``X`` leaves the screen alone afterwards.
PAGER_LESS_DEFAULT = "FRX"


def _fail(message: str) -> NoReturn:
    """Report an actionable error on stderr and exit non-zero, never a trace."""
    error_console.print(f"[red]{message}[/red]")
    sys.exit(1)


def _strip(text: str | None) -> str:
    """Neutralize terminal control sequences in untrusted task content.

    Imported lazily: :mod:`bloon.view.safety` pulls in mistune and the view
    assets, and this command file is imported at every CLI startup. Comments,
    titles, and attachment text are agent-authored and may carry a raw ESC or
    an OSC 52 clipboard-write payload; this is the output boundary that removes
    it before anything reaches the terminal.
    """
    from bloon.view.safety import strip_terminal_sequences

    return strip_terminal_sequences(text)


def _write(emit) -> None:
    """Run an output callable, tolerating a reader that closed the pipe.

    ``bloon read <id> --markdown | head`` is a normal invocation, and it must
    not end in a BrokenPipeError traceback. Redirecting the fd to /dev/null
    stops the interpreter's final flush from complaining as well.
    """
    try:
        emit()
    except BrokenPipeError:
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except OSError:  # pragma: no cover - defensive
            pass
        sys.exit(0)


def _render_identity(console: Console, tv: TaskViewModel) -> None:
    console.print(Text(_strip(tv.id), style="dim"))
    console.print(Text(_strip(tv.title), style="bold"))

    line = Text()
    line.append(
        f"{tv.status.glyph} {_strip(tv.status.text)}",
        style=STATUS_STYLES.get(tv.status.bucket.value, "bold yellow"),
    )
    line.append("   ")
    line.append(_strip(tv.priority.label), style="bold")
    line.append(f"   {_strip(tv.project)}", style="dim")
    console.print(line)


def _render_activity(console: Console, tv: TaskViewModel, section: Section) -> None:
    console.rule(style="dim")
    console.print(Text(section.title or "Activity", style="bold"))

    if not tv.comments:
        console.print()
        console.print(Text("No activity recorded.", style="dim italic"))
        return

    from bloon.view.markdown_out import comment_label

    for comment in tv.comments:
        console.print()
        if comment.is_checkpoint:
            # Bookkeeping is real history and is never dropped, but it must not
            # compete with prose, so it stays muted and unrendered.
            console.print(Text(_strip(comment_label(comment)), style="dim"))
            console.print(Text(_strip(comment.body.strip()), style="dim"))
        else:
            console.print(Text(_strip(comment_label(comment)), style="bold cyan"))
            body = _strip(comment.body.strip())
            if body:
                console.print(Markdown(body))


def _render_rich(console: Console, tv: TaskViewModel, sections: list[Section]) -> None:
    """Render the document through rich.

    Deliberately calm: two rules, bold section headings, and markdown only for
    prose bodies. This is a reading surface, so anything that draws attention to
    the frame is drawing it away from the text.
    """
    _render_identity(console, tv)

    for section in sections:
        if section.key == "identity":
            console.print()
            console.print(Markdown(_strip(section.body)))
            console.rule(style="dim")
            continue
        if section.key == "activity":
            _render_activity(console, tv, section)
            continue

        console.print()
        console.print(Text(_strip(section.title or ""), style="bold"))
        console.print()
        console.print(Markdown(_strip(section.body)))

    if tv.snapshot_at:
        console.print()
        console.print(Text(f"Read {tv.snapshot_display}", style="dim"))


@main.command()
@click.argument("target", required=False)
@click.option(
    "--markdown",
    "as_markdown",
    is_flag=True,
    help="Emit raw markdown to stdout: no pager, no styling, pipeable.",
)
@click.option(
    "--include-claim",
    is_flag=True,
    help="With --markdown, include the claiming machine, session and agent "
    "(omitted by default so a pasted task does not leak the machine name).",
)
@click.option(
    "--global",
    "scope_global",
    is_flag=True,
    help="Widen 'latest' to every project instead of the detected one.",
)
@click.option("-p", "--project", help="Scope 'latest' to a named project.")
@click.option("--no-pager", is_flag=True, help="Print directly instead of paging.")
def read(
    target: str | None,
    as_markdown: bool,
    include_claim: bool,
    scope_global: bool,
    project: str | None,
    no_pager: bool,
) -> None:
    """Read a task: its state, brief, criteria, and activity, in one place.

    \b
    TARGET is a task ID or one of:
      latest    most recently created task in the detected project
      focus     the currently focused task (the default)
      parent    the immediate parent of the focus task
      umbrella  same as parent
      root      the topmost ancestor of the focus task

    \b
    Examples:
      bloon read                      # the focused task
      bloon read bl-152
      bloon read latest --global
      bloon read bl-152 --markdown    # paste the whole task into a session
    """
    from bloon.config import get_db_path
    from bloon.db import get_attachment_content
    from bloon.view.markdown_out import build_sections, render_task_markdown
    from bloon.view.payload import ViewDatabaseError, build_task_view, readonly_snapshot
    from bloon.view.resolve import TargetResolutionError, resolve_target

    db_path = get_db_path()
    tv: TaskViewModel | None = None
    document = ""
    sections: list[Section] = []

    try:
        with readonly_snapshot(db_path) as conn:
            resolved = resolve_target(conn, target, scope_global=scope_global, project=project)
            tv = build_task_view(conn, resolved.task_id, db_path)
            if tv is None:  # pragma: no cover - resolve_target already proved it exists
                _fail(f"Task {resolved.task_id} could not be read.")

            def load_content(attachment: AttachmentView) -> bytes | None:
                try:
                    return get_attachment_content(conn, attachment.hash, db_path)
                except Exception:
                    # A missing external file or an unreadable blob degrades to
                    # "content unavailable"; it never fails the whole read.
                    return None

            # Attachment content is read lazily, so the document has to be
            # assembled inside the snapshot to come from one consistent read.
            if as_markdown:
                document = render_task_markdown(
                    tv, load_content=load_content, include_claim=include_claim
                )
            else:
                sections = build_sections(tv, load_content=load_content)
    except TargetResolutionError as exc:
        _fail(str(exc))
    except ViewDatabaseError as exc:
        _fail(f"{exc}\nRun `bloon list` once to create it, or check ~/.config/bloon/config.yaml.")

    # Output happens after the read transaction has closed. A pager can sit
    # open for minutes, and a rollback-journal read transaction holds a SHARED
    # lock the whole time it is open, which would stall every writer.
    if as_markdown:
        # Strip terminal control sequences even from the pipeable markdown: the
        # common consumer is another terminal (`bloon read --markdown | less`,
        # or pasting into an agent session that echoes it), so an OSC 52 payload
        # must not survive the emit boundary.
        safe_document = _strip(document)
        _write(lambda: click.echo(safe_document, nl=False))
        return

    console = Console()
    if no_pager or not console.is_terminal:
        _write(lambda: _render_rich(console, tv, sections))
        return

    os.environ.setdefault("LESS", PAGER_LESS_DEFAULT)
    _write(lambda: _page(console, tv, sections))


def _page(console: Console, tv: TaskViewModel, sections: list[Section]) -> None:
    with console.pager(styles=True):
        _render_rich(console, tv, sections)
