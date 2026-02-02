"""Bloon CLI - Maintenance commands."""

import json
import sys

import click

from bloon.cli.common import (
    console,
    format_size,
    get_db,
)
from bloon.cli.main import main
from bloon.config import get_db_path, init_config
from bloon.db import (
    gc_attachments,
    get_files_dir,
    verify_attachments,
)


@main.command()
def init():
    """Initialize bloon configuration."""
    config_path = init_config()
    console.print(f"Config initialized at [green]{config_path}[/green]")

    # Also ensure DB is created
    get_db()
    console.print(f"Database ready at [green]{get_db_path()}[/green]")


@main.command()
@click.option(
    "--attachments",
    "gc_attachments_flag",
    is_flag=True,
    help="Garbage collect orphaned attachments",
)
@click.option("--dry-run", is_flag=True, help="Show what would be deleted without deleting")
def gc(gc_attachments_flag, dry_run):
    """Garbage collect orphaned data.

    Use --attachments to remove attachments with no task references.
    """
    if not gc_attachments_flag:
        console.print(
            "[yellow]No action specified. "
            "Use --attachments to garbage collect attachments.[/yellow]"
        )
        return

    conn = get_db()
    db_path = get_db_path()

    deleted = gc_attachments(conn, db_path, dry_run=dry_run)

    if not deleted:
        console.print("[dim]No orphaned attachments found[/dim]")
        return

    if dry_run:
        console.print(f"[yellow]Would delete {len(deleted)} orphaned attachment(s):[/yellow]")
    else:
        console.print(f"[green]Deleted {len(deleted)} orphaned attachment(s):[/green]")

    for att in deleted:
        storage = "external" if att.get("external_path") else "database"
        error = att.get("error", "")
        error_str = f" [red]({error})[/red]" if error else ""
        console.print(f"  {att['hash'][:8]} ({format_size(att['size'])}, {storage}){error_str}")


@main.command()
@click.option(
    "--attachments",
    "verify_attachments_flag",
    is_flag=True,
    help="Verify external attachment files exist",
)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def verify(verify_attachments_flag, json_output):
    """Verify data integrity.

    Use --attachments to check that all external attachment files exist on disk.
    """
    if not verify_attachments_flag:
        console.print(
            "[yellow]No action specified. Use --attachments to verify attachment files.[/yellow]"
        )
        return

    conn = get_db()
    db_path = get_db_path()

    missing = verify_attachments(conn, db_path)

    if json_output:
        output = {
            "status": "ok" if not missing else "missing_files",
            "missing_count": len(missing),
            "missing": [
                {
                    "hash": a["hash"],
                    "size": a["size"],
                    "expected_path": str(get_files_dir(db_path) / a["external_path"]),
                }
                for a in missing
            ],
        }
        click.echo(json.dumps(output, indent=2))
        return

    if not missing:
        console.print("[green]All external attachment files verified OK[/green]")
        return

    console.print(f"[red]Missing {len(missing)} external attachment file(s):[/red]")
    files_dir = get_files_dir(db_path)
    for att in missing:
        expected = files_dir / att["external_path"]
        console.print(f"  {att['hash'][:8]} - expected: {expected}")

    sys.exit(1)
