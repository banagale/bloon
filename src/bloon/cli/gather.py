"""Bloon CLI - run the packaged /start data-gathering script."""

import subprocess
import sys
from importlib import resources

import click

from bloon.cli.main import main


def gather_script_path() -> str:
    """Return the filesystem path of the start-gather.sh shipped inside the package."""
    return str(resources.files("bloon").joinpath("scripts", "start-gather.sh"))


@main.command(
    name="start-gather",
    context_settings={"ignore_unknown_options": True, "allow_extra_args": True},
)
@click.argument("args", nargs=-1, type=click.UNPROCESSED)
def start_gather(args):
    """Gather /start session data as one JSON document.

    Runs the start-gather.sh script bundled with bloon and prints its JSON
    to stdout (it has no --json flag; the output is always JSON). All
    arguments are passed to the script, so this works the same from a wheel
    install and from an editable checkout.

    \b
    Usage:
        bloon start-gather REPO_ROOT [--bloon] [--worktree] [--project NAME]

    Needs jq. With --worktree, worktree data comes from the commands in
    BLOON_WORKTREE_CONTEXT_CMD (JSON) and BLOON_WORKTREE_STATUS_CMD (text);
    unset, those fields are null.
    """
    result = subprocess.run(
        ["bash", gather_script_path(), *args], capture_output=True, text=True, check=False
    )
    click.echo(result.stdout, nl=False)
    if result.stderr:
        click.echo(result.stderr, nl=False, err=True)
    sys.exit(result.returncode)
