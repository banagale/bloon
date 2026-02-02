#!/bin/bash
# Bloon SessionStart Hook - Cold Start Flow
# RFC Section 3.4 - Orient AI on session start with priority and queue context
#
# Installation:
# 1. Copy this file to your project's .claude/hooks/ directory
# 2. Make it executable: chmod +x .claude/hooks/bloon-session-start.sh
# 3. Add to .claude/settings.json (see hooks/settings-template.json)
#
# Cold Start Scenarios:
# A) P0 Override - Critical issues take priority
# B) Resuming - Previous session context + queue state
# C) Fresh Start - Show open issues and queue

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

# Initialize context parts
CONTEXT=""
HAS_P0=false
HAS_INTERRUPTED=false

# ============================================================================
# SCENARIO A: Check for P0 critical issues (highest priority override)
# ============================================================================

P0_CHECK=$(bloon list --priority 0 --json 2>/dev/null || echo '[]')
P0_COUNT=$(echo "$P0_CHECK" | jq 'length')

if [ "$P0_COUNT" -gt 0 ]; then
    HAS_P0=true
    P0_ID=$(echo "$P0_CHECK" | jq -r '.[0].id')
    P0_TITLE=$(echo "$P0_CHECK" | jq -r '.[0].title')
    P0_PROJECT=$(echo "$P0_CHECK" | jq -r '.[0].project')

    CONTEXT="⚠️ CRITICAL: P0 issue needs attention
  $P0_ID - $P0_TITLE ($P0_PROJECT)"

    if [ "$P0_COUNT" -gt 1 ]; then
        CONTEXT="$CONTEXT
  (+$((P0_COUNT - 1)) more P0 issues)"
    fi
    CONTEXT="$CONTEXT
"
fi

# ============================================================================
# Check for interrupted sessions (context exhaustion detection)
# ============================================================================

INTERRUPTED_CHECK=$(bloon session check --json 2>/dev/null || echo '{"interrupted": false}')
HAS_INTERRUPTED_RAW=$(echo "$INTERRUPTED_CHECK" | jq -r '.interrupted // false')

if [ "$HAS_INTERRUPTED_RAW" = "true" ]; then
    HAS_INTERRUPTED=true
    INT_SESSION_ID=$(echo "$INTERRUPTED_CHECK" | jq -r '.sessions[0].session_id // empty')
    INT_TASK_ID=$(echo "$INTERRUPTED_CHECK" | jq -r '.sessions[0].task_id // empty')
    INT_TASK_TITLE=$(echo "$INTERRUPTED_CHECK" | jq -r '.sessions[0].task.title // empty')
    INT_CONTEXT_PCT=$(echo "$INTERRUPTED_CHECK" | jq -r '.sessions[0].context_used_pct // empty')
    INT_DONE_WHEN=$(echo "$INTERRUPTED_CHECK" | jq -r '.sessions[0].task.done_when // empty')

    # Get recent checkpoints for recovery context
    RECENT_CHECKPOINTS=$(echo "$INTERRUPTED_CHECK" | jq -r '.sessions[0].recent_comments | if . then (.[0:3] | .[].body | "  - " + .) else "" end' 2>/dev/null || echo "")

    CONTEXT="${CONTEXT}⚠️ INTERRUPTED SESSION DETECTED
Previous: ${INT_SESSION_ID:0:8}... on $INT_TASK_ID - $INT_TASK_TITLE"

    if [ -n "$INT_CONTEXT_PCT" ]; then
        CONTEXT="$CONTEXT (context: ${INT_CONTEXT_PCT}%)"
    fi

    if [ -n "$INT_DONE_WHEN" ]; then
        CONTEXT="$CONTEXT
Done when: $INT_DONE_WHEN"
    fi

    if [ -n "$RECENT_CHECKPOINTS" ]; then
        CONTEXT="$CONTEXT
Recent progress:
$RECENT_CHECKPOINTS"
    fi

    CONTEXT="$CONTEXT
"

    # Suggest resuming interrupted task if no current focus
    if [ -z "$TASK_ID" ] && [ -n "$INT_TASK_ID" ]; then
        TASK_ID="$INT_TASK_ID"
    fi
fi

# ============================================================================
# Check for uncommitted /tmp/ artifacts with session frontmatter
# ============================================================================

UNCOMMITTED_ARTIFACTS=""
if [ -d "/tmp" ]; then
    # Look for recent markdown files with session_id in frontmatter
    for f in /tmp/*.md; do
        [ -f "$f" ] || continue
        # Check if file has session_id in frontmatter and was modified in last 24h
        if [ "$(find "$f" -mtime -1 2>/dev/null)" ]; then
            if head -20 "$f" 2>/dev/null | grep -q "^session_id:"; then
                ARTIFACT_NAME=$(basename "$f")
                UNCOMMITTED_ARTIFACTS="${UNCOMMITTED_ARTIFACTS}  - $ARTIFACT_NAME
"
            fi
        fi
    done
fi

if [ -n "$UNCOMMITTED_ARTIFACTS" ]; then
    CONTEXT="${CONTEXT}📎 Uncommitted artifacts:
$UNCOMMITTED_ARTIFACTS"
fi

# ============================================================================
# Get work queue state
# ============================================================================

QUEUE_JSON=$(bloon queue list --json 2>/dev/null || echo '[]')
QUEUE_COUNT=$(echo "$QUEUE_JSON" | jq 'length')

if [ "$QUEUE_COUNT" -gt 0 ]; then
    QUEUE_NEXT=$(bloon queue next --json 2>/dev/null || echo '{}')
    NEXT_ID=$(echo "$QUEUE_NEXT" | jq -r '.id // empty')
    NEXT_TITLE=$(echo "$QUEUE_NEXT" | jq -r '.title // empty')
    NEXT_PARENT=$(echo "$QUEUE_NEXT" | jq -r '.parent_id // empty')

    CONTEXT="${CONTEXT}📋 Work queue ($QUEUE_COUNT items):"

    if [ -n "$NEXT_ID" ]; then
        if [ -n "$NEXT_PARENT" ]; then
            CONTEXT="$CONTEXT
  Next: $NEXT_ID - $NEXT_TITLE (in $NEXT_PARENT)"
        else
            CONTEXT="$CONTEXT
  Next: $NEXT_ID - $NEXT_TITLE"
        fi
    fi

    # Show a couple more items
    MORE_ITEMS=$(echo "$QUEUE_JSON" | jq -r '.[1:3] | .[] | "  - \(.task_id): \(.title)"' 2>/dev/null || echo "")
    if [ -n "$MORE_ITEMS" ]; then
        CONTEXT="$CONTEXT
$MORE_ITEMS"
    fi

    CONTEXT="$CONTEXT
"
fi

# ============================================================================
# SCENARIO B/C: Current focus or fresh start
# ============================================================================

if [ -n "$TASK_ID" ]; then
    # Get task info
    TASK_INFO=$(bloon show "$TASK_ID" --json 2>/dev/null || echo '{}')
    TASK_TITLE=$(echo "$TASK_INFO" | jq -r '.title // empty')
    TASK_STATUS=$(echo "$TASK_INFO" | jq -r '.status // empty')
    TASK_PARENT=$(echo "$TASK_INFO" | jq -r '.parent_id // empty')

    if [ -n "$TASK_TITLE" ]; then
        CONTEXT="${CONTEXT}📍 Current focus: $TASK_ID - $TASK_TITLE"

        if [ -n "$TASK_PARENT" ]; then
            # Get parent progress
            PARENT_INFO=$(bloon show "$TASK_PARENT" --json 2>/dev/null || echo '{}')
            PARENT_TITLE=$(echo "$PARENT_INFO" | jq -r '.title // empty')
            # Note: subtask progress would need a separate query - keeping it simple
            if [ -n "$PARENT_TITLE" ]; then
                CONTEXT="$CONTEXT
  Part of: $TASK_PARENT - $PARENT_TITLE"
            fi
        fi
    fi
else
    # No current focus - show fresh start suggestions
    if [ "$HAS_P0" = "false" ] && [ "$HAS_INTERRUPTED" = "false" ] && [ "$QUEUE_COUNT" -eq 0 ]; then
        # Truly fresh start - show P1 tasks
        P1_TASKS=$(bloon list --priority 1 --json 2>/dev/null | jq -r '.[0:3] | .[] | "  P1: \(.id) - \(.title) (\(.project))"' 2>/dev/null || echo "")

        if [ -n "$P1_TASKS" ]; then
            CONTEXT="${CONTEXT}No active work detected. High priority issues:
$P1_TASKS

What would you like to work on?"
        else
            CONTEXT="${CONTEXT}No active work or high priority tasks.
Run 'bloon list' to see all tasks or 'bloon add' to create a new task."
        fi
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
else
    # Session without task
    RESULT=$(bloon session start \
        --session-id "$SESSION_ID" \
        ${TRANSCRIPT_PATH:+--transcript "$TRANSCRIPT_PATH"} \
        ${MODEL:+--model "$MODEL"} \
        --json 2>&1) || true
fi

# Add action hint if no focus
if [ -z "$TASK_ID" ]; then
    CONTEXT="${CONTEXT}

When a task ID is mentioned (like 'bl-XX', 'ct-XX'), run 'bloon focus <id>' to track work."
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

# Output as JSON with additional context
cat <<EOF
{
  "hookSpecificOutput": {
    "hookEventName": "SessionStart",
    "additionalContext": $(echo "$CONTEXT" | jq -Rs .)
  }
}
EOF

exit 0
