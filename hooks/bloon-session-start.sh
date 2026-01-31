#!/bin/bash
# Bloon SessionStart Hook
# Reads JSON from stdin, starts a session if a current task is focused
#
# Installation:
# 1. Copy this file to your project's .claude/hooks/ directory
# 2. Make it executable: chmod +x .claude/hooks/bloon-session-start.sh
# 3. Add to .claude/settings.json (see hooks/settings-template.json)

set -e

# Read JSON input from stdin
INPUT=$(cat)

# Extract fields from hook input
SESSION_ID=$(echo "$INPUT" | jq -r '.session_id // empty')
TRANSCRIPT_PATH=$(echo "$INPUT" | jq -r '.transcript_path // empty')
MODEL=$(echo "$INPUT" | jq -r '.model // empty')
CWD=$(echo "$INPUT" | jq -r '.cwd // empty')

# Validate session_id
if [ -z "$SESSION_ID" ]; then
    echo '{"additionalContext": "Bloon: No session ID in hook input"}' >&2
    exit 0
fi

# Check for current task file (set by `bloon focus`)
TASK_FILE="$CWD/.claude/current-task"
TASK_ID=""

if [ -f "$TASK_FILE" ]; then
    TASK_ID=$(cat "$TASK_FILE" | tr -d '[:space:]')
fi

# Start the session
if [ -n "$TASK_ID" ]; then
    # Session linked to a task
    RESULT=$(bloon session start "$TASK_ID" \
        --session-id "$SESSION_ID" \
        ${TRANSCRIPT_PATH:+--transcript "$TRANSCRIPT_PATH"} \
        ${MODEL:+--model "$MODEL"} \
        --json 2>&1) || true

    # Check if successful
    if echo "$RESULT" | jq -e '.id' > /dev/null 2>&1; then
        echo "{\"additionalContext\": \"Bloon: Session started for task $TASK_ID\"}"
    else
        echo "{\"additionalContext\": \"Bloon: Session started (task $TASK_ID may not exist)\"}"
    fi
else
    # Session without task - still track it
    RESULT=$(bloon session start \
        --session-id "$SESSION_ID" \
        ${TRANSCRIPT_PATH:+--transcript "$TRANSCRIPT_PATH"} \
        ${MODEL:+--model "$MODEL"} \
        --json 2>&1) || true

    echo "{\"additionalContext\": \"Bloon: Session started (no task focused). Use 'bloon focus <task-id>' to link.\"}"
fi

exit 0
