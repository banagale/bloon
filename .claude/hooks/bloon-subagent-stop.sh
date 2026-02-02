#!/bin/bash
# Bloon SubagentStop hook
# Logs subagent completion to the currently focused task
# Optionally attaches subagent transcript
#
# Input (JSON on stdin):
#   session_id, agent_id, agent_type, agent_transcript_path, cwd
#
# Install via: bloon hooks install

# Version marker - synced with bloon Python package
BLOON_HOOKS_VERSION="0.1.0"

set -e

# Read JSON input
INPUT=$(cat)

# Extract fields
SESSION_ID=$(echo "$INPUT" | jq -r '.session_id // empty')
AGENT_ID=$(echo "$INPUT" | jq -r '.agent_id // empty')
AGENT_TYPE=$(echo "$INPUT" | jq -r '.agent_type // empty')
TRANSCRIPT_PATH=$(echo "$INPUT" | jq -r '.agent_transcript_path // empty')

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

# Create checkpoint note
AGENT_SHORT="${AGENT_ID:0:12}"
NOTE="Subagent completed: $AGENT_TYPE ($AGENT_SHORT)"

# Check if bloon is available
BLOON_CMD=""
if command -v bloon &> /dev/null; then
    BLOON_CMD="bloon"
elif command -v uv &> /dev/null; then
    BLOON_CMD="uv run bloon"
fi

if [ -z "$BLOON_CMD" ]; then
    exit 0
fi

# Log completion checkpoint
$BLOON_CMD checkpoint "$TASK_ID" "$NOTE" --session-id "$SESSION_ID" --json 2>/dev/null || true

# Optionally attach transcript if it exists and is small enough
# (Only attach transcripts under 100KB to avoid bloating the database)
if [ -n "$TRANSCRIPT_PATH" ] && [ -f "$TRANSCRIPT_PATH" ]; then
    FILE_SIZE=$(stat -f%z "$TRANSCRIPT_PATH" 2>/dev/null || stat --printf="%s" "$TRANSCRIPT_PATH" 2>/dev/null || echo "0")
    if [ "$FILE_SIZE" -lt 102400 ]; then
        # Attach the transcript
        $BLOON_CMD attachment add "$TASK_ID" "$TRANSCRIPT_PATH" --json 2>/dev/null || true
    fi
fi

exit 0
