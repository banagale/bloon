#!/bin/bash
# Bloon Frontmatter Injection Hook (PostToolUse on Write)
# Adds YAML frontmatter to markdown/text files written to /tmp
#
# This hook runs after Claude writes a file. If the file is in /tmp
# and is a .md or .txt file without frontmatter, it prepends metadata.
#
# Installation: Part of `bloon hooks install`
# Config: Add PostToolUse matcher for "Write" in settings.json

set -e

INPUT=$(cat)
FILE_PATH=$(echo "$INPUT" | jq -r '.tool_input.file_path // empty')
SESSION_ID=$(echo "$INPUT" | jq -r '.session_id // empty')

# Exit if no file path
[ -z "$FILE_PATH" ] && exit 0

# Only process files under /tmp or /private/tmp (including subdirs)
[[ "$FILE_PATH" =~ ^/private/tmp/ ]] || [[ "$FILE_PATH" =~ ^/tmp/ ]] || exit 0

# Only process .md and .txt files
EXT="${FILE_PATH##*.}"
EXT=$(echo "$EXT" | tr '[:upper:]' '[:lower:]')
[[ "$EXT" == "md" ]] || [[ "$EXT" == "txt" ]] || exit 0

# Skip if file doesn't exist or is empty
[ -f "$FILE_PATH" ] && [ -s "$FILE_PATH" ] || exit 0

# Skip if already has frontmatter
head -1 "$FILE_PATH" 2>/dev/null | grep -q '^---$' && exit 0

# Prepend frontmatter
TEMP=$(mktemp)
cat > "$TEMP" << EOF
---
session_id: $SESSION_ID
date: $(date +%Y-%m-%d)
---

EOF
cat "$FILE_PATH" >> "$TEMP"
mv "$TEMP" "$FILE_PATH"

exit 0
