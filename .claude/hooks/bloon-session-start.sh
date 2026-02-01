#!/bin/bash
# Bloon SessionStart Hook
# Reads JSON from stdin, starts a session, and checks for interrupted sessions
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

# Build output context
CONTEXT=""

# ============================================================================
# CRITICAL: Check for interrupted sessions BEFORE starting new session
# Context exhaustion is the primary failure mode - detect and report it
# ============================================================================

INTERRUPTED_CHECK=$(bloon session check --json 2>/dev/null || echo '{"interrupted": false}')
HAS_INTERRUPTED=$(echo "$INTERRUPTED_CHECK" | jq -r '.interrupted // false')

if [ "$HAS_INTERRUPTED" = "true" ]; then
    # Extract interrupted session info
    INT_SESSION_ID=$(echo "$INTERRUPTED_CHECK" | jq -r '.sessions[0].session_id // empty')
    INT_TASK_ID=$(echo "$INTERRUPTED_CHECK" | jq -r '.sessions[0].task_id // empty')
    INT_TASK_TITLE=$(echo "$INTERRUPTED_CHECK" | jq -r '.sessions[0].task.title // empty')
    INT_CONTEXT_PCT=$(echo "$INTERRUPTED_CHECK" | jq -r '.sessions[0].context_used_pct // empty')
    INT_STARTED=$(echo "$INTERRUPTED_CHECK" | jq -r '.sessions[0].started_at // empty')
    INT_DONE_WHEN=$(echo "$INTERRUPTED_CHECK" | jq -r '.sessions[0].task.done_when // empty')
    INT_NOTES=$(echo "$INTERRUPTED_CHECK" | jq -r '.sessions[0].task.notes // empty')

    # Get recent checkpoints
    RECENT_CHECKPOINTS=$(echo "$INTERRUPTED_CHECK" | jq -r '.sessions[0].recent_comments | if . then (.[].body | "  - " + .) else "" end' 2>/dev/null || echo "")

    # Build warning message
    CONTEXT="⚠️ INTERRUPTED SESSION DETECTED

A previous session crashed (likely context exhaustion).

Previous Session: ${INT_SESSION_ID:0:8}...
Task: ${INT_TASK_ID} - ${INT_TASK_TITLE}
Started: $INT_STARTED"

    if [ -n "$INT_CONTEXT_PCT" ]; then
        CONTEXT="$CONTEXT
Last known context usage: ${INT_CONTEXT_PCT}%"
    fi

    if [ -n "$INT_DONE_WHEN" ]; then
        CONTEXT="$CONTEXT

Done when: $INT_DONE_WHEN"
    fi

    if [ -n "$INT_NOTES" ]; then
        CONTEXT="$CONTEXT

Task notes:
$INT_NOTES"
    fi

    if [ -n "$RECENT_CHECKPOINTS" ]; then
        CONTEXT="$CONTEXT

Recent checkpoints:
$RECENT_CHECKPOINTS"
    fi

    CONTEXT="$CONTEXT

RECOMMENDED ACTIONS:
1. Review the transcript at ${TRANSCRIPT_PATH:-'previous session transcript'}
2. Check git log for recent commits
3. Continue work on $INT_TASK_ID or use 'bloon show $INT_TASK_ID --full' for context

ACTION REQUIRED: Run 'bloon focus $INT_TASK_ID' now to resume tracking this task.
"
    # If interrupted session had a task, use it as current focus suggestion
    if [ -z "$TASK_ID" ] && [ -n "$INT_TASK_ID" ]; then
        TASK_ID="$INT_TASK_ID"
    fi
fi

# ============================================================================
# Start the new session
# ============================================================================

if [ -n "$TASK_ID" ]; then
    # Session linked to a task
    RESULT=$(bloon session start "$TASK_ID" \
        --session-id "$SESSION_ID" \
        ${TRANSCRIPT_PATH:+--transcript "$TRANSCRIPT_PATH"} \
        ${MODEL:+--model "$MODEL"} \
        --json 2>&1) || true

    # Get task title for context
    TASK_TITLE=$(bloon show "$TASK_ID" --json 2>/dev/null | jq -r '.title // empty' || echo "")

    # Check if successful
    if echo "$RESULT" | jq -e '.id' > /dev/null 2>&1; then
        CONTEXT="${CONTEXT}Bloon session tracking active.
Current focus: $TASK_ID${TASK_TITLE:+ - $TASK_TITLE}

ACTION REQUIRED: Run 'bloon focus $TASK_ID' now to confirm you are working on this task."
    else
        CONTEXT="${CONTEXT}Bloon: Session started (task $TASK_ID may not exist in database)"
    fi
else
    # Session without task - still track it
    RESULT=$(bloon session start \
        --session-id "$SESSION_ID" \
        ${TRANSCRIPT_PATH:+--transcript "$TRANSCRIPT_PATH"} \
        ${MODEL:+--model "$MODEL"} \
        --json 2>&1) || true

    CONTEXT="${CONTEXT}Bloon session tracking active (no task focused).

When the user mentions a task ID (like 'bl-XX', 'ct-XX', etc.) or says 'work on', 'continue', 'let's do' followed by a task reference, run 'bloon focus <task-id>' to set the current task."
fi

# ============================================================================
# Export environment variables for downstream bash commands
# ============================================================================

if [ -n "$CLAUDE_ENV_FILE" ]; then
    echo "export BLOON_SESSION_ID=\"$SESSION_ID\"" >> "$CLAUDE_ENV_FILE"
    if [ -n "$TASK_ID" ]; then
        echo "export BLOON_CURRENT_TASK=\"$TASK_ID\"" >> "$CLAUDE_ENV_FILE"
    fi
fi

# Output as JSON with additional context (using hookSpecificOutput per docs)
cat <<EOF
{
  "hookSpecificOutput": {
    "hookEventName": "SessionStart",
    "additionalContext": $(echo "$CONTEXT" | jq -Rs .)
  }
}
EOF

exit 0
