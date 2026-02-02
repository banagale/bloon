#!/bin/bash
# Bloon Status Line Script
# Displays: 🟢 [task-id] Title | 45% ctx | 32min | $0.15
#
# Alignment icons (from session-state.json):
#   🟢 - On track
#   🟡 - Drifting/tangent
#   🔴 - Blocked/stuck
#   ⚪ - Unknown/no focus
#   ⚠️ - P0 critical
#
# Context threshold colors:
#   Green:   < 70% (normal)
#   Yellow:  70-85% (checkpoint more)
#   Red:     85-90% (warning)
#   Blinking: > 90% (prepare handoff)
#
# Installation:
# 1. Copy to ~/.claude/statusline.sh or .claude/statusline.sh
# 2. Make executable: chmod +x statusline.sh
# 3. Add to .claude/settings.json:
#    {
#      "statusLine": {
#        "type": "command",
#        "command": "~/.claude/statusline.sh",
#        "padding": 0
#      }
#    }

# Version marker - synced with bloon Python package
BLOON_HOOKS_VERSION="0.1.0"

# ANSI color codes
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
RED='\033[0;31m'
BOLD='\033[1m'
BLINK='\033[5m'
RESET='\033[0m'

# Read JSON input from stdin
INPUT=$(cat)

# Extract fields
SESSION_ID=$(echo "$INPUT" | jq -r '.session_id // empty')
CWD=$(echo "$INPUT" | jq -r '.cwd // empty')
MODEL=$(echo "$INPUT" | jq -r '.model.display_name // "Claude"')
CONTEXT_PCT=$(echo "$INPUT" | jq -r '.context_window.used_percentage // 0')
COST=$(echo "$INPUT" | jq -r '.cost.total_cost_usd // 0')
DURATION_MS=$(echo "$INPUT" | jq -r '.cost.total_duration_ms // 0')

# Read session state for alignment info
SESSION_STATE_FILE="$HOME/.bloon/session-state.json"
ALIGNMENT="unknown"
ALIGNMENT_ICON="⚪"

if [ -f "$SESSION_STATE_FILE" ]; then
    STATE=$(cat "$SESSION_STATE_FILE" 2>/dev/null)
    ALIGNMENT=$(echo "$STATE" | jq -r '.alignment // "unknown"')

    case "$ALIGNMENT" in
        "on_track") ALIGNMENT_ICON="🟢" ;;
        "drifting"|"tangent") ALIGNMENT_ICON="🟡" ;;
        "blocked"|"stuck") ALIGNMENT_ICON="🔴" ;;
        "p0_critical") ALIGNMENT_ICON="⚠️" ;;
        *) ALIGNMENT_ICON="⚪" ;;
    esac
fi

# Get current task from .claude/current-task
TASK_FILE="$CWD/.claude/current-task"
TASK_ID=""
TASK_TITLE=""

if [ -f "$TASK_FILE" ]; then
    TASK_ID=$(cat "$TASK_FILE" | tr -d '[:space:]')

    # Get task title from bloon (cached to avoid repeated calls)
    CACHE_FILE="/tmp/bloon-task-$TASK_ID.cache"
    CACHE_AGE=300  # 5 minutes

    if [ -f "$CACHE_FILE" ] && [ $(($(date +%s) - $(stat -f %m "$CACHE_FILE" 2>/dev/null || echo 0))) -lt $CACHE_AGE ]; then
        TASK_TITLE=$(cat "$CACHE_FILE")
    else
        TASK_TITLE=$(bloon show "$TASK_ID" --json 2>/dev/null | jq -r '.title // empty' | head -c 40)
        if [ -n "$TASK_TITLE" ]; then
            echo "$TASK_TITLE" > "$CACHE_FILE"
        fi
    fi
fi

# Calculate duration in minutes
DURATION_MIN=$((DURATION_MS / 60000))

# Format cost
if (( $(echo "$COST > 0.01" | bc -l 2>/dev/null || echo 0) )); then
    COST_FMT=$(printf "\$%.2f" "$COST")
else
    COST_FMT=""
fi

# Determine context color based on percentage
CONTEXT_INT=${CONTEXT_PCT%.*}
if [ "$CONTEXT_INT" -ge 90 ]; then
    CTX_COLOR="${BLINK}${RED}"
    CTX_WARN=" ⚠"
elif [ "$CONTEXT_INT" -ge 85 ]; then
    CTX_COLOR="${RED}"
    CTX_WARN=" !"
elif [ "$CONTEXT_INT" -ge 70 ]; then
    CTX_COLOR="${YELLOW}"
    CTX_WARN=""
else
    CTX_COLOR="${GREEN}"
    CTX_WARN=""
fi

# Build status line
STATUS=""

# Task section with alignment icon
if [ -n "$TASK_ID" ]; then
    if [ -n "$TASK_TITLE" ]; then
        STATUS="${ALIGNMENT_ICON} ${BOLD}[${TASK_ID}]${RESET} ${TASK_TITLE}"
    else
        STATUS="${ALIGNMENT_ICON} ${BOLD}[${TASK_ID}]${RESET}"
    fi
else
    STATUS="${ALIGNMENT_ICON} [no task]"
fi

# Add separator
STATUS="$STATUS │"

# Context usage
STATUS="$STATUS ${CTX_COLOR}${CONTEXT_INT}%${CTX_WARN}${RESET}"

# Duration
if [ "$DURATION_MIN" -gt 0 ]; then
    STATUS="$STATUS │ ${DURATION_MIN}min"
fi

# Cost (only if significant)
if [ -n "$COST_FMT" ]; then
    STATUS="$STATUS │ ${COST_FMT}"
fi

# Output the status line
echo -e "$STATUS"

# ============================================================================
# Background: Update bloon session with context metrics and alignment
# This runs async so it doesn't block the status line
# Pass task-id explicitly to avoid cwd mismatch (bl-185)
# ============================================================================

if [ -n "$SESSION_ID" ]; then
    # Update session metrics and alignment silently in background
    (
        bloon session update "$SESSION_ID" --context-pct "$CONTEXT_PCT" --cost "$COST" --json >/dev/null 2>&1
        # Update alignment state for next status line refresh (bl-179)
        if [ -n "$TASK_ID" ]; then
            bloon hook alignment-update --task-id "$TASK_ID" --json >/dev/null 2>&1
        else
            bloon hook alignment-update --json >/dev/null 2>&1
        fi
    ) &
fi

exit 0
