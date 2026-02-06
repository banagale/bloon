#!/bin/bash
# Bloon SessionEnd Hook
# Marks a session as ended (best effort - may not fire on context exhaustion)
#
# IMPORTANT: This hook may NOT fire if Claude runs out of context.
# For crash recovery, use bloon-checkpoint.sh to save state incrementally.
#
# Installation:
# Run: bloon hooks install
# Or for global hooks: bloon hooks install --global

# Version marker - synced with bloon Python package
BLOON_HOOKS_VERSION="0.1.0"

set -e

# Read JSON input from stdin
INPUT=$(cat)

# Extract session_id
SESSION_ID=$(echo "$INPUT" | jq -r '.session_id // empty')

if [ -z "$SESSION_ID" ]; then
    exit 0
fi

# End the session
# We don't have context % or cost at session end (that comes from status line)
bloon session end "$SESSION_ID" --json 2>/dev/null || true

exit 0
