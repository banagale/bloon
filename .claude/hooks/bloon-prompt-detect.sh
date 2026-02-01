#!/bin/bash
# Bloon UserPromptSubmit Hook - Task ID Detection
# Detects task IDs in user prompts and instructs Claude to set focus
#
# This hook fires on every user message. It looks for task ID patterns
# (like bl-XX, ct-XX, etc.) and outputs additionalContext instructing
# Claude to run 'bloon focus' when a task is mentioned.
#
# Installation:
# 1. Copy this file to your project's .claude/hooks/ directory
# 2. Make it executable: chmod +x .claude/hooks/bloon-prompt-detect.sh
# 3. Add to .claude/settings.json under hooks.UserPromptSubmit

set -e

# Read JSON input from stdin
INPUT=$(cat)

# Extract the user's prompt
PROMPT=$(echo "$INPUT" | jq -r '.prompt // empty')
CWD=$(echo "$INPUT" | jq -r '.cwd // empty')

if [ -z "$PROMPT" ]; then
    exit 0
fi

# Get current focused task (if any)
CURRENT_TASK=""
TASK_FILE="$CWD/.claude/current-task"
if [ -f "$TASK_FILE" ]; then
    CURRENT_TASK=$(cat "$TASK_FILE" | tr -d '[:space:]')
fi

# Normalize the prompt for flexible matching:
# - Convert en-dash (–) and em-dash (—) to hyphen (-)
# - Remove spaces around dashes in potential task IDs
# - Add missing dash between letters and numbers (bl85 -> bl-85)
# This allows "BL – 85", "bl—85", or "bl85" to match as "bl-85"
NORMALIZED_PROMPT=$(echo "$PROMPT" | \
    sed 's/–/-/g; s/—/-/g' | \
    sed -E 's/([a-zA-Z]{2,4})[[:space:]]*-[[:space:]]*([0-9]{1,4})/\1-\2/g' | \
    sed -E 's/\b([a-zA-Z]{2,4})([0-9]{1,4})\b/\1-\2/g')

# Pattern to match task IDs: 2-4 letter prefix, dash, 1-4 digits
# Examples: bl-75, pd-123, ab-1, abc-99
TASK_PATTERN='[a-zA-Z]{2,4}-[0-9]{1,4}'

# Extract all task IDs mentioned in the normalized prompt
MENTIONED_TASKS=$(echo "$NORMALIZED_PROMPT" | grep -oE "$TASK_PATTERN" | tr '[:upper:]' '[:lower:]' | sort -u | head -5)

if [ -z "$MENTIONED_TASKS" ]; then
    # No task IDs found in prompt
    exit 0
fi

# Get the first mentioned task
FIRST_TASK=$(echo "$MENTIONED_TASKS" | head -1)

# Check if this task exists in bloon
TASK_EXISTS=$(bloon show "$FIRST_TASK" --json 2>/dev/null | jq -r '.id // empty' || echo "")

if [ -z "$TASK_EXISTS" ]; then
    # Task doesn't exist in bloon, don't instruct focus
    exit 0
fi

# Check if already focused on this task
if [ "$CURRENT_TASK" = "$FIRST_TASK" ]; then
    # Already focused, no action needed
    exit 0
fi

# Get task details for context
TASK_TITLE=$(bloon show "$FIRST_TASK" --json 2>/dev/null | jq -r '.title // empty' || echo "")
TASK_STATUS=$(bloon show "$FIRST_TASK" --json 2>/dev/null | jq -r '.status // empty' || echo "")

# Build instruction for Claude
CONTEXT="Task detected in conversation: $FIRST_TASK${TASK_TITLE:+ - $TASK_TITLE}${TASK_STATUS:+ (status: $TASK_STATUS)}

ACTION REQUIRED: Run 'bloon focus $FIRST_TASK' now to set this as the current task for session tracking."

# If switching from another task, note that
if [ -n "$CURRENT_TASK" ] && [ "$CURRENT_TASK" != "$FIRST_TASK" ]; then
    CONTEXT="$CONTEXT
(Currently focused on: $CURRENT_TASK - this will switch focus)"
fi

# Output as JSON with additional context (using hookSpecificOutput per docs)
cat <<EOF
{
  "hookSpecificOutput": {
    "hookEventName": "UserPromptSubmit",
    "additionalContext": $(echo "$CONTEXT" | jq -Rs .)
  }
}
EOF

exit 0
