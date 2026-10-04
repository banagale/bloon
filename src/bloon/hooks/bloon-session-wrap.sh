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

source "$(dirname "${BASH_SOURCE[0]}")/bloon-focus-lib.sh"

# Read JSON input
INPUT=$(cat)

# Check if stop hook is already active (prevent infinite loops)
STOP_ACTIVE=$(echo "$INPUT" | jq -r '.stop_hook_active // false')
if [ "$STOP_ACTIVE" = "true" ]; then
    exit 0
fi

CWD=$(echo "$INPUT" | jq -r '.cwd // empty')
TASK_ID=$(bloon_focus_read "$CWD")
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
