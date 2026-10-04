#!/usr/bin/env bash
# Shared, read-only access to the derived worktree focus cache.

bloon_focus_root() {
    local directory="${1:-}"
    [ -n "$directory" ] && [ -d "$directory" ] || return 1
    directory=$(cd "$directory" 2>/dev/null && pwd -P) || return 1

    local probe="$directory"
    while :; do
        if [ -f "$probe/project-config.yaml" ]; then
            printf '%s\n' "$probe"
            return 0
        fi
        [ "$probe" = / ] && break
        probe=$(dirname "$probe")
    done

    local git_root
    git_root=$(git -C "$directory" rev-parse --show-toplevel 2>/dev/null) || git_root=""
    if [ -n "$git_root" ] && [ -d "$git_root" ]; then
        (cd "$git_root" && pwd -P)
    else
        printf '%s\n' "$directory"
    fi
}

bloon_focus_cache_path() {
    local root="${1:-}" base digest
    [ -n "$root" ] || return 1
    base="${XDG_STATE_HOME:-$HOME/.local/state}"
    if command -v shasum >/dev/null 2>&1; then
        digest=$(printf '%s' "$root" | shasum -a 256 | cut -d ' ' -f 1)
    elif command -v sha256sum >/dev/null 2>&1; then
        digest=$(printf '%s' "$root" | sha256sum | cut -d ' ' -f 1)
    else
        return 1
    fi
    printf '%s/bloon/focus/%s\n' "$base" "$digest"
}

bloon_focus_read() {
    local root path task_id
    root=$(bloon_focus_root "${1:-}") || return 0
    path=$(bloon_focus_cache_path "$root") || return 0
    [ -f "$path" ] || return 0
    IFS= read -r task_id < "$path" || return 0
    if [[ "$task_id" =~ ^[a-z][a-z0-9]*-[0-9]+$ ]]; then
        printf '%s\n' "$task_id"
    fi
}

bloon_focus_title() {
    local root path title
    root=$(bloon_focus_root "${1:-}") || return 0
    path=$(bloon_focus_cache_path "$root") || return 0
    [ -n "$(bloon_focus_read "${1:-}")" ] || return 0
    title=$(sed -n '2p' "$path" 2>/dev/null) || return 0
    printf '%s' "$title" | tr -d '\000-\037\177' | head -c 80
}
