#!/bin/bash
# Bloon SessionStart Hook - Cold Start Flow
# RFC Section 3.4 - Orient AI on session start with priority and queue context
#
# CRITICAL: This hook MUST be fail-open. Any error should result in
# valid JSON output and exit 0. Never let jq/bloon failures crash the hook.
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

# Version marker - synced with bloon Python package
BLOON_HOOKS_VERSION="0.1.0"

# Extract version from a hook file (for staleness detection)
extract_version() {
    local file="$1"
    if [ -f "$file" ]; then
        grep '^BLOON_HOOKS_VERSION=' "$file" 2>/dev/null | cut -d'"' -f2
    fi
}

# Fail-open helper: always output valid JSON and exit 0
# NOTE: msg must be a constant string without quotes, newlines, or backslashes.
# The JSON is built via string interpolation, so special chars will break it.
# All current callers pass constant messages, which is intentional.
fail_open() {
    local msg="${1:-Bloon hook encountered an error}"
    cat <<EOF
{
  "hookSpecificOutput": {
    "hookEventName": "SessionStart",
    "additionalContext": "$msg"
  }
}
EOF
    exit 0
}

# Check for jq availability - required for JSON parsing
if ! command -v jq >/dev/null 2>&1; then
    fail_open "Bloon: jq not found, hook skipped"
fi

# ============================================================================
# Version staleness check (bl-168)
# Fail-open: never crash on version check failure
# ============================================================================

STALE_WARNING=""

# Get bundled version from bloon CLI (fail-open if unavailable)
BUNDLED_VERSION=$(bloon hooks version --bundled 2>/dev/null) || BUNDLED_VERSION=""

# Only check if we can get the bundled version
if [ -n "$BUNDLED_VERSION" ]; then
    # Determine which hooks location is active (project-local takes precedence)
    # Note: CWD not yet available from input, use PWD as fallback
    _CHECK_CWD="${PWD:-$(pwd)}"
    PROJECT_HOOKS_DIR="$_CHECK_CWD/.claude/hooks"
    GLOBAL_HOOKS_DIR="$HOME/.claude/hooks"

    INSTALLED_VERSION=""
    HOOKS_LOCATION=""

    if [ -d "$PROJECT_HOOKS_DIR" ]; then
        INSTALLED_VERSION=$(extract_version "$PROJECT_HOOKS_DIR/bloon-session-start.sh")
        HOOKS_LOCATION="project"
    elif [ -d "$GLOBAL_HOOKS_DIR" ]; then
        INSTALLED_VERSION=$(extract_version "$GLOBAL_HOOKS_DIR/bloon-session-start.sh")
        HOOKS_LOCATION="global"
    fi

    # Compare versions if we have an installed version
    if [ -n "$INSTALLED_VERSION" ]; then
        if [ "$INSTALLED_VERSION" != "$BUNDLED_VERSION" ]; then
            if [ "$HOOKS_LOCATION" = "project" ]; then
                STALE_WARNING="Bloon hooks outdated (${INSTALLED_VERSION} -> ${BUNDLED_VERSION}). Run: bloon hooks install --force"
            else
                STALE_WARNING="Bloon hooks outdated (${INSTALLED_VERSION} -> ${BUNDLED_VERSION}). Run: bloon hooks install --global --force"
            fi
        fi
    elif [ -d "$PROJECT_HOOKS_DIR" ] || [ -d "$GLOBAL_HOOKS_DIR" ]; then
        # Hooks directory exists but no version marker found
        if [ "$HOOKS_LOCATION" = "project" ] || [ -d "$PROJECT_HOOKS_DIR" ]; then
            STALE_WARNING="Bloon hooks may be outdated (no version marker). Run: bloon hooks install --force"
        else
            STALE_WARNING="Bloon hooks may be outdated (no version marker). Run: bloon hooks install --global --force"
        fi
    fi
fi

# Read JSON input from stdin
INPUT=$(cat)

# Extract fields from hook input with fallbacks
SESSION_ID=$(echo "$INPUT" | jq -r '.session_id // empty' 2>/dev/null) || SESSION_ID=""
TRANSCRIPT_PATH=$(echo "$INPUT" | jq -r '.transcript_path // empty' 2>/dev/null) || TRANSCRIPT_PATH=""
MODEL=$(echo "$INPUT" | jq -r '.model // empty' 2>/dev/null) || MODEL=""
CWD=$(echo "$INPUT" | jq -r '.cwd // empty' 2>/dev/null) || CWD=""

# Validate session_id
if [ -z "$SESSION_ID" ]; then
    fail_open "Bloon: No session ID in hook input"
fi

# Check for current task file (set by `bloon focus`)
TASK_FILE="$CWD/.claude/current-task"
TASK_ID=""

if [ -f "$TASK_FILE" ]; then
    TASK_ID=$(cat "$TASK_FILE" | tr -d '[:space:]')
fi

# ============================================================================
# Single consolidated bloon call (bl-144 optimization)
# Replaces 6-8 separate bloon invocations with one
# ============================================================================

HOOK_ARGS="--session-id \"$SESSION_ID\""
if [ -n "$TASK_ID" ]; then
    HOOK_ARGS="$HOOK_ARGS --task-id \"$TASK_ID\""
fi
if [ -n "$TRANSCRIPT_PATH" ]; then
    HOOK_ARGS="$HOOK_ARGS --transcript \"$TRANSCRIPT_PATH\""
fi
if [ -n "$MODEL" ]; then
    HOOK_ARGS="$HOOK_ARGS --model \"$MODEL\""
fi

HOOK_DATA=$(eval bloon hook session-start $HOOK_ARGS --json 2>/dev/null) || fail_open "Bloon: hook command failed"

# Extract data from consolidated response
TASK_ID=$(echo "$HOOK_DATA" | jq -r '.task_id // empty' 2>/dev/null) || TASK_ID=""
P0_COUNT=$(echo "$HOOK_DATA" | jq '.p0_tasks | length' 2>/dev/null) || P0_COUNT=0
HAS_INTERRUPTED=$(echo "$HOOK_DATA" | jq '.interrupted_sessions | length > 0' 2>/dev/null) || HAS_INTERRUPTED="false"
QUEUE_COUNT=$(echo "$HOOK_DATA" | jq '.queue.count' 2>/dev/null) || QUEUE_COUNT=0

# Build context message
CONTEXT=""

# ============================================================================
# SCENARIO A: Check for P0 critical issues (highest priority override)
# ============================================================================

if [ "$P0_COUNT" -gt 0 ] 2>/dev/null; then
    P0_ID=$(echo "$HOOK_DATA" | jq -r '.p0_tasks[0].id // empty' 2>/dev/null) || P0_ID=""
    P0_TITLE=$(echo "$HOOK_DATA" | jq -r '.p0_tasks[0].title // empty' 2>/dev/null) || P0_TITLE=""
    P0_PROJECT=$(echo "$HOOK_DATA" | jq -r '.p0_tasks[0].project // empty' 2>/dev/null) || P0_PROJECT=""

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

if [ "$HAS_INTERRUPTED" = "true" ]; then
    INT_SESSION_ID=$(echo "$HOOK_DATA" | jq -r '.interrupted_sessions[0].session_id // empty' 2>/dev/null) || INT_SESSION_ID=""
    INT_TASK_ID=$(echo "$HOOK_DATA" | jq -r '.interrupted_sessions[0].task_id // empty' 2>/dev/null) || INT_TASK_ID=""
    INT_TASK_TITLE=$(echo "$HOOK_DATA" | jq -r '.interrupted_sessions[0].task.title // empty' 2>/dev/null) || INT_TASK_TITLE=""
    INT_CONTEXT_PCT=$(echo "$HOOK_DATA" | jq -r '.interrupted_sessions[0].context_used_pct // empty' 2>/dev/null) || INT_CONTEXT_PCT=""
    INT_DONE_WHEN=$(echo "$HOOK_DATA" | jq -r '.interrupted_sessions[0].task.done_when // empty' 2>/dev/null) || INT_DONE_WHEN=""

    RECENT_CHECKPOINTS=$(echo "$HOOK_DATA" | jq -r '.interrupted_sessions[0].recent_comments | if . then (.[0:3] | .[].body | "  - " + .) else "" end' 2>/dev/null) || RECENT_CHECKPOINTS=""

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
fi

# ============================================================================
# Check for uncommitted /tmp/ artifacts with session frontmatter
# ============================================================================

UNCOMMITTED_ARTIFACTS=""
if [ -d "/tmp" ]; then
    for f in /tmp/*.md; do
        [ -f "$f" ] || continue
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

if [ "$QUEUE_COUNT" -gt 0 ] 2>/dev/null; then
    NEXT_ID=$(echo "$HOOK_DATA" | jq -r '.queue.next.id // empty' 2>/dev/null) || NEXT_ID=""
    NEXT_TITLE=$(echo "$HOOK_DATA" | jq -r '.queue.next.title // empty' 2>/dev/null) || NEXT_TITLE=""
    NEXT_PARENT=$(echo "$HOOK_DATA" | jq -r '.queue.next.parent_id // empty' 2>/dev/null) || NEXT_PARENT=""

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

    # Show more queue items
    MORE_ITEMS=$(echo "$HOOK_DATA" | jq -r '.queue.items[1:3] | .[] | "  - \(.task_id): \(.title)"' 2>/dev/null) || MORE_ITEMS=""
    if [ -n "$MORE_ITEMS" ]; then
        CONTEXT="$CONTEXT
$MORE_ITEMS"
    fi

    CONTEXT="$CONTEXT
"
fi

# ============================================================================
# External PM sync check (bl-152)
# ============================================================================

EXTERNAL_PM=$(echo "$HOOK_DATA" | jq -r '.external_pm // empty' 2>/dev/null) || EXTERNAL_PM=""

if [ -n "$EXTERNAL_PM" ] && [ "$EXTERNAL_PM" != "null" ]; then
    PM_TYPE=$(echo "$HOOK_DATA" | jq -r '.external_pm.pm_type // empty' 2>/dev/null) || PM_TYPE=""
    UNSHADOWED_COUNT=$(echo "$HOOK_DATA" | jq -r '.external_pm.unshadowed_count // 0' 2>/dev/null) || UNSHADOWED_COUNT=0
    UNSHADOWED_ERROR=$(echo "$HOOK_DATA" | jq -r '.external_pm.unshadowed_error // empty' 2>/dev/null) || UNSHADOWED_ERROR=""
    STALE_COUNT=$(echo "$HOOK_DATA" | jq -r '.external_pm.stale_count // 0' 2>/dev/null) || STALE_COUNT=0
    STALE_SKIPPED=$(echo "$HOOK_DATA" | jq -r '.external_pm.stale_skipped // 0' 2>/dev/null) || STALE_SKIPPED=0

    # Handle unshadowed check error
    if [ -n "$UNSHADOWED_ERROR" ]; then
        CONTEXT="${CONTEXT}⚠️ External PM ($PM_TYPE) - could not check for unshadowed issues ($UNSHADOWED_ERROR)
"
    elif [ "$UNSHADOWED_COUNT" -gt 0 ] 2>/dev/null; then
        UNSHADOWED_ITEMS=$(echo "$HOOK_DATA" | jq -r '.external_pm.unshadowed[0:3] | .[] | "  - \(.id): \(.title)"' 2>/dev/null) || UNSHADOWED_ITEMS=""
        CONTEXT="${CONTEXT}🔄 External PM ($PM_TYPE) - $UNSHADOWED_COUNT new assigned issues without shadows:
$UNSHADOWED_ITEMS"
        if [ "$UNSHADOWED_COUNT" -gt 3 ]; then
            CONTEXT="$CONTEXT
  (+$((UNSHADOWED_COUNT - 3)) more)"
        fi
        CONTEXT="$CONTEXT
  Run 'bloon sync --create' to create shadows
"
    fi

    if [ "$STALE_COUNT" -gt 0 ] 2>/dev/null; then
        STALE_ITEMS=$(echo "$HOOK_DATA" | jq -r '.external_pm.stale[0:3] | .[] | "  - \(.task_id) → \(.external_id) (external: done)"' 2>/dev/null) || STALE_ITEMS=""
        CONTEXT="${CONTEXT}⚠️ Stale shadows ($STALE_COUNT) - external issues done but shadows open:
$STALE_ITEMS
  Consider closing with 'bloon done <task>'
"
    fi

    # Show warning if some shadows weren't checked
    if [ "$STALE_SKIPPED" -gt 0 ] 2>/dev/null; then
        CONTEXT="${CONTEXT}  (Note: $STALE_SKIPPED additional shadows not checked due to time/count limits)
"
    fi
fi

# ============================================================================
# SCENARIO B/C: Current focus or fresh start
# ============================================================================

if [ -n "$TASK_ID" ]; then
    TASK_TITLE=$(echo "$HOOK_DATA" | jq -r '.focus.title // empty' 2>/dev/null) || TASK_TITLE=""
    TASK_PARENT=$(echo "$HOOK_DATA" | jq -r '.focus.parent_id // empty' 2>/dev/null) || TASK_PARENT=""

    if [ -n "$TASK_TITLE" ]; then
        CONTEXT="${CONTEXT}Current focus: $TASK_ID - $TASK_TITLE"

        if [ -n "$TASK_PARENT" ]; then
            PARENT_TITLE=$(echo "$HOOK_DATA" | jq -r '.parent.title // empty' 2>/dev/null) || PARENT_TITLE=""
            if [ -n "$PARENT_TITLE" ]; then
                CONTEXT="$CONTEXT
  Part of: $TASK_PARENT - $PARENT_TITLE"
            fi
        fi
    fi
else
    # No current focus - show fresh start suggestions
    P1_COUNT=$(echo "$HOOK_DATA" | jq '.p1_suggestions | length' 2>/dev/null) || P1_COUNT=0

    if [ "$P1_COUNT" -gt 0 ]; then
        P1_TASKS=$(echo "$HOOK_DATA" | jq -r '.p1_suggestions[0:3] | .[] | "  P1: \(.id) - \(.title) (\(.project))"' 2>/dev/null) || P1_TASKS=""

        if [ -n "$P1_TASKS" ]; then
            CONTEXT="${CONTEXT}No active work detected. High priority issues:
$P1_TASKS

What would you like to work on?"
        fi
    elif [ "$P0_COUNT" -eq 0 ] && [ "$HAS_INTERRUPTED" = "false" ] && [ "$QUEUE_COUNT" -eq 0 ]; then
        CONTEXT="${CONTEXT}No active work or high priority tasks.
Run 'bloon list' to see all tasks or 'bloon add' to create a new task."
    fi
fi

# Add action hint if no focus
if [ -z "$TASK_ID" ]; then
    CONTEXT="${CONTEXT}

When a task ID is mentioned (like 'bl-XX', 'ct-XX'), I will track work on that task."
fi

# ============================================================================
# Export environment variables for downstream bash commands
# ============================================================================

if [ -n "$CLAUDE_ENV_FILE" ]; then
    echo "export BLOON_SESSION_ID=\"$SESSION_ID\"" >> "$CLAUDE_ENV_FILE" 2>/dev/null || true
    if [ -n "$TASK_ID" ]; then
        echo "export BLOON_CURRENT_TASK=\"$TASK_ID\"" >> "$CLAUDE_ENV_FILE" 2>/dev/null || true
    fi
fi

# Prepend stale warning to context if present (bl-168)
if [ -n "$STALE_WARNING" ]; then
    CONTEXT="${STALE_WARNING}

${CONTEXT}"
fi

# Output as JSON with additional context
ESCAPED_CONTEXT=$(echo "$CONTEXT" | jq -Rs . 2>/dev/null) || ESCAPED_CONTEXT='""'

cat <<EOF
{
  "hookSpecificOutput": {
    "hookEventName": "SessionStart",
    "additionalContext": $ESCAPED_CONTEXT
  }
}
EOF

exit 0
