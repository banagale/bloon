"""Bloon CLI entry point."""

from bloon.cli.main import main

# Import the legacy module to register all commands on the main group
# This module decorates commands onto the imported `main` group
import bloon._legacy_cli  # noqa: F401

__all__ = ["main"]
