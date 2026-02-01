#!/bin/bash
# Bloon Artifact Watcher
# Scans /tmp for markdown files with YAML frontmatter and attaches them to focused tasks
#
# This script runs periodically via launchd (every 5 minutes).
# It finds files with bloon-style frontmatter and attaches them to the current task.
#
# Note: General /tmp backup is handled separately by agent-setup's backup_tmp_markdown.sh
# This script focuses specifically on attaching artifacts to bloon tasks.
#
# Installation: Installed automatically via `bloon hooks install --global`

set -e

# Configuration
# Note: On macOS, /tmp is a symlink to /private/tmp. Use /private/tmp for find to work.
WATCH_DIR="${BLOON_ARTIFACT_WATCH_DIR:-/private/tmp}"
STATE_FILE="${BLOON_ARTIFACT_STATE:-$HOME/.bloon/artifact-watch.state}"
LOG_FILE="${BLOON_ARTIFACT_LOG:-$HOME/.bloon/artifact-watch.log}"

# Ensure directories exist
mkdir -p "$(dirname "$STATE_FILE")"
mkdir -p "$(dirname "$LOG_FILE")"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" >> "$LOG_FILE"
}

# Check if file has YAML frontmatter
has_frontmatter() {
    local file="$1"
    head -1 "$file" 2>/dev/null | grep -q '^---$'
}

# Parse YAML frontmatter from a file
parse_frontmatter() {
    local file="$1"

    # Extract frontmatter (between first and second ---)
    local frontmatter
    frontmatter=$(sed -n '2,/^---$/p' "$file" 2>/dev/null | sed '$d')

    if [ -z "$frontmatter" ]; then
        return 1
    fi

    # Parse key fields using grep/sed (simple YAML parsing)
    local session_id project
    session_id=$(echo "$frontmatter" | grep -E '^session_id:' | sed 's/session_id:[[:space:]]*//' | tr -d '"'"'" || echo "")
    project=$(echo "$frontmatter" | grep -E '^project:' | sed 's/project:[[:space:]]*//' | tr -d '"'"'" || echo "")

    echo "SESSION_ID=$session_id"
    echo "PROJECT=$project"
}

# Get current focused task
get_focused_task() {
    # Check common locations for current-task file
    for task_file in \
        "$HOME/.claude/current-task" \
        ".claude/current-task"; do
        if [ -f "$task_file" ]; then
            cat "$task_file" | tr -d '[:space:]'
            return
        fi
    done
    echo ""
}

# Check if file was already processed (by hash)
was_processed() {
    local file="$1"
    local hash
    hash=$(md5 -q "$file" 2>/dev/null || md5sum "$file" 2>/dev/null | cut -d' ' -f1)

    if [ -f "$STATE_FILE" ] && grep -q "^$hash$" "$STATE_FILE" 2>/dev/null; then
        return 0  # Already processed
    fi
    return 1  # Not processed
}

# Mark file as processed
mark_processed() {
    local file="$1"
    local hash
    hash=$(md5 -q "$file" 2>/dev/null || md5sum "$file" 2>/dev/null | cut -d' ' -f1)
    echo "$hash" >> "$STATE_FILE"

    # Keep state file from growing indefinitely (last 1000 entries)
    if [ -f "$STATE_FILE" ]; then
        tail -1000 "$STATE_FILE" > "$STATE_FILE.tmp" && mv "$STATE_FILE.tmp" "$STATE_FILE"
    fi
}

# Process a single file
process_file() {
    local file="$1"
    local filename
    filename=$(basename "$file")

    # Skip if not markdown
    [[ "$filename" =~ \.md$ ]] || return 0

    # Skip if no frontmatter
    has_frontmatter "$file" || return 0

    # Skip if already processed
    was_processed "$file" && return 0

    # Parse frontmatter
    local frontmatter_data
    frontmatter_data=$(parse_frontmatter "$file") || return 0
    eval "$frontmatter_data"

    # Get focused task
    local focused_task
    focused_task=$(get_focused_task)

    if [ -z "$focused_task" ]; then
        log "No focused task, skipping: $filename"
        return 0
    fi

    # Attach to task
    if command -v bloon &> /dev/null; then
        if bloon attachment add "$focused_task" "$file" --label "auto-collected" 2>/dev/null; then
            log "Attached to $focused_task: $filename"
            mark_processed "$file"
        else
            log "Failed to attach to $focused_task: $filename"
        fi
    else
        log "bloon command not found"
    fi
}

# Main
main() {
    # Find .md files modified in last 10 minutes
    find "$WATCH_DIR" -maxdepth 1 -name "*.md" -type f -mmin -10 2>/dev/null | while read -r file; do
        process_file "$file"
    done
}

main "$@"
