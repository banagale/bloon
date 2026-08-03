#!/usr/bin/env bash
#
# start-gather.sh - Parallel data gathering for /start skill
#
# Runs all independent data collection calls in parallel and outputs
# a single JSON object to stdout. Designed to replace 10+ sequential
# bash calls in the /start skill with a single invocation.
#
# Usage:
#   start-gather.sh /path/to/repo/root [--bloon] [--worktree]
#
# Arguments:
#   $1          REPO_ROOT (required) - absolute path to the git repo root
#   --bloon     Bloon project detected (has project-config.yaml + bloon installed)
#   --worktree  Worktree-managed project (has .worktrees.json)
#   --project NAME  Scope bloon data to this project (optional; uses cwd auto-detection if absent)
#
# Output:
#   JSON object to stdout with all gathered data.
#   Errors/warnings go to stderr.
#
# Dependencies:
#   - jq (required, fails fast if missing)
#   - bloon (optional, returns nulls/empty if missing)
#   - wt-context.sh, wt-status.sh (optional, for worktree data)
#

set -euo pipefail

# --- Preflight: jq is required ---
if ! command -v jq &>/dev/null; then
    echo "start-gather.sh: jq is required but not found in PATH" >&2
    exit 1
fi

# --- Parse arguments ---
REPO_ROOT="${1:-}"
if [ -z "$REPO_ROOT" ]; then
    echo "start-gather.sh: REPO_ROOT argument is required" >&2
    echo "Usage: start-gather.sh /path/to/repo [--bloon] [--worktree]" >&2
    exit 1
fi

IS_BLOON=false
IS_WORKTREE=false
PROJECT=""

shift
while [ $# -gt 0 ]; do
    case "$1" in
        --bloon)    IS_BLOON=true ;;
        --worktree) IS_WORKTREE=true ;;
        --project)
            shift
            PROJECT="${1:-}"
            if [ -z "$PROJECT" ]; then
                echo "start-gather.sh: --project requires a value" >&2
                exit 1
            fi
            ;;
        *)
            echo "start-gather.sh: unknown flag: $1" >&2
            exit 1
            ;;
    esac
    shift
done

# Resolve bloon project name from --project argument.
# The caller may pass a repo name (e.g., "orchestrator-repo") that differs from
# the bloon project name (e.g., "orchestrator"). Resolve by:
#   1. Check if --project matches an existing bloon project name exactly
#   2. If not, try matching via the current-task file prefix
#   3. If still no match, use the value as-is (best effort)
if [ -n "$PROJECT" ] && [ "$IS_BLOON" = true ]; then
    # Check if the project name exists in bloon
    if ! bloon list --project "$PROJECT" --json --limit 1 &>/dev/null 2>&1 || \
       [ "$(bloon list --project "$PROJECT" --json --limit 1 2>/dev/null)" = "[]" ]; then
        # Project name didn't match. Try resolving from current-task prefix.
        resolved=""
        if [ -f "$REPO_ROOT/.claude/current-task" ]; then
            task_id=$(cat "$REPO_ROOT/.claude/current-task" 2>/dev/null | tr -d '[:space:]')
            if [ -n "$task_id" ]; then
                # Extract prefix (e.g., "or" from "or-134")
                prefix=$(echo "$task_id" | sed 's/-[0-9]*$//')
                if [ -n "$prefix" ]; then
                    # Look up project by prefix
                    resolved=$(bloon project list --json 2>/dev/null | \
                        jq -r --arg pfx "$prefix" '.[] | select(.prefix == $pfx) | .name' 2>/dev/null)
                fi
            fi
        fi
        if [ -n "$resolved" ] && [ "$resolved" != "null" ]; then
            PROJECT="$resolved"
        fi
        # If still unresolved, keep original value (bloon commands will just return empty)
    fi
fi

# Build project scoping flag for bloon commands
PROJECT_FLAG=""
if [ -n "$PROJECT" ]; then
    PROJECT_FLAG="-p $PROJECT"
fi

# --- Temp directory for parallel outputs, cleaned up on exit ---
TMPDIR_GATHER=$(mktemp -d "${TMPDIR:-/tmp}/start-gather.XXXXXX")
trap 'rm -rf "$TMPDIR_GATHER"' EXIT

# Initialize all output files with safe defaults
echo '[]'   > "$TMPDIR_GATHER/queue.json"
echo 'null' > "$TMPDIR_GATHER/focus_task_id.txt"
echo 'null' > "$TMPDIR_GATHER/focus_task_json.json"
echo '[]'   > "$TMPDIR_GATHER/suggestions.json"
echo '[]'   > "$TMPDIR_GATHER/recent_done.json"
echo '[]'   > "$TMPDIR_GATHER/recent_created.json"
echo 'null' > "$TMPDIR_GATHER/worktree_context.json"
echo 'null' > "$TMPDIR_GATHER/worktree_status.txt"
echo 'null' > "$TMPDIR_GATHER/current_md.txt"
echo '[]'   > "$TMPDIR_GATHER/p0_alerts.json"
echo 'null' > "$TMPDIR_GATHER/tm_backup.txt"
echo 'null' > "$TMPDIR_GATHER/continuation_docs.txt"

# --- Helper: validate JSON or return fallback ---
validate_json_array() {
    local file="$1"
    local fallback="${2:-[]}"
    if [ -s "$file" ] && jq -e 'type == "array"' "$file" &>/dev/null; then
        return 0
    else
        echo "$fallback" > "$file"
        return 0
    fi
}

validate_json_object() {
    local file="$1"
    local fallback="${2:-null}"
    if [ -s "$file" ] && jq -e 'type == "object"' "$file" &>/dev/null; then
        return 0
    else
        echo "$fallback" > "$file"
        return 0
    fi
}

# --- Launch parallel jobs ---

# 1. Queue check (bloon only)
if [ "$IS_BLOON" = true ]; then
    (
        result=$(bloon queue list --json 2>/dev/null) || result="[]"
        if [ -n "$PROJECT" ]; then
            # Filter queue to items belonging to this project
            result=$(echo "$result" | jq --arg p "$PROJECT" '[.[] | select(.project == $p)]' 2>/dev/null) || result="[]"
        fi
        echo "$result" > "$TMPDIR_GATHER/queue.json"
    ) &
fi

# 2. Focus check (bloon only, needs REPO_ROOT for .claude/current-task)
if [ "$IS_BLOON" = true ]; then
    (
        task_id=""
        if [ -f "$REPO_ROOT/.claude/current-task" ]; then
            task_id=$(cat "$REPO_ROOT/.claude/current-task" 2>/dev/null | tr -d '[:space:]')
        fi
        if [ -n "$task_id" ]; then
            echo "\"$task_id\"" > "$TMPDIR_GATHER/focus_task_id.txt"
            task_json=$(bloon show "$task_id" --json 2>/dev/null) || task_json="null"
            echo "$task_json" > "$TMPDIR_GATHER/focus_task_json.json"
        fi
    ) &
fi

# 3. Suggestions (bloon only)
if [ "$IS_BLOON" = true ]; then
    (
        result=$(bloon suggest --json --limit 5 $PROJECT_FLAG 2>/dev/null) || result="[]"
        echo "$result" > "$TMPDIR_GATHER/suggestions.json"
    ) &
fi

# 4. Recent done (bloon only)
if [ "$IS_BLOON" = true ]; then
    (
        result=$(bloon list --status done --sort recent --limit 3 --json $PROJECT_FLAG 2>/dev/null) || result="[]"
        echo "$result" > "$TMPDIR_GATHER/recent_done.json"
    ) &
fi

# 5. Recent created (bloon only)
if [ "$IS_BLOON" = true ]; then
    (
        result=$(bloon list --sort newest --limit 5 --json $PROJECT_FLAG 2>/dev/null) || result="[]"
        echo "$result" > "$TMPDIR_GATHER/recent_created.json"
    ) &
fi

# 6. Worktree context (worktree-managed only)
if [ "$IS_WORKTREE" = true ]; then
    (
        if command -v wt-context.sh &>/dev/null; then
            result=$(wt-context.sh --json 2>/dev/null) || result="null"
            echo "$result" > "$TMPDIR_GATHER/worktree_context.json"
        fi
    ) &
fi

# 7. Worktree status (worktree-managed only)
if [ "$IS_WORKTREE" = true ]; then
    (
        if command -v wt-status.sh &>/dev/null; then
            result=$(wt-status.sh --no-fetch 2>/dev/null) || result=""
            if [ -n "$result" ]; then
                # Store as JSON string
                echo "$result" > "$TMPDIR_GATHER/worktree_status.txt"
            fi
        fi
    ) &
fi

# 8. current.md (needs REPO_ROOT)
(
    if [ -f "$REPO_ROOT/current.md" ]; then
        # Store raw content; will be converted to JSON string by jq later
        cp "$REPO_ROOT/current.md" "$TMPDIR_GATHER/current_md.txt"
    fi
) &

# 9. P0 alerts (bloon only, global scope)
if [ "$IS_BLOON" = true ]; then
    (
        result=$(bloon list --priority 0 --json --global 2>/dev/null) || result="[]"
        echo "$result" > "$TMPDIR_GATHER/p0_alerts.json"
    ) &
fi

# 10. Time Machine backup check (always, no dependencies)
(
    tm_script="$HOME/code/projects/agent-setup/utils/check_tm_backup.sh"
    if [ -x "$tm_script" ]; then
        result=$("$tm_script" 2>/dev/null) || result=""
        if [ -n "$result" ]; then
            echo "$result" > "$TMPDIR_GATHER/tm_backup.txt"
        fi
    fi
) &

# 11. Continuation docs (always, uses REPO_ROOT to derive project name)
(
    project_name="$(basename "$REPO_ROOT")"
    # Strip worktree suffixes (-wb1, -wb2, etc.) to get canonical project name
    canonical_name="$(echo "$project_name" | sed 's/-wb[0-9]*$//')"
    # Find recent continuation docs for this project (either exact or canonical name)
    docs=""
    for pattern in "$canonical_name" "$project_name"; do
        found=$(ls -t /tmp/continuation-${pattern}*.md 2>/dev/null | head -3)
        if [ -n "$found" ]; then
            docs="$found"
            break
        fi
    done
    if [ -n "$docs" ]; then
        echo "$docs" > "$TMPDIR_GATHER/continuation_docs.txt"
    fi
) &

# --- Wait for all background jobs ---
wait

# --- Validate JSON outputs ---
validate_json_array "$TMPDIR_GATHER/queue.json"
validate_json_array "$TMPDIR_GATHER/suggestions.json"
validate_json_array "$TMPDIR_GATHER/recent_done.json"
validate_json_array "$TMPDIR_GATHER/recent_created.json"
validate_json_array "$TMPDIR_GATHER/p0_alerts.json"

# Validate focus_task_json (object or null)
focus_json_file="$TMPDIR_GATHER/focus_task_json.json"
if [ -s "$focus_json_file" ]; then
    content=$(cat "$focus_json_file")
    if [ "$content" != "null" ]; then
        if ! jq -e 'type == "object"' "$focus_json_file" &>/dev/null; then
            echo "null" > "$focus_json_file"
        fi
    fi
fi

# Validate worktree_context (object or null)
wt_ctx_file="$TMPDIR_GATHER/worktree_context.json"
if [ -s "$wt_ctx_file" ]; then
    content=$(cat "$wt_ctx_file")
    if [ "$content" != "null" ]; then
        if ! jq -e 'type == "object"' "$wt_ctx_file" &>/dev/null; then
            echo "null" > "$wt_ctx_file"
        fi
    fi
fi

# --- Compose final JSON output ---
# Read text fields as JSON strings (handle null sentinels)
read_as_json_string() {
    local file="$1"
    if [ ! -s "$file" ]; then
        echo "null"
        return
    fi
    local content
    content=$(cat "$file")
    if [ "$content" = "null" ]; then
        echo "null"
        return
    fi
    # Convert to JSON string
    jq -Rs '.' "$file"
}

FOCUS_TASK_ID=$(cat "$TMPDIR_GATHER/focus_task_id.txt")
WORKTREE_STATUS=$(read_as_json_string "$TMPDIR_GATHER/worktree_status.txt")
CURRENT_MD=$(read_as_json_string "$TMPDIR_GATHER/current_md.txt")
TM_BACKUP=$(read_as_json_string "$TMPDIR_GATHER/tm_backup.txt")
CONTINUATION_DOCS=$(read_as_json_string "$TMPDIR_GATHER/continuation_docs.txt")

jq -n \
    --slurpfile queue "$TMPDIR_GATHER/queue.json" \
    --argjson focus_task_id "$FOCUS_TASK_ID" \
    --slurpfile focus_task_json "$TMPDIR_GATHER/focus_task_json.json" \
    --slurpfile suggestions "$TMPDIR_GATHER/suggestions.json" \
    --slurpfile recent_done "$TMPDIR_GATHER/recent_done.json" \
    --slurpfile recent_created "$TMPDIR_GATHER/recent_created.json" \
    --slurpfile worktree_context "$TMPDIR_GATHER/worktree_context.json" \
    --argjson worktree_status "$WORKTREE_STATUS" \
    --argjson current_md "$CURRENT_MD" \
    --slurpfile p0_alerts "$TMPDIR_GATHER/p0_alerts.json" \
    --argjson tm_backup "$TM_BACKUP" \
    --argjson continuation_docs "$CONTINUATION_DOCS" \
    '{
        queue: $queue[0],
        focus: {
            task_id: $focus_task_id,
            task_json: $focus_task_json[0]
        },
        suggestions: $suggestions[0],
        recent_done: $recent_done[0],
        recent_created: $recent_created[0],
        worktree_context: $worktree_context[0],
        worktree_status: $worktree_status,
        current_md: $current_md,
        p0_alerts: $p0_alerts[0],
        tm_backup: $tm_backup,
        continuation_docs: $continuation_docs
    }'
