#!/bin/bash
# Bloon git post-commit hook
# Logs commits to the currently focused task
#
# Install via: bloon hooks install --git
# The installer writes a wrapper so this script can source its sibling library.

# Version marker - synced with bloon Python package
set -e

source "$(dirname "${BASH_SOURCE[0]}")/bloon-focus-lib.sh"

TASK_ID=$(bloon_focus_read "$PWD")
if [ -z "$TASK_ID" ]; then
    # No task focused, nothing to log
    exit 0
fi

# Get commit info
COMMIT_HASH=$(git rev-parse HEAD 2>/dev/null)
COMMIT_SHORT=$(git rev-parse --short HEAD 2>/dev/null)
COMMIT_MSG=$(git log -1 --pretty=%s 2>/dev/null)
BRANCH=$(git rev-parse --abbrev-ref HEAD 2>/dev/null)

if [ -z "$COMMIT_HASH" ]; then
    # Not in a git repo or commit failed
    exit 0
fi

# Log the commit to bloon as a checkpoint
# Use checkpoint event type with commit details in the note
NOTE="Commit $COMMIT_SHORT: $COMMIT_MSG"

# Record locally: neither sync nor a missing optional cloud client may drop it.
export BLOON_AUTO_SYNC=0 BLOON_SUPPRESS_CLOUD_WARN=1

# Check if bloon is available
if ! command -v bloon &> /dev/null; then
    # Try uv run bloon
    if command -v uv &> /dev/null; then
        uv run bloon checkpoint "$TASK_ID" "$NOTE" --json 2>/dev/null || true
    fi
else
    bloon checkpoint "$TASK_ID" "$NOTE" --json 2>/dev/null || true
fi

exit 0
