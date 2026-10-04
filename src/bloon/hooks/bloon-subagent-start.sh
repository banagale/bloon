#!/bin/bash
# Bloon SubagentStart hook
# Logs subagent spawns to the currently focused task
#
# Input (JSON on stdin):
#   session_id, agent_id, agent_type, cwd, transcript_path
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
AGENT_ID=$(echo "$INPUT" | jq -r '.agent_id // empty')
AGENT_TYPE=$(echo "$INPUT" | jq -r '.agent_type // empty')

CWD=$(echo "$INPUT" | jq -r '.cwd // empty')
TASK_ID=$(bloon_focus_read "$CWD")
if [ -z "$TASK_ID" ]; then
    # No task focused, nothing to log
    exit 0
fi

# Create checkpoint note
AGENT_SHORT="${AGENT_ID:0:12}"
NOTE="Subagent started: $AGENT_TYPE ($AGENT_SHORT)"

# Log to bloon as a checkpoint
if ! command -v bloon &> /dev/null; then
    if command -v uv &> /dev/null; then
        uv run bloon checkpoint "$TASK_ID" "$NOTE" --session-id "$SESSION_ID" --json 2>/dev/null || true
    fi
else
    bloon checkpoint "$TASK_ID" "$NOTE" --session-id "$SESSION_ID" --json 2>/dev/null || true
fi

exit 0
