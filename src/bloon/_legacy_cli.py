"""Bloon CLI legacy module - kept for backward compatibility.

All commands have been extracted to the cli/ package:
- cli/tasks.py - Task management commands
- cli/sessions.py - Session tracking commands
- cli/projects.py - Project management commands
- cli/attachments.py - Attachment commands
- cli/focus.py - Focus commands
- cli/hooks.py - Hook commands
- cli/maintenance.py - Maintenance commands

This file can be removed once all imports are confirmed working.
"""

from bloon.cli.main import main

if __name__ == "__main__":
    main()
