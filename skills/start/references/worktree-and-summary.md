# Worktree and session summary

## Worktree context

If `worktree_context` is non-null, parse it for:
- Current worktree name
- Landing branch
- Canonical branch
- List of sibling worktrees

`worktree_status` can show ahead, behind, dirty, and unpushed work. Reuse both gathered
fields. The packaged script runs `BLOON_WORKTREE_CONTEXT_CMD` and
`BLOON_WORKTREE_STATUS_CMD` when configured. If those fields are missing, report the
limitation for an integrated checkout and use ordinary Git reads. Do not rerun the
helpers or guess a helper path.

```bash
git status --short --branch
git log --oneline -5
git worktree list --porcelain
```

Use existing local tracking refs and project policy when interpreting ahead or behind.
Do not fetch during ordinary orientation.

## Continuation documents

If `continuation_docs` is non-empty, it contains newline-separated paths to the most recent continuation documents (up to 3) for this project. Note the most recent one and offer to resume.

If gathering was unavailable or failed, look only for recent continuation files named
for this checkout under the configured scratch location (the packaged convention is
`/tmp/continuation-PROJECT*.md`). Verify the identity before reading a document and
follow the user's access instructions. Skip this section when there is no match.

## Present the summary

Lead with checkout identity and branch, including worktree name, path, landing and
canonical branches when known. Show actionable sync issues immediately below the
header and omit the sync section if every reported worktree is clean and current.
Report dirty or unpushed work and the applicable project sync procedure. Preserve
uncommitted work and surface sibling task or area conflicts so the user can coordinate.

Show the current-project P0 alerts separately and omit cross-project P0s. Then give
the selection or suggestions, recent commits when using ordinary Git, and any
continuation path and save time. Follow [ticket citation guidance](../../../docs/ai-integration.md#citing-tickets-to-people)
when presenting task IDs.
