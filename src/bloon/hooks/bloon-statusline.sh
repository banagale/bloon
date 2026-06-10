#!/bin/bash
# Bloon Status Line Script
# Displays: WB1 | 🟢 [task-id] Title | 45% ctx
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

# Convert hex color to ANSI true color escape sequence
hex_to_ansi() {
    local hex="${1#\#}"
    local r=$((16#${hex:0:2}))
    local g=$((16#${hex:2:2}))
    local b=$((16#${hex:4:2}))
    printf '\033[38;2;%d;%d;%dm' "$r" "$g" "$b"
}

# Detect worktree name and color from project-config.yaml
detect_worktree_info() {
    local cwd="$1"
    local name=""
    local color=""

    # Check if we're in a git repo
    if ! git -C "$cwd" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
        echo "|"
        return
    fi

    # Walk up from cwd looking for a directory basename matching `-wb<N>$`
    # so nested work (e.g. a product repo checked out under
    # `<worktree-root>/repos/<product>`) still resolves to the worktree name.
    # Falls back to "Primary" when no match is found anywhere up the tree.
    local probe="$cwd"
    local root="$cwd"
    while [ -n "$probe" ] && [ "$probe" != "/" ]; do
        local b
        b=$(basename "$probe")
        if [[ "$b" =~ -wb([0-9]+)$ ]]; then
            name="WB${BASH_REMATCH[1]}"
            root="$probe"
            break
        fi
        probe=$(dirname "$probe")
    done
    if [ -z "$name" ]; then
        name="Primary"
    fi

    # Get color from project-config.yaml at the resolved worktree root,
    # which may be an ancestor of cwd when we're inside a nested repo.
    local config_file="$root/project-config.yaml"
    if [ -f "$config_file" ]; then
        local wt_name=$(echo "$name" | tr '[:upper:]' '[:lower:]')
        color=$(python3 -c "
import yaml
try:
    with open('$config_file') as f:
        cfg = yaml.safe_load(f)
    for wt in cfg.get('worktrees', []):
        if wt.get('name') == '$wt_name':
            print(wt.get('meta', {}).get('color', ''))
            break
except:
    pass
" 2>/dev/null)
    fi

    echo "${name}|${color}"
}

# Read JSON input from stdin
INPUT=$(cat)

# Extract fields
SESSION_ID=$(echo "$INPUT" | jq -r '.session_id // empty')
CWD=$(echo "$INPUT" | jq -r '.cwd // empty')
MODEL=$(echo "$INPUT" | jq -r '.model.display_name // "Claude"')
CONTEXT_PCT=$(echo "$INPUT" | jq -r '.context_window.used_percentage // 0')

# Detect worktree
WORKTREE_NAME=""
WORKTREE_COLOR=""
if [ -n "$CWD" ]; then
    WT_INFO=$(detect_worktree_info "$CWD")
    WORKTREE_NAME="${WT_INFO%%|*}"
    WORKTREE_COLOR="${WT_INFO##*|}"
fi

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

# Determine context color based on percentage
CONTEXT_INT=${CONTEXT_PCT%.*}

# Sidecar: write the context % to /tmp/claude-context/<session_id>.pct on every
# render. Agents cannot see their own context usage, so the mailman worker
# protocol reads this file (`cat /tmp/claude-context/$CLAUDE_SESSION_ID.pct`) and
# the orchestrator reads it to track each lane. Atomic write avoids partial reads.
if [ -n "$SESSION_ID" ] && [ -n "$CONTEXT_INT" ]; then
    mkdir -p /tmp/claude-context 2>/dev/null
    PCT_TMP="/tmp/claude-context/${SESSION_ID}.pct.$$"
    if printf '%s\n' "$CONTEXT_INT" > "$PCT_TMP" 2>/dev/null; then
        mv -f "$PCT_TMP" "/tmp/claude-context/${SESSION_ID}.pct" 2>/dev/null || rm -f "$PCT_TMP" 2>/dev/null
    fi
fi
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

# Worktree section (with color from project-config.yaml)
if [ -n "$WORKTREE_NAME" ]; then
    if [ -n "$WORKTREE_COLOR" ]; then
        WT_ANSI=$(hex_to_ansi "$WORKTREE_COLOR")
        STATUS="${WT_ANSI}${BOLD}${WORKTREE_NAME}${RESET} │ "
    else
        STATUS="${BOLD}${WORKTREE_NAME}${RESET} │ "
    fi
fi

# Task section with alignment icon
if [ -n "$TASK_ID" ]; then
    if [ -n "$TASK_TITLE" ]; then
        STATUS="${STATUS}${ALIGNMENT_ICON} ${BOLD}[${TASK_ID}]${RESET} ${TASK_TITLE}"
    else
        STATUS="${STATUS}${ALIGNMENT_ICON} ${BOLD}[${TASK_ID}]${RESET}"
    fi
else
    STATUS="${STATUS}${ALIGNMENT_ICON} [no task]"
fi

# Add separator
STATUS="$STATUS │"

# Context usage
STATUS="$STATUS ${CTX_COLOR}${CONTEXT_INT}%${CTX_WARN}${RESET}"

# Output the status line
echo -e "$STATUS"

# ============================================================================
# Background: Update bloon session with context metrics and alignment
# This runs async so it doesn't block the status line
# Pass task-id explicitly to avoid cwd mismatch (bl-185)
# ============================================================================

if [ -n "$SESSION_ID" ]; then
    # Sidecar: expose context % to the session's own agent (mailman context-refresh protocol).
    # Agents cannot see their own context usage; the statusline can. One file per session,
    # overwritten every render, read via: cat /tmp/claude-context/$CLAUDE_SESSION_ID.pct
    mkdir -p /tmp/claude-context 2>/dev/null
    printf '%s' "$CONTEXT_PCT" > "/tmp/claude-context/${SESSION_ID}.pct" 2>/dev/null

    # Update session metrics and alignment silently in background
    (
        bloon session update "$SESSION_ID" --context-pct "$CONTEXT_PCT" --json >/dev/null 2>&1
        # Update alignment state for next status line refresh (bl-179)
        if [ -n "$TASK_ID" ]; then
            bloon hook alignment-update --task-id "$TASK_ID" --json >/dev/null 2>&1
        else
            bloon hook alignment-update --json >/dev/null 2>&1
        fi
    ) &
fi

exit 0
