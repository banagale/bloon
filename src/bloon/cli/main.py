"""Bloon CLI main group definition."""

import click

from bloon import __version__


class AliasedGroup(click.Group):
    """Click group that supports command aliases for AI-friendly usage."""

    ALIASES = {
        "projects": "project list",
        "tasks": "list",
        "ls": "list",
    }

    def get_command(self, ctx, cmd_name):
        # Check for direct command first
        cmd = click.Group.get_command(self, ctx, cmd_name)
        if cmd is not None:
            return cmd

        # Check aliases
        if cmd_name in self.ALIASES:
            alias_target = self.ALIASES[cmd_name]
            # Handle multi-word aliases like "project list"
            if " " in alias_target:
                # Return a command that invokes the subcommand
                parts = alias_target.split()
                subcmd = click.Group.get_command(self, ctx, parts[0])
                if subcmd and hasattr(subcmd, "get_command"):
                    return subcmd.get_command(ctx, parts[1])
            return click.Group.get_command(self, ctx, alias_target)

        return None


@click.group(cls=AliasedGroup)
@click.version_option(version=__version__)
def main():
    """Bloon - Cross-project task management CLI."""
    pass
