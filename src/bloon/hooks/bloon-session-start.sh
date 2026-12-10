#!/bin/bash
# Bloon SessionStart hook. Keep the decoded context within 700 UTF-8 bytes.
# Dependency, producer and rendering failures must emit valid JSON and exit zero.

# Version marker - synced with bloon Python package
BLOON_HOOKS_VERSION="0.1.0"

fail_open() {
    printf '%s\n' '{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"Bloon startup context unavailable."}}'
    exit 0
}

installed_version() {
    local line
    [ -f "$1" ] || return 0
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in
            BLOON_HOOKS_VERSION=\"*)
                line=${line#*\"}
                printf '%s' "${line%%\"*}"
                return
                ;;
        esac
    done < "$1"
}

command -v jq >/dev/null 2>&1 || fail_open
command -v bloon >/dev/null 2>&1 || fail_open

# Preserve whole input strings, including trailing newlines. NUL cannot be
# stored in a shell variable or passed to a command.
if ! {
    IFS= read -r -d '' SESSION_ID &&
    IFS= read -r -d '' CWD &&
    IFS= read -r -d '' TRANSCRIPT_PATH &&
    IFS= read -r -d '' MODEL
} < <(jq -jse '
    def shell_string: type == "string" and index("\u0000") == null;
    def required_string: shell_string and length > 0;
    def optional_string: . == null or shell_string;
    if length == 1 and (.[0] | type == "object"
        and (.session_id | required_string)
        and (.cwd | required_string)
        and (.transcript_path | optional_string)
        and (.model | optional_string))
    then .[0] | .session_id, "\u0000", .cwd, "\u0000",
        (.transcript_path // ""), "\u0000", (.model // ""), "\u0000"
    else error("invalid SessionStart input")
    end
' 2>/dev/null); then
    fail_open
fi
[ -d "$CWD" ] || fail_open

HOOK_ARGS=(--session-id "$SESSION_ID" --cwd "$CWD")
[ -z "$TRANSCRIPT_PATH" ] || HOOK_ARGS+=(--transcript "$TRANSCRIPT_PATH")
[ -z "$MODEL" ] || HOOK_ARGS+=(--model "$MODEL")

# Read the producer's stdout directly on jq's stdin. Pipefail also rejects a
# failed producer that happened to print a valid response before exiting.
set -o pipefail
PROJECTION=$(
    bloon hook session-start "${HOOK_ARGS[@]}" --startup-context --json 2>/dev/null |
        jq -cse --arg session "$SESSION_ID" '
            if length == 1 and (.[0] | type == "object" and .ok == true
                and .session_id == $session
                and has("task_id")
                and (.task_id | . == null
                    or (type == "string" and length > 0 and index("\u0000") == null))
                and (.session_started | type == "boolean")
                and (.startup_context | type == "string" and index("\u0000") == null
                    and utf8bytelength > 0 and utf8bytelength <= 640))
            then .[0]
            else error("invalid Bloon startup projection")
            end
        ' 2>/dev/null
) || fail_open

# Check the project-local hooks first, then the global hooks. Missing or
# mismatched markers get the same fixed notice when the bundled version is known.
STALE_NOTICE=""
BUNDLED_VERSION=$(bloon hooks version --bundled 2>/dev/null) || BUNDLED_VERSION=""
HOOKS_DIR=""
if [ -d "$CWD/.claude/hooks" ]; then
    HOOKS_DIR="$CWD/.claude/hooks"
elif [ -d "$HOME/.claude/hooks" ]; then
    HOOKS_DIR="$HOME/.claude/hooks"
fi
if [ -n "$BUNDLED_VERSION" ] && [ -n "$HOOKS_DIR" ]; then
    INSTALLED_VERSION=$(installed_version "$HOOKS_DIR/bloon-session-start.sh" 2>/dev/null)
    if [ "$INSTALLED_VERSION" != "$BUNDLED_VERSION" ]; then
        STALE_NOTICE="Stale hooks: bloon hooks check."
    fi
fi

ENVELOPE=$(printf '%s' "$PROJECTION" | jq -ce --arg stale "$STALE_NOTICE" '
    [$stale, (if .session_started then "" else "Registration unconfirmed." end), .startup_context]
        | map(select(length > 0)) | join("\n")
        | if utf8bytelength <= 700 then
            {hookSpecificOutput: {hookEventName: "SessionStart", additionalContext: .}}
          else error("Bloon startup context exceeds 700 bytes")
          end
' 2>/dev/null) || fail_open

# Extract the independently validated task field for state updates.
IFS= read -r -d '' TASK_ID < <(printf '%s' "$PROJECTION" |
    jq -j '(.task_id // ""), "\u0000"' 2>/dev/null) || fail_open
if [ -n "${CLAUDE_ENV_FILE:-}" ]; then
    {
        printf 'export BLOON_SESSION_ID=%q\n' "$SESSION_ID"
        if [ -n "$TASK_ID" ]; then
            printf 'export BLOON_CURRENT_TASK=%q\n' "$TASK_ID"
        fi
    } 2>/dev/null >> "$CLAUDE_ENV_FILE" || true
fi

ALIGNMENT_ARGS=()
[ -z "$TASK_ID" ] || ALIGNMENT_ARGS+=(--task-id "$TASK_ID")
bloon hook alignment-update "${ALIGNMENT_ARGS[@]}" --json >/dev/null 2>&1 &

printf '%s\n' "$ENVELOPE"
exit 0
