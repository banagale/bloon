#!/bin/bash
# Bloon Artifact Watcher
# Scans /tmp for markdown/text files and attaches them to bloon tasks
#
# This script runs periodically via launchd (every 5 minutes).
# It finds files and attaches them to tasks using these methods (in order):
#   1. Task ID from filename (e.g., bl-75-report.md → bl-75)
#   2. Session ID from filename (e.g., report-00000000-0000-4000-8000-000000000001-...md → lookup task)
#   3. Session ID from frontmatter → lookup linked task
#
# Session IDs in filenames ensure traceability even if file is copied/moved.
#
# Supports: .md, .txt files in /tmp and subdirectories
# Note: General /tmp backup is handled separately by agent-setup's backup_tmp_markdown.sh
#
# Installation: Installed automatically via `bloon hooks install --global`

# Version marker - synced with bloon Python package
BLOON_HOOKS_VERSION="0.1.0"

set -e

# Configuration
# Note: On macOS, /tmp is a symlink to /private/tmp. Use /private/tmp for find to work.
WATCH_DIR="${BLOON_ARTIFACT_WATCH_DIR:-/private/tmp}"
STATE_FILE="${BLOON_ARTIFACT_STATE:-$HOME/.bloon/artifact-watch.state}"
LOG_FILE="${BLOON_ARTIFACT_LOG:-$HOME/.bloon/artifact-watch.log}"
# Task ID pattern: 2-4 letter prefix + number (e.g., bl-75, pd-123, proj-42)
# Anchored at start of filename to avoid matching inside other words
TASK_ID_PATTERN='[a-z]{2,4}-[0-9]+'
# Session ID pattern: UUID (e.g., 00000000-0000-4000-8000-000000000001)
SESSION_ID_PATTERN='[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'

# Ensure directories exist
mkdir -p "$(dirname "$STATE_FILE")"
mkdir -p "$(dirname "$LOG_FILE")"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" >> "$LOG_FILE"
}

# Extract task ID from filename
# Examples: bl-75-report.md → bl-75, pd-123-notes.txt → pd-123
extract_task_from_filename() {
    local filename="$1"
    # Match pattern at start of filename or after common separators
    echo "$filename" | grep -oE "^$TASK_ID_PATTERN" | head -1
}

# Extract session ID from filename
# Example: report-00000000-0000-4000-8000-000000000001.md → 00000000-0000-4000-8000-000000000001
# Session ID can appear anywhere in filename (often at end for UI abbreviation)
extract_session_from_filename() {
    local filename="$1"
    echo "$filename" | grep -oiE "$SESSION_ID_PATTERN" | head -1
}

# Check if file has YAML frontmatter
has_frontmatter() {
    local file="$1"
    head -1 "$file" 2>/dev/null | grep -q '^---$'
}

# Check if string is a valid UUID (case-insensitive)
is_valid_uuid() {
    local id="$1"
    [[ "$id" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]]
}

# Extract task_id from YAML frontmatter
get_task_id_from_frontmatter() {
    local file="$1"

    # Only for files with frontmatter
    has_frontmatter "$file" || return 1

    # Extract frontmatter (between first and second ---)
    local frontmatter
    frontmatter=$(sed -n '2,/^---$/p' "$file" 2>/dev/null | sed '$d')

    if [ -z "$frontmatter" ]; then
        return 1
    fi

    # Parse task_id
    local task_id
    task_id=$(echo "$frontmatter" | grep -E '^task_id:' | sed 's/task_id:[[:space:]]*//' | tr -d '"'"'" | head -1)

    [ -n "$task_id" ] && echo "$task_id"
}

# Extract session_id from YAML frontmatter
get_session_id() {
    local file="$1"

    # Only for files with frontmatter
    has_frontmatter "$file" || return 1

    # Extract frontmatter (between first and second ---)
    local frontmatter
    frontmatter=$(sed -n '2,/^---$/p' "$file" 2>/dev/null | sed '$d')

    if [ -z "$frontmatter" ]; then
        return 1
    fi

    # Parse session_id
    local session_id
    session_id=$(echo "$frontmatter" | grep -E '^session_id:' | sed 's/session_id:[[:space:]]*//' | tr -d '"'"'" | head -1)

    # Validate it's a proper UUID (reject placeholders like "ongoing")
    if [ -n "$session_id" ] && ! is_valid_uuid "$session_id"; then
        log "Invalid session_id (not UUID): $session_id in $file"
        return 1
    fi

    [ -n "$session_id" ] && echo "$session_id"
}

# Lookup task from session_id via bloon
lookup_task_from_session() {
    local session_id="$1"

    [ -z "$session_id" ] && return 1

    # Query bloon for task linked to this session
    if command -v bloon &> /dev/null; then
        # bloon session list shows sessions with their linked tasks
        local task_id
        task_id=$(bloon session list --json 2>/dev/null | \
            jq -r ".[] | select(.id == \"$session_id\") | .task_id // empty" 2>/dev/null | \
            head -1)

        if [ -n "$task_id" ] && [ "$task_id" != "null" ]; then
            echo "$task_id"
            return 0
        fi
    fi
    return 1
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

# Check if file extension is supported
is_supported_file() {
    local file="$1"
    local ext="${file##*.}"
    ext=$(echo "$ext" | tr '[:upper:]' '[:lower:]')
    [[ "$ext" == "md" ]] || [[ "$ext" == "txt" ]]
}

# Determine task ID for a file
# Priority: 0) task_id from frontmatter, 1) task ID from filename, 2) session_id from filename, 3) session_id from frontmatter
determine_task() {
    local file="$1"
    local filename
    filename=$(basename "$file")

    # Method 0: Extract task_id directly from frontmatter (most reliable)
    local task_id
    task_id=$(get_task_id_from_frontmatter "$file")
    if [ -n "$task_id" ]; then
        # Verify task exists
        if command -v bloon &> /dev/null && bloon show "$task_id" &>/dev/null; then
            echo "$task_id"
            return 0
        fi
        log "Task ID from frontmatter not found in bloon: $task_id"
    fi

    # Method 1: Extract task ID from filename (e.g., bl-75-report.md)
    task_id=$(extract_task_from_filename "$filename")
    if [ -n "$task_id" ]; then
        # Verify task exists
        if command -v bloon &> /dev/null && bloon show "$task_id" &>/dev/null; then
            echo "$task_id"
            return 0
        fi
        log "Task ID from filename not found in bloon: $task_id"
    fi

    # Method 2: Extract session_id from filename and lookup task
    # Session IDs in filenames stay with the file if copied/moved
    local session_id
    session_id=$(extract_session_from_filename "$filename")
    if [ -n "$session_id" ]; then
        task_id=$(lookup_task_from_session "$session_id")
        if [ -n "$task_id" ]; then
            echo "$task_id"
            return 0
        fi
        log "No task linked to session (from filename): $session_id"
    fi

    # Method 3: Lookup via session_id from frontmatter (for .md/.txt files)
    session_id=$(get_session_id "$file")
    if [ -n "$session_id" ]; then
        task_id=$(lookup_task_from_session "$session_id")
        if [ -n "$task_id" ]; then
            echo "$task_id"
            return 0
        fi
        log "No task linked to session (from frontmatter): $session_id"
    fi

    return 1
}

# Process a single file
process_file() {
    local file="$1"
    local filename
    filename=$(basename "$file")

    # Skip unsupported file types
    is_supported_file "$file" || return 0

    # Skip if already processed
    was_processed "$file" && return 0

    # Determine which task this file belongs to
    local task_id
    task_id=$(determine_task "$file") || true

    if [ -z "$task_id" ]; then
        log "No task found for: $filename (no filename pattern or session link)"
        return 0
    fi

    # Attach to task
    if command -v bloon &> /dev/null; then
        if bloon attachment add "$task_id" "$file" --label "auto-collected" 2>/dev/null; then
            log "Attached to $task_id: $filename"
            mark_processed "$file"
        else
            log "Failed to attach to $task_id: $filename"
        fi
    else
        log "bloon command not found"
    fi
}

# Main
main() {
    log "Artifact watcher scan starting"

    # Find .md and .txt files modified in last 10 minutes
    # Search in subdirectories too (common for Claude Code scratchpad)
    # Limit depth to avoid scanning too deeply
    find "$WATCH_DIR" -maxdepth 3 \( -name "*.md" -o -name "*.txt" \) -type f -mmin -10 2>/dev/null | while read -r file; do
        # Skip system directories
        [[ "$file" =~ /\.Trash/ ]] && continue
        [[ "$file" =~ /com\.apple\. ]] && continue

        process_file "$file"
    done

    log "Artifact watcher scan complete"
}

main "$@"
