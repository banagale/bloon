#!/bin/bash
# Bloon git post-commit hook
# Logs commits to the currently focused task
#
# Install via: bloon hooks install --git
# Or manually: cp bloon-git-post-commit.sh .git/hooks/post-commit

# Version marker - synced with bloon Python package
BLOON_HOOKS_VERSION="0.1.0"

set -e

# Find the current task from .claude/current-task
# Walk up from current directory to find project root
find_current_task() {
    local dir="$PWD"
    while [ "$dir" != "/" ]; do
        if [ -f "$dir/.claude/current-task" ]; then
            cat "$dir/.claude/current-task" 2>/dev/null | tr -d '[:space:]'
            return 0
        fi
        dir=$(dirname "$dir")
    done
    return 1
}

TASK_ID=$(find_current_task)
if [ -z "$TASK_ID" ]; then
    # No task focused, nothing to log
    exit 0
fi

# Get commit info
COMMIT_HASH=$(git rev-parse HEAD 2>/dev/null)
COMMIT_SHORT=$(git rev-parse --short HEAD 2>/dev/null)
COMMIT_MSG=$(git log -1 --pretty=%s 2>/dev/null)
BRANCH=$(git rev-parse --abbrev-ref HEAD 2>/dev/null)

if [ -z "$COMMIT_HASH" ]; then
    # Not in a git repo or commit failed
    exit 0
fi

# Log the commit to bloon as a checkpoint
# Use checkpoint event type with commit details in the note
NOTE="Commit $COMMIT_SHORT: $COMMIT_MSG"

# Check if bloon is available
if ! command -v bloon &> /dev/null; then
    # Try uv run bloon
    if command -v uv &> /dev/null; then
        uv run bloon checkpoint "$TASK_ID" "$NOTE" --json 2>/dev/null || true
    fi
else
    bloon checkpoint "$TASK_ID" "$NOTE" --json 2>/dev/null || true
fi

exit 0
