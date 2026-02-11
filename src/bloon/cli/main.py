"""Bloon CLI main group definition."""

from difflib import get_close_matches

import click

from bloon import __version__


class AliasedGroup(click.Group):
    """Click group that supports command aliases for AI-friendly usage.

    Bloon's CLI is designed for AI agents as primary operators. This means:
    - Accept common command variations that AIs naturally try
    - Provide helpful error messages that guide to correct usage
    - Point to /bloon skill for comprehensive command reference
    """

    # Aliases for commands AIs commonly try
    # Format: "guessed_name": "actual_command" or "actual_command subcommand"
    ALIASES = {
        # Plural forms → list subcommands or singular equivalents
        "projects": "project list",
        "attachments": "attachment list",
        "sessions": "session list",
        "comments": "comment",
        # Common alternative names
        "tasks": "list",
        "ls": "list",
        "issues": "list",
        "todos": "list",
        # Singular/plural variations
        "subtask": "subtasks",
        "phase": "phases",
        # Annotation variations
        "note": "comment",
        "notes": "comment",
        # Action variations
        "complete": "done",
        "finish": "done",
        "close": "done",
        "create": "add",
        "new": "add",
        "update": "edit",
        "modify": "edit",
        "rm": "delete",
        "remove": "delete",
        # Status variations
        "blocked-by": "blocked",
        "blockers": "blocked",
        # Tree visualization
        "roadmap": "tree",
        # Suggest variations
        "next": "suggest",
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
                    target_cmd = subcmd.get_command(ctx, parts[1])
                    canonical = f"{parts[0]} {parts[1]}"
                else:
                    return None
            else:
                target_cmd = click.Group.get_command(self, ctx, alias_target)
                canonical = alias_target

            if target_cmd:
                return self._wrap_with_alias_note(target_cmd, cmd_name, canonical)

        return None

    def _wrap_with_alias_note(self, cmd, alias_name, canonical_name):
        """Wrap a command to show alias info in help."""
        # Add note to epilog
        alias_note = f"\nNote: '{alias_name}' is an alias for 'bloon {canonical_name}'."
        if cmd.epilog:
            cmd.epilog = cmd.epilog + alias_note
        else:
            cmd.epilog = alias_note
        return cmd

    def resolve_command(self, ctx, args):
        """Override to provide helpful error messages for unknown commands."""
        try:
            return super().resolve_command(ctx, args)
        except click.UsageError as e:
            if "No such command" in str(e):
                cmd_name = args[0] if args else "unknown"
                # Build candidate list from real commands + aliases
                candidates = list(self.list_commands(ctx)) + list(self.ALIASES.keys())
                matches = get_close_matches(cmd_name, candidates, n=3, cutoff=0.6)
                hint = ""
                if matches:
                    suggestions = ", ".join(f"'{m}'" for m in matches)
                    hint = f"\nDid you mean: {suggestions}\n"
                raise click.UsageError(
                    f"No such command '{cmd_name}'.\n{hint}\n"
                    f"Tip: Use /bloon to load the correct command reference.\n"
                    f"Run 'bloon --help' for available commands."
                )
            raise


@click.group(cls=AliasedGroup)
@click.version_option(version=__version__)
def main():
    """Bloon - Cross-project task management CLI."""
    pass
