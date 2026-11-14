#!/bin/bash
# Bloon Checkpoint Hook (PostToolUse)
# Logs progress checkpoints after significant actions (git commits, bloon commands)
#
# This hook runs AFTER tool execution succeeds. It's the primary mechanism for
# tracking progress since SessionEnd may not fire on context exhaustion.
#
# Installation:
# Run: bloon hooks install
# Or for global hooks: bloon hooks install --global

# Version marker - synced with bloon Python package
BLOON_HOOKS_VERSION="0.1.0"

set -e

source "$(dirname "${BASH_SOURCE[0]}")/bloon-focus-lib.sh"

# Read JSON input from stdin
INPUT=$(cat)

# Extract fields
SESSION_ID=$(echo "$INPUT" | jq -r '.session_id // empty')
TOOL_NAME=$(echo "$INPUT" | jq -r '.tool_name // empty')
CWD=$(echo "$INPUT" | jq -r '.cwd // empty')

# Only process Bash commands
if [ "$TOOL_NAME" != "Bash" ]; then
    exit 0
fi

# Extract the command that was executed
COMMAND=$(echo "$INPUT" | jq -r '.tool_input.command // empty')

# Check if this is a checkpoint-worthy command
CHECKPOINT_NOTE=""

# Git commits
if echo "$COMMAND" | grep -qE '^git commit'; then
    # Extract commit message if available (macOS compatible)
    COMMIT_MSG=$(echo "$COMMAND" | sed -n 's/.*-m ["\'"'"']\([^"'"'"']*\)["\'"'"'].*/\1/p' | head -1)
    if [ -n "$COMMIT_MSG" ]; then
        CHECKPOINT_NOTE="Git commit: $COMMIT_MSG"
    else
        CHECKPOINT_NOTE="Git commit"
    fi
fi

# Bloon task completion
# A command can span several lines (heredocs, multi-line --note values), so read
# only the first matching line rather than every line of the command.
DONE_LINE=$(printf '%s\n' "$COMMAND" | grep -m1 -E '^bloon done' || true)
if [ -n "$DONE_LINE" ]; then
    TASK=$(printf '%s\n' "$DONE_LINE" | awk '{print $3}')
    CHECKPOINT_NOTE="Completed task: $TASK"
fi

# Bloon task state changes
STATE_LINE=$(printf '%s\n' "$COMMAND" | grep -m1 -E '^bloon (archive|block|unblock)' || true)
if [ -n "$STATE_LINE" ]; then
    CHECKPOINT_NOTE="Task state change: $STATE_LINE"
fi

# If no checkpoint-worthy action, exit silently
if [ -z "$CHECKPOINT_NOTE" ]; then
    exit 0
fi

TASK_ID=$(bloon_focus_read "$CWD")

# Log the checkpoint if we have a task
if [ -n "$TASK_ID" ] && [ -n "$CHECKPOINT_NOTE" ]; then
    # Add work log entry
    bloon comment "$TASK_ID" "[Checkpoint] $CHECKPOINT_NOTE" 2>/dev/null || true
    # Update drift tracking (resets idle timer for this task)
    bloon hook checkpoint-log --task-id "$TASK_ID" --json 2>/dev/null || true
fi

exit 0
