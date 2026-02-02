#!/bin/bash
# Bloon UserPromptSubmit Hook - Auto-Focus
# Automatically sets focus when task IDs are detected in user prompts.
#
# RFC Principle 1: "User NEVER runs bloon focus. That defeats the purpose."
# This hook calls `bloon focus` directly - no manual action required.
#
# Installation:
# 1. Copy this file to your project's .claude/hooks/ directory
# 2. Make it executable: chmod +x .claude/hooks/bloon-prompt-detect.sh
# 3. Add to .claude/settings.json under hooks.UserPromptSubmit

# Version marker - synced with bloon Python package
BLOON_HOOKS_VERSION="0.1.0"

# Fail-open: hooks must never break the prompt flow
# We do NOT use set -e; instead we guard commands and always exit 0

# P0 Fix: Dependency checks - exit cleanly if jq or bloon missing
command -v jq >/dev/null || exit 0
command -v bloon >/dev/null || exit 0

# Read JSON input from stdin
INPUT=$(cat)

# Extract the user's prompt (P2: silence jq stderr on malformed input)
PROMPT=$(echo "$INPUT" | jq -r '.prompt // empty' 2>/dev/null)
CWD=$(echo "$INPUT" | jq -r '.cwd // empty' 2>/dev/null)

# P1 Fix: Default CWD to . if empty to avoid /.claude/current-task
if [ -z "$CWD" ]; then
    CWD="."
fi

# P1 Fix (iter-02): Ensure bloon commands run in correct directory
# This prevents CWD mismatch between hook process and payload
cd "$CWD" 2>/dev/null || exit 0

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
# - Convert en-dash and em-dash to hyphen (-)
# - Remove spaces around dashes in potential task IDs
# - Add missing dash between letters and numbers (bl85 -> bl-85)
# This allows "BL - 85", "bl-85", or "bl85" to match as "bl-85"
NORMALIZED_PROMPT=$(echo "$PROMPT" | \
    sed 's/–/-/g; s/—/-/g' | \
    sed -E 's/([a-zA-Z]{2,4})[[:space:]]*-[[:space:]]*([0-9]{1,4})/\1-\2/g' | \
    sed -E 's/\b([a-zA-Z]{2,4})([0-9]{1,4})\b/\1-\2/g')

# Pattern to match task IDs: 2-4 letter prefix, dash, 1-4 digits
# Examples: bl-75, pd-123, ab-1, abc-99
TASK_PATTERN='[a-zA-Z]{2,4}-[0-9]{1,4}'

# P1 Fix: Preserve mention order with awk instead of sort -u (lexicographic)
# Extract all potential task IDs mentioned in the normalized prompt, preserving order
POTENTIAL_TASKS=$(echo "$NORMALIZED_PROMPT" | grep -oE "$TASK_PATTERN" | tr '[:upper:]' '[:lower:]' | awk '!seen[$0]++' | head -5)

if [ -z "$POTENTIAL_TASKS" ]; then
    # No potential task IDs found in prompt
    exit 0
fi

# Validate each potential task against bloon (filter out false positives like iter-01, aude-501)
MENTIONED_TASKS=""
for POTENTIAL in $POTENTIAL_TASKS; do
    # Quick existence check - only add if bloon knows about it
    if bloon show "$POTENTIAL" --json >/dev/null 2>&1; then
        if [ -z "$MENTIONED_TASKS" ]; then
            MENTIONED_TASKS="$POTENTIAL"
        else
            MENTIONED_TASKS="$MENTIONED_TASKS
$POTENTIAL"
        fi
    fi
done

if [ -z "$MENTIONED_TASKS" ]; then
    # No valid task IDs found after validation
    exit 0
fi

# Count how many validated tasks were mentioned
TASK_COUNT=$(echo "$MENTIONED_TASKS" | wc -l | tr -d ' ')

# P2 Fix: Only auto-focus when exactly one task ID is mentioned
# Multiple tasks = ambiguous intent, let the AI reason about it
if [ "$TASK_COUNT" -gt 1 ]; then
    # Multiple tasks mentioned - emit context but don't auto-focus
    TASK_LIST=$(echo "$MENTIONED_TASKS" | tr '\n' ' ' | sed 's/ $//')
    cat <<EOF
{
  "hookSpecificOutput": {
    "hookEventName": "UserPromptSubmit",
    "additionalContext": $(echo "Multiple tasks mentioned: $TASK_LIST (no auto-focus)" | jq -Rs .)
  }
}
EOF
    exit 0
fi

# Get the first (only) mentioned task
FIRST_TASK=$(echo "$MENTIONED_TASKS" | head -1)

# P2 micro-perf: Check if already focused BEFORE calling bloon show
if [ "$CURRENT_TASK" = "$FIRST_TASK" ]; then
    # Already focused, no action needed
    exit 0
fi

# P1 Fix: Single bloon show call - fetch JSON once, validate and reuse
TASK_JSON=$(bloon show "$FIRST_TASK" --json 2>/dev/null || echo "{}")
TASK_ID=$(echo "$TASK_JSON" | jq -r '.id // empty')

if [ -z "$TASK_ID" ]; then
    # Task doesn't exist in bloon, don't focus
    exit 0
fi

TASK_TITLE=$(echo "$TASK_JSON" | jq -r '.title // empty')
TASK_STATUS=$(echo "$TASK_JSON" | jq -r '.status // empty')

# P0 Fix: Wrap bloon focus in if-guard, handle failure gracefully
# Auto-focus: call bloon focus directly (RFC: zero manual overhead)
if bloon focus "$FIRST_TASK" >/dev/null 2>&1; then
    # Focus succeeded - build success message
    if [ -n "$CURRENT_TASK" ] && [ "$CURRENT_TASK" != "$FIRST_TASK" ]; then
        CONTEXT="Focus switched: $CURRENT_TASK -> $FIRST_TASK${TASK_TITLE:+ ($TASK_TITLE)}"
    else
        CONTEXT="Focus set: $FIRST_TASK${TASK_TITLE:+ - $TASK_TITLE}${TASK_STATUS:+ (status: $TASK_STATUS)}"
    fi
else
    # Focus failed - report but don't break the hook
    CONTEXT="Focus attempt failed for $FIRST_TASK (task exists but focus command failed)"
fi

# Output as JSON with additional context
cat <<EOF
{
  "hookSpecificOutput": {
    "hookEventName": "UserPromptSubmit",
    "additionalContext": $(echo "$CONTEXT" | jq -Rs .)
  }
}
EOF

exit 0
