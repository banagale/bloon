#!/bin/bash
# Bloon PreCompact hook
# Records compaction on the task linked to the session.
#
# Input (JSON on stdin):
#   session_id, trigger (manual|auto)
#
# Install via: bloon hooks install

# Version marker - synced with bloon Python package
# Read exactly one event and require a session ID that can be passed as an argument.
if ! {
    IFS= read -r -d '' SESSION_ID &&
    IFS= read -r -d '' TRIGGER
} < <(jq -jse '
    if length == 1 and (.[0] | type == "object" and
        (.session_id | type == "string" and length > 0 and index("\u0000") == null))
    then .[0] | .session_id, "\u0000", (if .trigger == "manual" then "manual" else "auto" end), "\u0000"
    else error("invalid PreCompact input")
    end
' 2>/dev/null); then
    exit 0
fi

# Create checkpoint note with trigger type
if [ "$TRIGGER" = "manual" ]; then
    NOTE="Context compaction: manual /compact"
else
    NOTE="Context compaction: auto (context full)"
fi

# Resolve and write locally, without automatic cloud sync or its client check.
BLOON_AUTO_SYNC=0 BLOON_SUPPRESS_CLOUD_WARN=1 bloon checkpoint --session-id="$SESSION_ID" --message="$NOTE" >/dev/null 2>&1 || true

exit 0
