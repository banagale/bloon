#!/bin/bash
# Bloon PreCompact hook
# Forces a checkpoint before context compaction to preserve progress
#
# Input (JSON on stdin):
#   session_id, transcript_path, cwd, trigger (manual|auto)
#
# Install via: bloon hooks install

# Version marker - synced with bloon Python package
BLOON_HOOKS_VERSION="0.1.0"

set -e

source "$(dirname "${BASH_SOURCE[0]}")/bloon-focus-lib.sh"

# Read JSON input
INPUT=$(cat)

# Extract fields
SESSION_ID=$(echo "$INPUT" | jq -r '.session_id // empty')
TRIGGER=$(echo "$INPUT" | jq -r '.trigger // "auto"')

CWD=$(echo "$INPUT" | jq -r '.cwd // empty')
TASK_ID=$(bloon_focus_read "$CWD")
if [ -z "$TASK_ID" ]; then
    # No task focused, nothing to log
    exit 0
fi

# Create checkpoint note with trigger type
if [ "$TRIGGER" = "manual" ]; then
    NOTE="Context compaction: manual /compact"
else
    NOTE="Context compaction: auto (context full)"
fi

# Log to bloon as a checkpoint
if ! command -v bloon &> /dev/null; then
    if command -v uv &> /dev/null; then
        uv run bloon checkpoint "$TASK_ID" "$NOTE" --session-id "$SESSION_ID" --json 2>/dev/null || true
    fi
else
    bloon checkpoint "$TASK_ID" "$NOTE" --session-id "$SESSION_ID" --json 2>/dev/null || true
fi

exit 0
