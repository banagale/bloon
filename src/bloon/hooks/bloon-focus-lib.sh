#!/usr/bin/env bash
# Shared, read-only access to the derived worktree focus cache.
#
# Hot path: the statusline sources this on every render, so root resolution
# avoids subshells where it can (parameter expansion instead of dirname) and
# bloon_focus_load resolves root and cache once for both the ID and the title.

# Internal: set _BLOON_ROOT for a directory. Avoids command substitution so
# the statusline pays for one pwd -P subshell and one sha256 exec per render.
_bloon_focus_root_set() {
    _BLOON_ROOT=""
    local directory="${1:-}"
    [ -n "$directory" ] && [ -d "$directory" ] || return 1
    directory=$(cd "$directory" 2>/dev/null && pwd -P) || return 1

    local probe="$directory" git_root=""
    while [ -n "$probe" ]; do
        if [ -f "$probe/project-config.yaml" ]; then
            _BLOON_ROOT="$probe"
            return 0
        fi
        if [ -z "$git_root" ] && [ -e "$probe/.git" ]; then
            git_root="$probe"
        fi
        [ "$probe" = / ] && break
        probe="${probe%/*}"
        [ -z "$probe" ] && probe=/
    done
    _BLOON_ROOT="${git_root:-$directory}"
}

# Internal: set _BLOON_CACHE for a root.
_bloon_focus_cache_set() {
    _BLOON_CACHE=""
    local root="${1:-}" digest machine
    machine="${MACHINE_NAME:-}"
    if [ -z "$machine" ] && [ "$(uname -s)" = Darwin ]; then
        machine=$(/usr/sbin/scutil --get ComputerName 2>/dev/null) || machine=""
    fi
    [ -n "$machine" ] || machine=$(hostname)
    [ -n "$root" ] || return 1
    if command -v sha256sum >/dev/null 2>&1; then
        digest=$(printf '%s\0%s' "$machine" "$root" | sha256sum)
    elif command -v shasum >/dev/null 2>&1; then
        digest=$(printf '%s\0%s' "$machine" "$root" | shasum -a 256)
    else
        return 1
    fi
    _BLOON_CACHE="${XDG_STATE_HOME:-$HOME/.local/state}/bloon/focus/${digest%% *}"
}

# Nearest ancestor holding project-config.yaml, else the nearest ancestor
# holding .git (directory or linked-worktree file), else the directory itself.
# Mirrors bloon.cli.common.focus_root exactly.
bloon_focus_root() {
    _bloon_focus_root_set "${1:-}" || return 1
    printf '%s\n' "$_BLOON_ROOT"
}

bloon_focus_cache_path() {
    _bloon_focus_cache_set "${1:-}" || return 1
    printf '%s\n' "$_BLOON_CACHE"
}

# Sets BLOON_FOCUS_ID and BLOON_FOCUS_TITLE (empty when no valid focus).
bloon_focus_load() {
    BLOON_FOCUS_ID=""
    BLOON_FOCUS_TITLE=""
    local task_id title
    _bloon_focus_root_set "${1:-}" || return 0
    _bloon_focus_cache_set "$_BLOON_ROOT" || return 0
    [ -f "$_BLOON_CACHE" ] || return 0
    {
        IFS= read -r task_id || task_id=""
        IFS= read -r title || title=""
    } < "$_BLOON_CACHE"
    [[ "$task_id" =~ ^[a-z][a-z0-9]*-[0-9]+$ ]] || return 0
    BLOON_FOCUS_ID="$task_id"
    title="${title//[[:cntrl:]]/}"
    BLOON_FOCUS_TITLE="${title:0:80}"
}

bloon_focus_read() {
    bloon_focus_load "${1:-}"
    [ -n "$BLOON_FOCUS_ID" ] && printf '%s\n' "$BLOON_FOCUS_ID"
    return 0
}

bloon_focus_title() {
    bloon_focus_load "${1:-}"
    printf '%s' "$BLOON_FOCUS_TITLE"
}
