---
name: triage
description: 'Use for "review my backlog" or "clean up stale tasks". Identify duplicates and priority changes, then apply the cleanup the user approves.'
---

# Triage

First check `command -v bloon` and resolve the explicit project or the current
worktree's valid focus from `BLOON_AUTO_SYNC=0 bloon status --json`
(`focus_task.project` for an open or in-progress task). Confirm the exact project
in `BLOON_AUTO_SYNC=0 bloon project list --json`. If the project is unknown, ask
which one to review. If the CLI is missing, report it and offer `uv tool install bloon`.

## Review the scoped backlog

Run `BLOON_AUTO_SYNC=0 bloon list -p "$PROJECT" --include-parents --json` to review
active tasks, including organizers. Verify the returned scope. If the project is
empty, report it and finish.

Evaluate each task for age since last update, clarity of `done_when`, priority fit,
duplication, and continuing relevance. Stale thresholds are P0 after 24 hours,
P1 after 48 hours, P2 after 7 days, and P3 after 14 days. Apply requested filters
locally within the scoped set:

- `--stale` keeps tasks past their priority threshold.
- `--untagged` keeps tasks with no tags.
- `--p2-plus` keeps P2 and P3 tasks.

## Propose an approval batch

Start each row with a short description and the [linked ID in parentheses](../../docs/ai-integration.md#citing-tickets-to-people).
Give the action, reason and resulting state. For a merge, identify the target
and what it retains. For example, “Review export results (pd-12)” could move
from P2 to P1 because it blocks a delivery. Give totals by action and state how many rows are omitted when
presentation is bounded. Only propose the displayed rows for approval.

| Decision | Use when | Command after approval |
|---|---|---|
| Close | Obsolete, completed, superseded, or a past one-time event | `bloon done ID --note REASON` |
| Merge | Duplicate of a task in the same project | Preserve approved unique context on the target with `bloon comment TARGET NOTE`, then `bloon done SOURCE --duplicate-of TARGET --note REASON` |
| Reprioritize | Urgency changed | `bloon edit ID --priority PRIORITY` |
| Defer | Not actionable now | `bloon edit ID --priority 3 --add-tag backlog` |
| Clarify | Acceptance criteria need definition | `bloon edit ID --done-when CRITERIA` |
| Keep | No change needed | No write |

Ask whether to approve all displayed changes, select particular rows, or decline.
If declined, report that the backlog was left as reviewed. For an edited batch,
confirm the resulting scope before making writes.

## Apply and verify

Apply only approved rows through Bloon. Recheck task state and scope if the review
could be stale. Warn during review if closing a focused task can change focus
under the [completion rules](../../docs/focus-continuity.md#focus-after-completion).
For a merge, verify the target note before closing the source. If an operation
partially fails, report what succeeded and what remains. Avoid repeating a note
that already succeeded.

Read back the affected tasks and the scoped remaining backlog with boundary sync
disabled. Finish by reporting verified outcomes, remaining open work, omitted or
unapproved rows, and failures. Attach a summary only if requested.
