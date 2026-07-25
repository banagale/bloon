"""``bloon view`` and ``bloon serve`` - the browser reading surfaces.

Two commands, two lifetimes, and no daemon between them:

``bloon view``
    Renders a self-contained HTML file to a private path, opens it, and
    **exits**. No port, no process, works offline, and the file keeps working
    after the command that made it is long gone.

``bloon serve``
    Runs a live server **in the foreground until Ctrl-C**. Nothing is detached,
    nothing is left behind, and there is no route that stops it.

``--served`` bridges them: it uses a server that is already running, and says
so plainly when none is, rather than starting one behind the user's back.

Nothing in :mod:`bloon.view` is imported at module scope. The rendering stack
pulls in the database accessors, the markdown dependency, and the whole
presentation layer; dragging that into CLI startup would make every unrelated
command pay for it, and would let a viewer dependency break commands that have
nothing to do with reading.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import NoReturn
from urllib.parse import quote

import click

from bloon.cli.common import error_console
from bloon.cli.main import main

#: Kept in step with :data:`bloon.view.server.DEFAULT_PORT`, which cannot be
#: imported here without dragging the view stack into CLI startup.
DEFAULT_PORT = 8791

#: Kept in step with :data:`bloon.view.static_out.DEFAULT_RETENTION_DAYS`.
DEFAULT_RETENTION_DAYS = 14


def _fail(message: str) -> NoReturn:
    """Report an actionable error on stderr and exit non-zero, never a trace."""
    error_console.print(f"[red]{message}[/red]")
    sys.exit(1)


def _resolve(target: str | None, *, scope_global: bool, project: str | None) -> str:
    """Resolve a target to one task ID, or exit with a readable message."""
    from bloon.config import get_db_path
    from bloon.view.payload import ViewDatabaseError, readonly_snapshot
    from bloon.view.resolve import TargetResolutionError, resolve_target

    try:
        with readonly_snapshot(get_db_path()) as conn:
            return resolve_target(
                conn, target, scope_global=scope_global, project=project
            ).task_id
    except TargetResolutionError as exc:
        _fail(str(exc))
    except ViewDatabaseError as exc:
        _fail(f"{exc}\nRun `bloon list` once to create it, or check ~/.config/bloon/config.yaml.")


@main.command()
@click.argument("target", required=False)
@click.option("--no-open", is_flag=True, help="Write the page and print its path; no browser.")
@click.option(
    "--print-url",
    is_flag=True,
    help="Print only the path (or URL with --served). Implies --no-open.",
)
@click.option(
    "--link",
    "as_link",
    is_flag=True,
    help="Print a markdown link to the page. Uses a running server if one answers, "
    "otherwise writes the file. Implies --no-open.",
)
@click.option(
    "--served",
    is_flag=True,
    help="Use a server that is already running instead of writing a file.",
)
@click.option("--port", default=DEFAULT_PORT, show_default=True, help="Port --served looks on.")
@click.option("--global", "scope_global", is_flag=True, help="Widen 'latest' to every project.")
@click.option("-p", "--project", help="Scope 'latest' to a named project.")
@click.option("-o", "--output", type=click.Path(), help="Write the page here instead.")
@click.option(
    "--flat",
    is_flag=True,
    help="Render only this task; neighbors render inert instead of being written.",
)
@click.option("--cleanup", is_flag=True, help="Delete old static artifacts and exit.")
@click.option(
    "--older-than",
    type=int,
    default=DEFAULT_RETENTION_DAYS,
    show_default=True,
    metavar="DAYS",
    help="Age threshold for --cleanup. 0 removes every artifact.",
)
def view(
    target: str | None,
    no_open: bool,
    print_url: bool,
    as_link: bool,
    served: bool,
    port: int,
    scope_global: bool,
    project: str | None,
    output: str | None,
    flat: bool,
    cleanup: bool,
    older_than: int,
) -> None:
    """Read a task in a browser.

    Writes a self-contained HTML file and opens it, then exits. No server runs
    and nothing is left behind; the page works offline and keeps working.

    \b
    TARGET is a task ID or one of:
      latest    most recently created task in the detected project
      focus     the currently focused task (the default)
      parent    the immediate parent of the focus task
      umbrella  same as parent
      root      the topmost ancestor of the focus task

    \b
    The page carries the task's own text, its primary attachment rendered
    inline, and raster images embedded in the file. Its parent, children, and
    linked tasks are written alongside it so navigation works; anything further
    out renders as inert text rather than a broken link.

    \b
    Artifacts are private (mode 0600, under ~/.local/state/bloon/view) because
    they contain whole task briefs. They are regenerable, so they can be
    deleted freely:
      bloon view --cleanup                 # drop artifacts older than 14 days
      bloon view --cleanup --older-than 0  # drop all of them

    \b
    Examples:
      bloon view                     # the focused task
      bloon view bl-152
      bloon view latest --global
      bloon view bl-152 --no-open    # write it, print the path
      bloon view bl-152 --served     # use a running `bloon serve`
      bloon view bl-152 --link       # print [bl-152](...) to paste into a reply
    """
    from bloon.view.server import open_in_browser
    from bloon.view.static_out import StaticViewError, cleanup_static, state_dir, write_static_page

    if cleanup:
        if target:
            _fail("--cleanup takes no target. Run `bloon view --cleanup` on its own.")
        removed = cleanup_static(older_than)
        click.echo(
            f"Removed {len(removed)} artifact(s) older than {older_than} day(s) "
            f"from {state_dir()}."
        )
        return

    # Contradictions are refused rather than resolved by precedence. An agent
    # is the usual caller and cannot see which flag quietly won.
    if as_link and print_url:
        _fail("--link and --print-url both choose the output format. Pass one.")
    if served and output:
        _fail("--output writes a file; --served uses a running server. Pass one.")
    if served and flat:
        _fail("--flat controls what gets written; --served writes nothing. Pass one.")

    task_id = _resolve(target, scope_global=scope_global, project=project)
    quiet = print_url or as_link
    open_it = not (no_open or print_url or as_link)

    from bloon.view.server import DEFAULT_HOST, probe_server

    # --link does NOT prefer a running server, and that is the whole point.
    # `bloon serve` is foreground by design, so it stops when its terminal does,
    # while a --link URL is written into a reply for someone to click later. A
    # served link is live but outlives nothing; the file is a snapshot that
    # still opens tomorrow, and the page says how old it is. Durability wins for
    # a link that gets pasted. --served asks for the live URL explicitly.
    use_server = served

    if served and not probe_server(
        DEFAULT_HOST, port, path=f"/{quote(task_id, safe='')}"
    ):
        _fail(
            f"No bloon server on {DEFAULT_HOST}:{port} is serving {task_id}.\n"
            f"A server answering there but running against a different database "
            f"will not have it.\n"
            f"Start one with `bloon serve --port {port}`, or drop --served "
            "to write a static page instead."
        )

    if use_server:
        destination = f"http://{DEFAULT_HOST}:{port}/{task_id}"
    else:
        from bloon.config import get_db_path

        try:
            path = write_static_page(
                task_id, output, db_path=get_db_path(), neighborhood=not flat
            )
        except StaticViewError as exc:
            _fail(str(exc))
        except OSError as exc:
            _fail(f"Could not write the page: {exc}")
        destination = str(path)

    # The path is printed before the browser is touched, so a launch that
    # stalls or fails still leaves the caller with something to open.
    if as_link:
        # A bare filesystem path is not a link. Terminals linkify a file: URI,
        # and as_uri() is what encodes a home directory containing spaces.
        href = destination if use_server else Path(destination).resolve().as_uri()
        click.echo(f"[{task_id}]({href})")
    elif quiet:
        click.echo(destination)
    else:
        click.echo(destination if use_server else f"Wrote {destination}")

    if open_it and not open_in_browser(destination):
        click.echo("No browser was opened. Open the path above yourself.", err=True)


@main.command()
@click.option("--port", default=DEFAULT_PORT, show_default=True, help="Port to listen on.")
@click.option("--open", "open_target", metavar="TARGET", help="Open a task once listening.")
@click.option("--global", "scope_global", is_flag=True, help="Index and search every project.")
@click.option("-p", "--project", help="Scope the index and search to a named project.")
def serve(port: int, open_target: str | None, scope_global: bool, project: str | None) -> None:
    """Serve tasks over http://127.0.0.1 in the foreground until Ctrl-C.

    Read-only, loopback-only, and explicitly foreground: nothing is detached,
    no PID or state file is written, and no route can stop the server. Ctrl-C
    is the shutdown mechanism, and an in-flight response finishes before the
    process exits.

    \b
    Routes:
      /              focus, recent, and a search form
      /<task-id>     one task
      /<task-id>.md  the same task as one markdown document
      /search?q=     titles, descriptions, and comment bodies
      /a/<hash>      an attachment (HTML and SVG always download)

    \b
    Examples:
      bloon serve
      bloon serve --port 9000
      bloon serve --open bl-152
    """
    from bloon.view.server import DEFAULT_HOST, create_server, open_in_browser, run_forever

    if project is None and not scope_global:
        from bloon.config import get_project_from_cwd

        project = get_project_from_cwd()
    if scope_global:
        project = None

    task_id = None
    if open_target:
        task_id = _resolve(open_target, scope_global=scope_global, project=project)

    try:
        server = create_server(DEFAULT_HOST, port, project=project)
    except OSError as exc:
        _fail(
            f"Could not listen on {DEFAULT_HOST}:{port}: {exc}\n"
            "Something is already using that port. It has been left alone; "
            f"stop it yourself, or run `bloon serve --port {port + 1}`."
        )
    except ValueError as exc:
        _fail(str(exc))

    _configure_server_logging()
    scope = f"project {project}" if project else "all projects"
    click.echo(f"bloon view server on {server.url} ({scope}, read-only)")
    click.echo("Ctrl-C to stop.")

    if task_id:
        open_in_browser(f"{server.url}/{task_id}")

    run_forever(server)
    click.echo("Stopped.")


def _configure_server_logging() -> None:
    """Show request lines on stderr while the foreground server runs.

    Only when nothing else has configured logging: a caller that set up its own
    handlers gets to keep them.
    """
    import logging

    logger = logging.getLogger("bloon.view.server")
    if logger.handlers or logging.getLogger().handlers:
        return
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
