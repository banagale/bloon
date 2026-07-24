#!/bin/bash
# Bloon Frontmatter Injection Hook (PostToolUse on Write)
# Adds YAML frontmatter to markdown/text files written to /tmp
#
# This hook runs after Claude writes a file. If the file is in /tmp
# and is a .md or .txt file without frontmatter, it prepends metadata.
#
# Installation: Part of `bloon hooks install`
# Config: Add PostToolUse matcher for "Write" in settings.json

# Version marker - synced with bloon Python package
BLOON_HOOKS_VERSION="0.1.0"

set -e

INPUT=$(cat)
FILE_PATH=$(echo "$INPUT" | jq -r '.tool_input.file_path // empty')
SESSION_ID=$(echo "$INPUT" | jq -r '.session_id // empty')
CWD=$(echo "$INPUT" | jq -r '.cwd // empty')

# Fall back to CLAUDE_SESSION_ID env var if session_id not in JSON input
# This handles subagent contexts where hooks may not receive session_id in JSON
# but the environment variable is still set
if [ -z "$SESSION_ID" ]; then
    SESSION_ID="${CLAUDE_SESSION_ID:-}"
fi

# Capture agent_id from environment (set in subagent contexts)
AGENT_ID="${CLAUDE_AGENT_ID:-}"

# Exit if no file path
[ -z "$FILE_PATH" ] && exit 0

# Only process files under /tmp, /private/tmp, or BLOON_ARTIFACT_WATCH_DIR (for testing)
is_in_tmp() {
    [[ "$FILE_PATH" =~ ^/private/tmp/ ]] && return 0
    [[ "$FILE_PATH" =~ ^/tmp/ ]] && return 0
    # Support custom watch dir for testing
    if [ -n "$BLOON_ARTIFACT_WATCH_DIR" ]; then
        [[ "$FILE_PATH" =~ ^${BLOON_ARTIFACT_WATCH_DIR}/ ]] && return 0
    fi
    return 1
}
is_in_tmp || exit 0

# Only process .md and .txt files
EXT="${FILE_PATH##*.}"
EXT=$(echo "$EXT" | tr '[:upper:]' '[:lower:]')
[[ "$EXT" == "md" ]] || [[ "$EXT" == "txt" ]] || exit 0

# Skip files whose basename matches a configured exclusion glob.
#
# BLOON_FRONTMATTER_EXCLUDE takes a colon- or newline-separated list of
# shell globs. Defaults cover the common done_when staging filenames so
# bloon's own hook can't contaminate ``bloon edit --done-when`` input
# (see docs/specs/done-when-normalization.md).
BASENAME="${FILE_PATH##*/}"
DEFAULT_EXCLUDE='*-done-when.md:*-done_when.md'
EXCLUDE_PATTERNS="${BLOON_FRONTMATTER_EXCLUDE:-$DEFAULT_EXCLUDE}"
# Split on both ':' and newlines so either separator works.
OLD_IFS="$IFS"
IFS=$':\n'
for pattern in $EXCLUDE_PATTERNS; do
    [ -z "$pattern" ] && continue
    # shellcheck disable=SC2254
    case "$BASENAME" in
        $pattern)
            IFS="$OLD_IFS"
            exit 0
            ;;
    esac
done
IFS="$OLD_IFS"

# Skip files whose PATH matches a configured exclusion prefix.
#
# BLOON_FRONTMATTER_EXCLUDE_PATHS takes a colon- or newline-separated list of
# path prefixes. Defaults cover the mailman mailbox tree (/tmp/wb-comms*) and the
# worktree continuation pointers (/tmp/wb-continuations*), and the outbound staging
# tree (/tmp/outbound*) used for bodies published verbatim to an external system
# (PR and issue descriptions, tracker comments): all are transport / message
# artifacts consumed verbatim, where a prepended frontmatter block would corrupt a
# mailman message's front matter or a /clear continuation, or publish session and
# task identifiers outside the machine. Same rationale as the done_when basename
# exclusion above, but path-scoped because these files have arbitrary basenames.
DEFAULT_EXCLUDE_PATHS='/tmp/wb-comms:/private/tmp/wb-comms:/tmp/wb-continuations:/private/tmp/wb-continuations:/tmp/outbound:/private/tmp/outbound'
EXCLUDE_PATH_PREFIXES="${BLOON_FRONTMATTER_EXCLUDE_PATHS:-$DEFAULT_EXCLUDE_PATHS}"
IFS=$':\n'
for prefix in $EXCLUDE_PATH_PREFIXES; do
    [ -z "$prefix" ] && continue
    case "$FILE_PATH" in
        "$prefix"*)
            IFS="$OLD_IFS"
            exit 0
            ;;
    esac
done
IFS="$OLD_IFS"

# Skip if file doesn't exist or is empty
[ -f "$FILE_PATH" ] && [ -s "$FILE_PATH" ] || exit 0

# Skip if already has frontmatter
head -1 "$FILE_PATH" 2>/dev/null | grep -q '^---$' && exit 0

# Skip when the first non-empty line opens an HTML comment. A leading comment is a
# marker for a consuming system (GitHub PR / issue template ids are the common case),
# not prose worth indexing, and such a file is published verbatim — frontmatter above
# it leaks session and task identifiers into the destination. Report-style artifacts
# open with a heading, so this does not catch them.
FIRST_LINE=$(grep -m1 -v '^[[:space:]]*$' "$FILE_PATH" 2>/dev/null || true)
case "$FIRST_LINE" in
    '<!--'*) exit 0 ;;
esac

# Get focused task if any (walk upward from CWD to find .claude/current-task)
CURRENT_TASK=""
# Start from CWD or pwd if CWD is empty
search_dir="${CWD:-$(pwd)}"
# Walk upward looking for .claude/current-task
while [ -n "$search_dir" ] && [ "$search_dir" != "/" ]; do
    CURRENT_TASK_FILE="${search_dir}/.claude/current-task"
    if [ -f "$CURRENT_TASK_FILE" ]; then
        CURRENT_TASK=$(cat "$CURRENT_TASK_FILE" 2>/dev/null | tr -d '[:space:]')
        [ -n "$CURRENT_TASK" ] && break
    fi
    search_dir=$(dirname "$search_dir")
done

# Build frontmatter
TEMP=$(mktemp)
{
    echo "---"
    echo "session_id: $SESSION_ID"
    [ -n "$AGENT_ID" ] && echo "agent_id: $AGENT_ID"
    echo "date: $(date +%Y-%m-%d)"
    [ -n "$CURRENT_TASK" ] && echo "task_id: $CURRENT_TASK"
    echo "---"
    echo ""
} > "$TEMP"
cat "$FILE_PATH" >> "$TEMP"
mv "$TEMP" "$FILE_PATH"

exit 0
