#!/bin/bash
# Bloon Stop hook for artifact attachment prompts
# Scans /tmp for recent markdown/text files and prompts attachment
#
# Input (JSON on stdin):
#   session_id, transcript_path, cwd, stop_hook_active
#
# Install via: bloon hooks install

# Version marker - synced with bloon Python package
BLOON_HOOKS_VERSION="0.1.0"

set -e

# Read JSON input
INPUT=$(cat)

# Check if stop hook is already active (prevent infinite loops)
STOP_ACTIVE=$(echo "$INPUT" | jq -r '.stop_hook_active // false')
if [ "$STOP_ACTIVE" = "true" ]; then
    exit 0
fi

# Find the current task from .claude/current-task
CWD=$(echo "$INPUT" | jq -r '.cwd // empty')
if [ -z "$CWD" ]; then
    CWD="$PWD"
fi

find_current_task() {
    local dir="$CWD"
    while [ "$dir" != "/" ]; do
        if [ -f "$dir/.claude/current-task" ]; then
            cat "$dir/.claude/current-task" 2>/dev/null | tr -d '[:space:]'
            return 0
        fi
        dir=$(dirname "$dir")
    done
    return 1
}

TASK_ID=$(find_current_task) || true
if [ -z "$TASK_ID" ]; then
    # No task focused, nothing to do
    exit 0
fi

# Scan /tmp for recent markdown/text files (modified in last 2 hours)
# Exclude common temp patterns
ARTIFACTS=$(find /tmp -maxdepth 1 -type f \( -name "*.md" -o -name "*.txt" \) -mmin -120 2>/dev/null | \
    grep -v "^/tmp/\." | \
    grep -v "launchd\|com\.apple" | \
    head -10)

if [ -z "$ARTIFACTS" ]; then
    # No artifacts found
    exit 0
fi

# Count artifacts
ARTIFACT_COUNT=$(echo "$ARTIFACTS" | wc -l | tr -d ' ')

# Build list of artifact names
ARTIFACT_LIST=$(echo "$ARTIFACTS" | xargs -I{} basename {} | tr '\n' ', ' | sed 's/,$//')

# Block stop and prompt attachment
# Exit code 2 signals blocking; reason on stderr is shown to Claude
echo "Found $ARTIFACT_COUNT artifact(s) in /tmp for task $TASK_ID: $ARTIFACT_LIST. Consider 'bloon attachment add $TASK_ID <file>' before ending." >&2
exit 2
