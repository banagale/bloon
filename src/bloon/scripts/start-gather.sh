#!/usr/bin/env bash
#
# start-gather.sh - Parallel data gathering for /start skill
#
# Runs all independent data collection calls in parallel and outputs
# a single JSON object to stdout. Designed to replace 10+ sequential
# bash calls in the /start skill with a single invocation.
#
# Usage:
#   bloon start-gather /path/to/repo/root [--bloon] [--worktree]
#   (or run this file directly; it ships inside the bloon package)
#
# Arguments:
#   $1          REPO_ROOT (required) - absolute path to the git repo root
#   --bloon     Bloon project detected (has project-config.yaml + bloon installed)
#   --worktree  Worktree-managed project: run the optional worktree helpers
#   --project NAME  Scope bloon data to this project (optional; uses cwd auto-detection if absent)
#
# Output:
#   JSON object to stdout with all gathered data. Every query and helper runs in
#   REPO_ROOT, so worktree focus and exclusions belong to that worktree. A
#   query that fails or does not print exactly one JSON document of the
#   expected type leaves its field null (a successful empty result is
#   [] or null-by-design) and adds {"field", "message"} to "errors". The
#   "project" object reports the requested scope, the scope used and how it
#   was resolved. "p0_alerts" is deliberately global and ignores the scope.
#
# Dependencies:
#   - jq (required, fails fast if missing)
#   - bloon (optional, returns nulls/empty if missing)
#   - optional worktree helpers, named by two environment variables:
#       BLOON_WORKTREE_CONTEXT_CMD  prints a JSON object  -> worktree_context
#       BLOON_WORKTREE_STATUS_CMD   prints a text summary -> worktree_status
#     Each is run with bash -c; unset leaves the field null.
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

# --- Temp directory for parallel outputs, cleaned up on exit ---
TMPDIR_GATHER=$(mktemp -d "${TMPDIR:-/tmp}/start-gather.XXXXXX")
trap 'rm -rf "$TMPDIR_GATHER"' EXIT
mkdir "$TMPDIR_GATHER/errors"

# --- Helper: record a failed query for the "errors" output ---
# Each failure is a file named after its output field holding the message.
record_error() {
    local field="$1"
    local message="$2"
    printf '%s' "$message" > "$TMPDIR_GATHER/errors/$field"
}

# --- Helper: run a command in REPO_ROOT, keep its stdout or record its failure ---
# Usage: run_query FIELD OUTFILE COMMAND...
# On a nonzero exit the field's stderr (or exit status) becomes its error.
run_query() {
    local field="$1"
    local out="$2"
    shift 2
    local err="$TMPDIR_GATHER/$field.stderr"
    local status=0
    (cd "$REPO_ROOT" && "$@") > "$out" 2> "$err" || status=$?
    [ "$status" -eq 0 ] && return 0
    local message
    message=$(tail -c 500 "$err" | tr '\n' ' ' | sed 's/[[:space:]]*$//')
    record_error "$field" "${message:-exited with status $status}"
    echo 'null' > "$out"
    return 1
}

# --- Helper: does FILE hold exactly one JSON document of TYPE? ---
is_single_json() {
    jq -se --arg t "$2" 'length == 1 and (.[0] | type == $t)' "$1" &>/dev/null
}

# Validate the status fields used for focus and project resolution.
is_focus_status() {
    is_single_json "$1" object &&
        jq -e '
            def nonempty_string: type == "string" and length > 0;
            has("current_focus") and (.current_focus | . == null or nonempty_string)
            and has("focus_task")
            and (.focus_task | . == null or (type == "object" and (.project | nonempty_string)))
        ' "$1" &>/dev/null
}

# Resolve the bloon project for --project. The caller may pass a repo name
# (e.g., "orchestrator-repo") that differs from the bloon project name (e.g.,
# "orchestrator"). Resolution:
#   1. A registered project of that name is used as-is, even with no tasks.
#   2. A name that is not registered falls back to the focused task's project.
#   3. If the project list cannot be read, the name is kept unverified and the
#      failure is reported; it never silently switches to another project.
PROJECT_REQUESTED="$PROJECT"
PROJECT_RESOLUTION="null"
if [ -n "$PROJECT" ] && [ "$IS_BLOON" = true ]; then
    projects_file="$TMPDIR_GATHER/projects.json"
    if run_query project "$projects_file" bloon project list --json; then
        if ! is_single_json "$projects_file" array ||
            ! jq -e 'all(.[]; type == "object" and (.name | type == "string" and length > 0))' \
                "$projects_file" &>/dev/null; then
            record_error project "malformed output (expected a project list with non-empty names)"
            PROJECT_RESOLUTION="unverified"
        elif jq -e --arg p "$PROJECT" 'any(.[]; .name == $p)' "$projects_file" &>/dev/null; then
            PROJECT_RESOLUTION="registered"
        else
            focus_file="$TMPDIR_GATHER/project_focus.json"
            if run_query project "$focus_file" bloon status --json; then
                if is_focus_status "$focus_file"; then
                    resolved=$(jq -r '.focus_task.project // empty' "$focus_file")
                    if [ -n "$resolved" ]; then
                        PROJECT="$resolved"
                        PROJECT_RESOLUTION="focus"
                    else
                        PROJECT_RESOLUTION="unregistered"
                    fi
                else
                    record_error project "malformed output (expected one JSON status object with focus fields)"
                    PROJECT_RESOLUTION="unverified"
                fi
            else
                PROJECT_RESOLUTION="unverified"
            fi
        fi
    else
        PROJECT_RESOLUTION="unverified"
    fi
elif [ -n "$PROJECT" ]; then
    PROJECT_RESOLUTION="unverified"
fi

# Project scoping flags for bloon commands (an array keeps names intact)
PROJECT_ARGS=()
if [ -n "$PROJECT" ]; then
    PROJECT_ARGS=(-p "$PROJECT")
fi

# Initialize all output files with safe defaults
echo '[]'   > "$TMPDIR_GATHER/queue.json"
echo 'null' > "$TMPDIR_GATHER/focus_task_id.txt"
echo 'null' > "$TMPDIR_GATHER/focus_task_json.json"
echo '[]'   > "$TMPDIR_GATHER/suggestions.json"
echo '[]'   > "$TMPDIR_GATHER/recent_done.json"
echo '[]'   > "$TMPDIR_GATHER/recent_created.json"
echo 'null' > "$TMPDIR_GATHER/worktree_context.json"
echo 'null' > "$TMPDIR_GATHER/worktree_status.json"
echo '[]'   > "$TMPDIR_GATHER/p0_alerts.json"
echo 'null' > "$TMPDIR_GATHER/continuation_docs.txt"

# --- Helper: a successful query must print the expected JSON type ---
# A field already recorded as failed stays null.
validate_json() {
    local field="$1"
    local file="$2"
    local type="$3"
    [ -e "$TMPDIR_GATHER/errors/$field" ] && return 0
    if ! is_single_json "$file" "$type"; then
        record_error "$field" "malformed output (expected one JSON $type)"
        echo 'null' > "$file"
    fi
}

# --- Launch parallel jobs ---

# 1. Queue rows (bloon only). An explicit project is passed through so the
#    rows match the scope even when the cwd belongs to another project.
if [ "$IS_BLOON" = true ]; then
    run_query queue "$TMPDIR_GATHER/queue.json" \
        bloon queue list --json "${PROJECT_ARGS[@]+"${PROJECT_ARGS[@]}"}" &
fi

# 2. Focus check (bloon only)
if [ "$IS_BLOON" = true ]; then
    (
        status_file="$TMPDIR_GATHER/focus_status.json"
        if run_query focus "$status_file" bloon status --json; then
            task_id=""
            if is_focus_status "$status_file"; then
                task_id=$(jq -r '.current_focus // empty' "$status_file")
            else
                record_error focus "malformed output (expected one JSON status object with focus fields)"
            fi
            if [ -n "$task_id" ]; then
                jq -Rn --arg id "$task_id" '$id' > "$TMPDIR_GATHER/focus_task_id.txt"
                run_query focus_task "$TMPDIR_GATHER/focus_task_json.json" \
                    bloon show "$task_id" --json || true
            fi
        fi
    ) &
fi

# 3. Suggestions (bloon only)
if [ "$IS_BLOON" = true ]; then
    run_query suggestions "$TMPDIR_GATHER/suggestions.json" \
        bloon suggest --json --limit 5 "${PROJECT_ARGS[@]+"${PROJECT_ARGS[@]}"}" &
fi

# 4. Recent done (bloon only)
if [ "$IS_BLOON" = true ]; then
    run_query recent_done "$TMPDIR_GATHER/recent_done.json" \
        bloon list --status done --sort recent --limit 3 --json \
        "${PROJECT_ARGS[@]+"${PROJECT_ARGS[@]}"}" &
fi

# 5. Recent created (bloon only)
if [ "$IS_BLOON" = true ]; then
    run_query recent_created "$TMPDIR_GATHER/recent_created.json" \
        bloon list --sort newest --limit 5 --json "${PROJECT_ARGS[@]+"${PROJECT_ARGS[@]}"}" &
fi

# 6. Worktree context (worktree-managed only)
if [ "$IS_WORKTREE" = true ] && [ -n "${BLOON_WORKTREE_CONTEXT_CMD:-}" ]; then
    run_query worktree_context "$TMPDIR_GATHER/worktree_context.json" \
        bash -c "$BLOON_WORKTREE_CONTEXT_CMD" &
fi

# 7. Worktree status (worktree-managed only)
if [ "$IS_WORKTREE" = true ] && [ -n "${BLOON_WORKTREE_STATUS_CMD:-}" ]; then
    run_query worktree_status "$TMPDIR_GATHER/worktree_status.json" \
        bash -c "$BLOON_WORKTREE_STATUS_CMD" &
fi

# 9. P0 alerts (bloon only). Global by design: an alert from any project is
#    kept separate from the scoped selection fields above.
if [ "$IS_BLOON" = true ]; then
    run_query p0_alerts "$TMPDIR_GATHER/p0_alerts.json" \
        bloon list --priority 0 --json --global &
fi

# 10. Continuation docs (always, uses REPO_ROOT to derive project name)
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
if [ "$IS_BLOON" = true ]; then
    validate_json queue "$TMPDIR_GATHER/queue.json" array
    validate_json suggestions "$TMPDIR_GATHER/suggestions.json" array
    validate_json recent_done "$TMPDIR_GATHER/recent_done.json" array
    validate_json recent_created "$TMPDIR_GATHER/recent_created.json" array
    validate_json p0_alerts "$TMPDIR_GATHER/p0_alerts.json" array
    if [ "$(cat "$TMPDIR_GATHER/focus_task_id.txt")" != "null" ]; then
        validate_json focus_task "$TMPDIR_GATHER/focus_task_json.json" object
    fi
fi

if [ "$IS_WORKTREE" = true ] && [ -n "${BLOON_WORKTREE_CONTEXT_CMD:-}" ]; then
    validate_json worktree_context "$TMPDIR_GATHER/worktree_context.json" object
fi
if [ "$IS_WORKTREE" = true ] && [ -n "${BLOON_WORKTREE_STATUS_CMD:-}" ]; then
    # The status helper prints plain text; a successful run becomes a JSON string.
    if [ ! -e "$TMPDIR_GATHER/errors/worktree_status" ]; then
        jq -Rs . < "$TMPDIR_GATHER/worktree_status.json" > "$TMPDIR_GATHER/worktree_status.tmp" \
            && mv "$TMPDIR_GATHER/worktree_status.tmp" "$TMPDIR_GATHER/worktree_status.json"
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

# Collect recorded failures as [{"field", "message"}], sorted by field
ERRORS="[]"
for err_file in "$TMPDIR_GATHER"/errors/*; do
    [ -e "$err_file" ] || continue
    ERRORS=$(jq -c --arg f "$(basename "$err_file")" --rawfile m "$err_file" \
        '. + [{field: $f, message: $m}] | sort_by(.field)' <<< "$ERRORS")
done

PROJECT_SCOPE=$(jq -n \
    --arg requested "$PROJECT_REQUESTED" \
    --arg used "$PROJECT" \
    --arg resolution "$PROJECT_RESOLUTION" \
    '{
        requested: (if $requested == "" then null else $requested end),
        used: (if $used == "" then null else $used end),
        resolution: (if $resolution == "null" then null else $resolution end)
    }')
CONTINUATION_DOCS=$(read_as_json_string "$TMPDIR_GATHER/continuation_docs.txt")

jq -n \
    --slurpfile queue "$TMPDIR_GATHER/queue.json" \
    --argjson focus_task_id "$FOCUS_TASK_ID" \
    --slurpfile focus_task_json "$TMPDIR_GATHER/focus_task_json.json" \
    --slurpfile suggestions "$TMPDIR_GATHER/suggestions.json" \
    --slurpfile recent_done "$TMPDIR_GATHER/recent_done.json" \
    --slurpfile recent_created "$TMPDIR_GATHER/recent_created.json" \
    --slurpfile worktree_context "$TMPDIR_GATHER/worktree_context.json" \
    --slurpfile worktree_status "$TMPDIR_GATHER/worktree_status.json" \
    --slurpfile p0_alerts "$TMPDIR_GATHER/p0_alerts.json" \
    --argjson continuation_docs "$CONTINUATION_DOCS" \
    --argjson project "$PROJECT_SCOPE" \
    --argjson errors "$ERRORS" \
    '{
        project: $project,
        queue: $queue[0],
        focus: {
            task_id: $focus_task_id,
            task_json: $focus_task_json[0]
        },
        suggestions: $suggestions[0],
        recent_done: $recent_done[0],
        recent_created: $recent_created[0],
        worktree_context: $worktree_context[0],
        worktree_status: $worktree_status[0],
        p0_alerts: $p0_alerts[0],
        continuation_docs: $continuation_docs,
        errors: $errors
    }'
