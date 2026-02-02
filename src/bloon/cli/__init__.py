"""Bloon CLI entry point."""

from bloon.cli.main import main

# Import command modules to register commands on the main group
# Each module decorates commands onto the imported `main` group
import bloon.cli.attachments  # noqa: F401
import bloon.cli.focus  # noqa: F401
import bloon.cli.hooks  # noqa: F401
import bloon.cli.maintenance  # noqa: F401
import bloon.cli.projects  # noqa: F401
import bloon.cli.queue  # noqa: F401
import bloon.cli.sessions  # noqa: F401
import bloon.cli.status  # noqa: F401
import bloon.cli.summary  # noqa: F401
import bloon.cli.tasks  # noqa: F401

__all__ = ["main"]
