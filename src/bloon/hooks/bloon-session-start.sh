#!/bin/bash
# Bloon SessionStart hook. Keep the decoded context within 700 UTF-8 bytes.
# Dependency, producer and rendering failures must emit valid JSON and exit zero.

# Bump this compatibility marker when the SessionStart script and CLI contract changes.
BLOON_HOOKS_VERSION="1"

fail_open() {
    printf '%s\n' '{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"Bloon startup context unavailable."}}'
    exit 0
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

# Check the actual settings targets, and compare this running script with the CLI.
STALE_NOTICE=""
if (
    cd -- "$CWD" &&
        BLOON_AUTO_SYNC=0 BLOON_SUPPRESS_CLOUD_WARN=1 bloon hooks check --json |
        jq -e --arg running "$BLOON_HOOKS_VERSION" '
            (.hook_version | type == "string" and length > 0) and (
                .hook_version != $running or
                ([.project, .global] | any((.stale_paths // []) + (.invalid_paths // []) | length > 0))
            )
        '
) >/dev/null 2>&1; then
    STALE_NOTICE="Stale hooks: bloon hooks check."
fi

ENVELOPE=$(printf '%s' "$PROJECTION" | jq -ce --arg stale "$STALE_NOTICE" '
    [$stale, (if .session_started then "" else "Registration unconfirmed." end), .startup_context]
        | map(select(length > 0)) | join("\n")
        | if utf8bytelength <= 700 then
            {hookSpecificOutput: {hookEventName: "SessionStart", additionalContext: .}}
          else error("Bloon startup context exceeds 700 bytes")
          end
' 2>/dev/null) || fail_open

# Extract the independently validated task field for the session environment.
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

printf '%s\n' "$ENVELOPE"
exit 0
