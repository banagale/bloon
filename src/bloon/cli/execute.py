"""Read workflow settings for the ready and execute skills."""

import json
import re

import click

from bloon.cli.decompose_units import closing_specs
from bloon.cli.main import main
from bloon.config import get_execute_settings


@main.command("execute-settings")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def execute_settings(json_output: bool) -> None:
    """Show design, implementation, review, and landing settings for this directory."""
    settings = get_execute_settings()
    review = settings["review"]
    if review["source"] == "default":
        review["closing_titles"] = [
            spec["title"]
            for spec in closing_specs()
            if spec["kind"] == "review"
            and re.search(r"(?<![\w/])/[a-zA-Z][\w:-]*(?=$|[\s`),.;])", spec["title"])
        ]

    if json_output:
        click.echo(json.dumps(settings, indent=2))
        return

    for name, setting in settings.items():
        value = setting.get("model", setting.get("workflow", setting.get("value")))
        if isinstance(value, list):
            value = ", ".join(value)
        model_prefix = "model " if "model" in setting else ""
        click.echo(f"{name}: {model_prefix}{value} ({setting['source']})")
    for title in review.get("closing_titles", []):
        click.echo(f"configured closing review title: {title}")
