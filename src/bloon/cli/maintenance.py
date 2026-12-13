"""Bloon CLI - Maintenance commands."""

import json
import sys

import click
from rich.markup import escape

from bloon.cli.common import (
    console,
    error_console,
    fail,
    format_size,
    get_db,
)
from bloon.cli.main import main
from bloon.config import get_db_path
from bloon.db import (
    gc_attachments,
    get_files_dir,
    verify_attachments,
)


@main.command()
@click.option(
    "--attachments",
    "gc_attachments_flag",
    is_flag=True,
    help="Garbage collect orphaned attachments",
)
@click.option("--dry-run", is_flag=True, help="Show what would be deleted without deleting")
@click.option("--json", "json_output", is_flag=True, help="Output deletion results as JSON")
def gc(gc_attachments_flag, dry_run, json_output):
    """Garbage collect orphaned data.

    Use --attachments to remove attachments with no task references.
    Reports successful deletions and individual failures. Exits nonzero if
    any deletion fails.
    """
    if not gc_attachments_flag:
        hint = "Use --attachments to garbage collect attachments."
        if json_output:
            click.echo(json.dumps({"status": "no_action", "hint": hint}, indent=2))
        else:
            console.print(f"[yellow]No action specified. {hint}[/yellow]")
        return

    conn = get_db()
    db_path = get_db_path()

    deleted, failed = gc_attachments(conn, db_path, dry_run=dry_run)

    if json_output:

        def entry(att):
            return {
                "hash": att["hash"],
                "size": att["size"],
                "storage": "external" if att["external_path"] else "database",
            }

        action = "would_delete" if dry_run else "deleted"
        report = {
            f"{action}_count": len(deleted),
            action: [entry(att) for att in deleted],
            "failed_count": len(failed),
            "failed": [{**entry(att), "error": att["error"]} for att in failed],
        }
        if failed:
            fail(f"Failed to delete {len(failed)} attachment(s)", extra=report)
        click.echo(json.dumps(report, indent=2))
        return

    if not deleted and not failed:
        console.print("[dim]No orphaned attachments found[/dim]")
        return

    if dry_run:
        console.print(f"[yellow]Would delete {len(deleted)} orphaned attachment(s):[/yellow]")
    elif deleted:
        console.print(f"[green]Deleted {len(deleted)} orphaned attachment(s):[/green]")

    for att in deleted:
        storage = "external" if att.get("external_path") else "database"
        console.print(f"  {att['hash'][:8]} ({format_size(att['size'])}, {storage})")

    if failed:
        error_console.print(f"[red]Failed to delete {len(failed)} attachment(s):[/red]")
        for att in failed:
            error_console.print(f"  {att['hash'][:8]}: {escape(att['error'])}")
        sys.exit(1)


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
    Without --attachments, JSON output reports the status "no_action".
    """
    if not verify_attachments_flag:
        hint = "Use --attachments to verify attachment files."
        if json_output:
            click.echo(json.dumps({"status": "no_action", "hint": hint}, indent=2))
        else:
            console.print(f"[yellow]No action specified. {hint}[/yellow]")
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
