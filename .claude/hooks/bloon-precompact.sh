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

# Read JSON input
INPUT=$(cat)

# Extract fields
SESSION_ID=$(echo "$INPUT" | jq -r '.session_id // empty')
TRIGGER=$(echo "$INPUT" | jq -r '.trigger // "auto"')

# Find the current task from .claude/current-task
CWD=$(echo "$INPUT" | jq -r '.cwd // empty')
if [ -z "$CWD" ]; then
    CWD="$PWD"
fi

find_current_task() {
    local dir="$CWD"
    while [ "$dir" != "/" ]; do
        if [ -f "$dir/.claude/current-task" ]; then
            cat "$dir/.claude/current-task" 2>/dev/null | tr -d '[:space:]'
            return 0
        fi
        dir=$(dirname "$dir")
    done
    return 1
}

TASK_ID=$(find_current_task)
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
