"""Bloon CLI main group definition."""

import importlib.util
import os
import sys
import warnings
from difflib import get_close_matches
from pathlib import Path

import click

from bloon import __version__


def _check_cloud_available(*, json_output: bool) -> None:
    """Report a configured cloud with a missing Valt package before dispatch.

    Catches the silent-degradation case where a manual tool reinstall omits
    the local Valt SDK, leaving cloud config in place but no sync client.
    Without this warning, writes accumulate locally and never reach the server.

    BLOON_SUPPRESS_CLOUD_WARN=1 bypasses this check.
    """
    if os.environ.get("BLOON_SUPPRESS_CLOUD_WARN") == "1":
        return
    try:
        cloud_config = Path.home() / ".config" / "bloon" / "cloud.json"
        if not cloud_config.exists():
            return
        if importlib.util.find_spec("valt") is not None:
            return
    except Exception:
        return

    message = (
        f"Bloon cloud is configured at {cloud_config} but the 'valt' package is not installed."
    )
    hint = "Install Valt with: uv tool install bloon --with valt-sync --force"
    if json_output:
        from bloon.cli.common import fail

        fail(message, json_output=True, extra={"hint": hint})
    click.secho(
        f"WARNING: {message} Writes are going to the local DB only.\n"
        f"{hint}\nSuppress this warning with BLOON_SUPPRESS_CLOUD_WARN=1.",
        fg="red",
        err=True,
    )


def _log_cli_error(
    args: list[str] | None,
    error_message: str,
    exit_code: int = 1,
    exception_type: str | None = None,
) -> None:
    """Log an error to the bloon error log.

    Imports lazily to avoid circular imports at module load time.
    Silently ignores any failures so error logging never breaks the CLI.
    """
    try:
        from bloon.cli.common import log_error

        command = " ".join(args) if args else "unknown"
        log_error(
            command=command,
            error_message=error_message,
            exit_code=exit_code,
            exception_type=exception_type,
        )
    except Exception:
        pass  # Never let error logging break the CLI


def _raise_json_error_if_requested(json_output: bool, exc: click.ClickException) -> None:
    """Under --json, report a Click error as the shared JSON error shape on stderr.

    Usage errors (bad values, missing arguments) are raised by Click itself, so
    they bypass ``fail()``. Re-emit them here so a ``--json`` caller always gets
    one JSON document on stderr and nothing on stdout.
    """
    if not json_output:
        return
    from bloon.cli.common import fail

    fail(exc.format_message(), json_output=True, exit_code=exc.exit_code)


def _before_separator(tokens: list[str]) -> list[str]:
    """Tokens before a ``--`` separator, which Click never parses as options."""
    return tokens[: tokens.index("--")] if "--" in tokens else tokens


def _probe_command_args(command, ctx, args):
    """Parse without callbacks and recover option flags after a syntax error."""
    parser = command.make_parser(ctx)
    malformed = False
    tokens = args
    while True:
        unparsed = list(tokens)
        try:
            options, remaining, order = parser.parse_args(unparsed)
            return options, remaining, order, malformed
        except (click.NoSuchOption, click.BadOptionUsage) as exc:
            malformed = True
            if isinstance(exc, click.NoSuchOption) and not isinstance(command, click.Group):
                # The recovery parse can skip unknown options while still
                # consuming known option values, including in short bundles.
                parser.ignore_unknown_options = True
                continue
            # Click consumes the offending token before raising. Omit it
            # from the probe only. Dispatch still receives the original argv.
            rejected = len(tokens) - len(unparsed) - 1
            tokens = tokens[:rejected] + tokens[rejected + 1 :]
        except click.UsageError:
            return {}, [], [], True


class UniqueGroup(click.Group):
    """Reject a second registration under an existing command name."""

    group_class = type

    def add_command(self, cmd: click.Command, name: str | None = None) -> None:
        name = name or cmd.name
        if name in self.commands:
            raise ValueError(f"Duplicate command {name!r} in group {self.name!r}")
        super().add_command(cmd, name)


class AliasedGroup(UniqueGroup):
    """Click group that supports command aliases for AI-friendly usage.

    Bloon's CLI is designed for AI agents as primary operators. This means:
    - Accept common command variations that AIs naturally try
    - Provide helpful error messages that guide to correct usage
    - Point to /bloon skill for comprehensive command reference
    """

    group_class = UniqueGroup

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
        "undo": "revert",
        "changes": "history",
        "rm": "delete",
        "remove": "delete",
        # Status variations
        "blocked-by": "blocked",
        "blockers": "blocked",
        # Tree visualization
        "roadmap": "tree",
        # Suggest variations
        "next": "suggest",
        # Reading surfaces. `view` renders a static HTML artifact and opens it;
        # these are the verbs an AI reaches for when the user says "open it".
        "open": "view",
        "web": "view",
        "browse": "view",
        "preview": "view",
        # `read` renders in the terminal.
        "cat": "read",
    }

    _AUTO_SYNC_EXCLUDED = {
        "cloud",
        "execute-settings",
        # Internal lifecycle handlers stay local: neither sync nor a missing
        # optional cloud client may stop a session from being registered.
        "hook",
        "read",
        "view",
        "serve",
        "cat",
        "open",
        "web",
        "browse",
        "preview",
        "--help",
        "-h",
        "--version",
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

    @staticmethod
    def _get_cli_args(ctx) -> list[str]:
        """Extract CLI args from the Click context.

        Works both in normal CLI usage and in test contexts (CliRunner)
        where sys.argv does not reflect the actual bloon arguments.

        In the group's invoke(), ctx.protected_args holds the subcommand
        name and ctx.args holds remaining unparsed tokens.
        """
        # protected_args is the reliable way to get the subcommand name
        # from a Group context in Click 8.x. Suppress deprecation warning
        # since this is the documented pattern until Click 9.
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                parts = list(ctx.protected_args) + list(ctx.args)
            if parts:
                return parts
        except Exception:
            pass

        # Fallback to sys.argv if it looks like a bloon invocation
        if len(sys.argv) > 1:
            prog = sys.argv[0]
            if "bloon" in prog or prog.endswith("__main__.py"):
                return sys.argv[1:]

        return ["unknown"]

    def _parse_invocation(self, ctx, args):
        """Resolve the command path and its parsed options without running callbacks.

        Walks the groups as Click does, expanding aliases and honouring each
        command's own option values and ``--`` separator, so a token is only an
        option when Click would parse it as one.

        Returns:
            The canonical command path, its leaf command's parsed option values
            keyed by parameter name, whether that command was given ``--json``,
            whether help was requested, and whether the syntax was malformed.
        """
        path: list[str] = []
        options: dict = {}
        json_output = False
        help_requested = False
        malformed = False
        group, parent, remaining = self, ctx, list(args)
        while remaining:
            name, *rest = remaining
            if group is self and name not in self.commands and name in self.ALIASES:
                # Resolve aliases without adding their help epilog during this probe.
                name, *target = self.ALIASES[name].split()
                rest = target + rest
            command = click.Group.get_command(group, parent, name)
            if command is None:
                # Click reports the unknown command; choose its error format
                # from the tokens it would otherwise have parsed as options.
                json_output = json_output or "--json" in _before_separator(rest)
                malformed = True
                break
            path.append(name)
            settings = {**command.context_settings, "resilient_parsing": False}
            parent = command.context_class(command, info_name=name, parent=parent, **settings)
            json_params = [p.name for p in command.params if "--json" in getattr(p, "opts", ())]
            options, remaining, order, invalid_options = _probe_command_args(command, parent, rest)
            malformed = (
                malformed or invalid_options or bool(remaining and not parent.allow_extra_args)
            )
            json_output = json_output or any(options.get(param) for param in json_params)
            if command.get_help_option(parent) in order:
                help_requested = True
            if not isinstance(command, click.Group):
                break
            group = command
        return path, options, json_output, help_requested, malformed

    def parse_args(self, ctx, args):
        # Errors in root options occur before invoke(). Recover the format
        # from the original arguments, since Click consumes its input list.
        original = list(args)
        try:
            return super().parse_args(ctx, args)
        except click.UsageError as exc:
            _, remaining, _, _ = _probe_command_args(self, ctx, original)
            _, _, json_output, _, _ = self._parse_invocation(ctx, remaining)
            _raise_json_error_if_requested(json_output, exc)
            raise

    def invoke(self, ctx):
        """Override invoke to catch and log errors during command execution.

        Logs:
        - Click usage errors (bad arguments, missing params)
        - Unhandled exceptions (crashes)
        - sys.exit() with non-zero codes

        Does NOT log:
        - Normal exits (SystemExit(0), click.exceptions.Exit)
        - Keyboard interrupts (click.Abort)
        """
        args = self._get_cli_args(ctx)
        path, options, json_output, help_requested, malformed = self._parse_invocation(ctx, args)
        # Argument types (TASK_ID) read this to keep notes off --json output.
        ctx.meta["bloon.json_output"] = json_output
        command = path[0] if path else (args[0] if args else "unknown")
        typed = args[0] if args else "unknown"
        # Rename reconciles and drains explicitly because it stamps many task rows.
        # An init preview must not pull or push, so it is excluded before dispatch.
        auto_sync = (
            command not in self._AUTO_SYNC_EXCLUDED
            and typed not in self._AUTO_SYNC_EXCLUDED
            and not help_requested
            and not malformed
            and path[:2] != ["project", "rename"]
            and not (path == ["init"] and options.get("dry_run"))
        )
        try:
            if auto_sync:
                _check_cloud_available(json_output=json_output)
                # Import lazily: cloud registers this root group and importing
                # it at module load time would create a circular import.
                try:
                    from bloon.cli.cloud import auto_sync_before

                    auto_sync_before(command)
                except (Exception, SystemExit):
                    pass
            result = super().invoke(ctx)
            if auto_sync:
                try:
                    from bloon.cli.cloud import auto_sync_after

                    auto_sync_after(command)
                except (Exception, SystemExit):
                    pass
            return result
        except click.UsageError as e:
            _log_cli_error(args, str(e.format_message()), exit_code=2, exception_type="UsageError")
            _raise_json_error_if_requested(json_output, e)
            raise
        except (click.Abort, click.exceptions.Exit, KeyboardInterrupt, BrokenPipeError):
            raise  # Normal control flow, not errors
        except click.ClickException as e:
            _log_cli_error(
                args,
                str(e.format_message()),
                exit_code=e.exit_code,
                exception_type=type(e).__name__,
            )
            _raise_json_error_if_requested(json_output, e)
            raise
        except SystemExit as e:
            if e.code and e.code != 0:
                _log_cli_error(
                    args,
                    f"Command exited with code {e.code}",
                    exit_code=e.code if isinstance(e.code, int) else 1,
                    exception_type="SystemExit",
                )
            raise
        except Exception as e:
            _log_cli_error(
                args,
                f"{type(e).__name__}: {e}",
                exit_code=1,
                exception_type=type(e).__name__,
            )
            raise


@click.group(cls=AliasedGroup)
@click.version_option(version=__version__)
def main():
    """Bloon - Cross-project task management CLI."""
