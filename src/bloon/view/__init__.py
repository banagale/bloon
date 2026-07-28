"""Presentation layer for bloon's reading surfaces.

This subpackage is deliberately not imported by ``bloon.cli`` at startup. The
CLI entry point must keep working when the rendering stack is unavailable, so
every module here is imported lazily by the command that needs it.

Nothing in this package writes to the database. Connections are opened
read-only (see :func:`bloon.view.payload.open_readonly`).
"""
