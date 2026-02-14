"""Bloon CLI - Error log viewing commands."""

import json

import click
from rich.table import Table

from bloon.cli.common import (
    clear_log,
    console,
    get_log_path,
    read_log_entries,
)
from bloon.cli.main import main


@main.command()
@click.option("--tail", "tail_n", default=None, type=int, help="Show last N entries")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("--clear", "clear_flag", is_flag=True, help="Clear log file")
@click.option("--path", "show_path", is_flag=True, help="Show log file location")
def logs(tail_n, json_output, clear_flag, show_path):
    """View error logs.

    Shows recent errors captured by the bloon CLI. Useful for debugging
    command failures and understanding error patterns.

    \b
    Examples:
        bloon logs              # Show last 20 entries
        bloon logs --tail 50    # Show last 50 entries
        bloon logs --json       # JSON output
        bloon logs --clear      # Clear the log file
        bloon logs --path       # Show log file location
    """
    if show_path:
        log_path = get_log_path()
        if json_output:
            click.echo(json.dumps({"path": str(log_path)}))
        else:
            console.print(str(log_path))
        return

    if clear_flag:
        cleared = clear_log()
        if json_output:
            click.echo(json.dumps({"cleared": cleared}))
        else:
            if cleared:
                console.print("[green]Error log cleared[/green]")
            else:
                console.print("[dim]No log file to clear[/dim]")
        return

    # Default to last 20 entries
    limit = tail_n if tail_n is not None else 20
    entries = read_log_entries(limit=limit)

    if json_output:
        click.echo(json.dumps(entries, indent=2))
        return

    if not entries:
        console.print("[dim]No error log entries[/dim]")
        log_path = get_log_path()
        console.print(f"[dim]Log file: {log_path}[/dim]")
        return

    table = Table(title=f"Error Log (last {limit})", show_lines=False)
    table.add_column("Time", style="dim", no_wrap=True)
    table.add_column("Command", style="cyan", no_wrap=True, max_width=30)
    table.add_column("Error", style="red")
    table.add_column("Exit", style="yellow", justify="right")

    for entry in entries:
        timestamp = entry.get("timestamp", "?")
        # Show just date + time (trim microseconds)
        if "T" in timestamp:
            timestamp = timestamp.split("T")[0] + " " + timestamp.split("T")[1][:8]

        command = entry.get("command", "?")
        error = entry.get("error", "?")
        exit_code = str(entry.get("exit_code", "?"))

        table.add_row(timestamp, command, error, exit_code)

    console.print(table)
    console.print(f"[dim]Log file: {get_log_path()}[/dim]")
