"""Bloon CLI entry point."""

# Import command modules to register commands on the main group
# Each module decorates commands onto the imported `main` group
# fmt: off
# ruff: noqa: I001
import bloon.cli.attachments  # noqa: F401
import bloon.cli.bootstrap  # noqa: F401
import bloon.cli.cloud  # noqa: F401
import bloon.cli.doctor  # noqa: F401
import bloon.cli.execute  # noqa: F401
import bloon.cli.focus  # noqa: F401
import bloon.cli.gather  # noqa: F401
import bloon.cli.history  # noqa: F401
import bloon.cli.hooks  # noqa: F401
import bloon.cli.logs  # noqa: F401
import bloon.cli.maintenance  # noqa: F401
import bloon.cli.merge_conflicts  # noqa: F401
import bloon.cli.init  # noqa: F401  # After maintenance to override old init
import bloon.cli.projects  # noqa: F401
import bloon.cli.queue  # noqa: F401
import bloon.cli.read  # noqa: F401
import bloon.cli.sessions  # noqa: F401
import bloon.cli.skills  # noqa: F401
import bloon.cli.status  # noqa: F401
import bloon.cli.summary  # noqa: F401
import bloon.cli.tasks  # noqa: F401
import bloon.cli.view  # noqa: F401
# fmt: on
from bloon.cli.main import main

__all__ = ["main"]
