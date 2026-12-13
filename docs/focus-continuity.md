# Focus continuity

Focus belongs to the physical worktree. Bloon stores it in the local
database and derives a cache for frequently run hooks. Set it explicitly with `bloon focus
pd-21` when you start work on that task. Merely mentioning another task ID
leaves focus alone.

## Focus after completion

When `bloon done` completes the focused task, it removes that item from the
queue if present. The next focus action depends on the task's depth.

| Completed task | Focus action |
|---|---|
| Root task | Clear focus and point to `bloon suggest`. |
| Direct child of the root | Clear focus. If there is an eligible next task, show it for confirmation with `bloon focus`. Otherwise point to `bloon suggest`. |
| Task two or more levels below the root | Focus the eligible next task automatically. If there is no candidate, clear focus and point to `bloon suggest`. |

When looking for a candidate, Bloon checks the next eligible queue item in the
completed task's project first, even if the completed task was never queued.
It also uses the current worktree scope when the detected project matches
the task's project. If the queue supplies no candidate and the completed task
is a leaf, Bloon checks for an eligible sibling under the same parent.
Eligible means the shared work-selection rule used by `queue next`, `status`
and `suggest`: open, unblocked, not deferred, with no active children, and not
focused in another worktree. Session startup applies the same rule to its next
queue item and priority suggestions, judging other worktrees relative to the
event's `cwd`.

When Bloon returns a next-task candidate after closing a direct child, show
the candidate and ask before focusing it. If the user wants alternatives,
run `bloon suggest`. After completing a top-level task, run `bloon suggest --json`
and present the top suggestion with its reason and up to three alternatives.
Wait for the user's choice before setting focus.

For initialization and optional autofocus, see the
[work alignment guide](work-alignment-guide.md#focus-selection-logic).
