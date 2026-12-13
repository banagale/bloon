# Gather and select

## Reuse gathered data

The JSON structure has these top-level keys (reference only - do NOT run these as shell commands):
- `project` (object): `requested` and `used` project names and the `resolution` (`registered`, `focus`, `unregistered` or `unverified`)
- `queue` (array|null): Raw queue rows for selection
- `focus.task_id` (string|null): Currently focused task ID
- `focus.task_json` (object|null): Full task data for focused task
- `suggestions` (array|null): Ranked eligible candidates from `bloon suggest`
- `recent_done` (array|null): Recently completed tasks
- `recent_created` (array|null): Recently created tasks
- `worktree_context` (object|null): Worktree name, path, branches, siblings
- `worktree_status` (string|null): Multi-line sync status table
- `p0_alerts` (array|null): P0 priority tasks across all projects
- `continuation_docs` (string|null): Newline-separated paths to continuation docs
- `errors` (array): Entries with `field` and `message`. A failed list query
  has a null result. A failed project lookup retains the requested name and
  uses `resolution: "unverified"`. Every project-list entry must have a
  non-empty string name before gather can fall back to the focused project.
  A failed or malformed focus lookup uses
  `field: "focus"` and leaves both focus fields null, so unknown focus is not
  "no focus". A failed detail lookup uses `field: "focus_task"` and leaves
  `focus.task_json` null. The status query must include both `current_focus`
  and `focus_task`. A null value is valid for either field.

With `--worktree`, configured helpers run in the requested repository root.
`BLOON_WORKTREE_CONTEXT_CMD` must emit exactly one JSON object.
`BLOON_WORKTREE_STATUS_CMD` prints a plain-text status summary, which
becomes a JSON string. A helper that fails or returns invalid output leaves its
field null and adds a matching entry to `errors`. An unset helper leaves
its field null without an error.

Use a file reader or a single JSON parse. Do not run one shell command per field or repeat successful gather calls. The packaged script needs `jq`. An empty array is a successful empty result. A field named in `errors` is unknown, not empty: report it and use the scoped fallback read for that field before concluding there is no work. A registered project stays selected even when it is empty. Only an unregistered name uses the focused task's project (`resolution: "focus"`); check that task rows used for selection belong to the verified project.

## Scoped fallback

If the gather command fails or produces malformed output, use these reads from the repository root for a verified project. Keep `BLOON_AUTO_SYNC=0` for these reads and the selection queries.

```bash
bloon queue list -p "$PROJECT" --json
bloon status -p "$PROJECT" --json
bloon suggest -p "$PROJECT" --json --limit 5
bloon list -p "$PROJECT" --status done --sort recent --limit 3 --json
bloon list -p "$PROJECT" --sort newest --limit 5 --json
bloon list --global --priority 0 --json
```

Read the focused task with `bloon show ID --json` when status has `current_focus`. Check that its project matches before selecting it. If task data is unavailable, report that and continue checkout orientation. For missing worktree or continuation fields, return to the checkout-summary branch in [Start](../SKILL.md).

## Selection order

1. **Queue.** When scoped queue rows exist, run `bloon queue next --json` from the same root, adding `-p "$PROJECT"` if needed to keep the scope. Gathered queue rows use `task_id`; the candidate uses `id`. The command can return a ready child of a queued organizer. If a valid task is returned, select it and explain a mismatch with focus if present. If the command returns `{"next": null}`, report that no queue item is runnable and fall through. For a failed query, report the error and fall through without calling all items blocked.
2. **Focus.** Use `focus.task_id` and a matching task record in the verified project. The database focus row belongs to the physical worktree. If focus is done or archived, report it and clear it with `bloon unfocus` only when automatic focus changes are allowed, then fall through. Check both `blocked_by` and incoming `blocks` links in the focus record's `links` (the source is the blocker). Read linked tasks with `bloon show ID --json` to check their status. Ignore terminal task blockers and retain unresolved external blockers. If focus is blocked, select the first blocker that is active, unblocked by either form, and available to work on in scope. Explain the choice. If none is actionable, fall through. Otherwise resume valid focus.
3. **Suggestions.** Present up to three ranked candidates with IDs, titles, priorities, and reasons. Mention the most recent one or two completions and recent creations that may be top of mind. Note candidates related to completed work (e.g. common parent or tags). Keep recency context distinct from ranking. Wait for the user to pick. Only set a queue if requested. With no ready tasks, verify whether bootstrap applies. Depending on scope, offer adding tasks, [triage](../../triage/SKILL.md), or authorized tracker sync.

## Stale focus

Warn after 24 hours for P0, 48 hours for P1 (skip weekends), 7 days for P2, and 14 days for P3. Always surface a stale P0. For P1–P3, warn only if suggestions include a meaningful alternative of equal or higher priority. When warning, state the age and threshold and show up to three alternatives. Resume valid focus by default.
