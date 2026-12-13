#!/bin/bash
# Bloon SessionEnd Hook
# Marks a session as ended (best effort - may not fire on context exhaustion)
#
# IMPORTANT: This hook may NOT fire if Claude runs out of context.
# For crash recovery, use bloon checkpoint to save state incrementally.
#
# Installation:
# Run: bloon hooks install
# Or for global hooks: bloon hooks install --global
#
# Any failure exits zero without output: ending a session is best effort.

command -v jq >/dev/null 2>&1 || exit 0
command -v bloon >/dev/null 2>&1 || exit 0

# Read exactly one event, as the SessionStart hook does. Preserve the whole
# session ID, including trailing newlines. NUL cannot be passed as an argument.
if ! IFS= read -r -d '' SESSION_ID < <(jq -jse '
    if length == 1 and (.[0] | type == "object" and
        (.session_id | type == "string" and length > 0 and index("\u0000") == null))
    then .[0].session_id, "\u0000"
    else error("invalid SessionEnd input")
    end
' 2>/dev/null); then
    exit 0
fi

# End the session locally, without automatic cloud sync or its client check.
# We don't have context % or cost at session end (that comes from status line).
BLOON_AUTO_SYNC=0 BLOON_SUPPRESS_CLOUD_WARN=1 \
    bloon session end --json -- "$SESSION_ID" >/dev/null 2>&1 || true

exit 0
