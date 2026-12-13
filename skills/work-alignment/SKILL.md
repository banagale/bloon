---
name: work-alignment
description: 'Use for "project roadmap" or "where are we at?" Synthesize project tasks, recent commits and current focus into priorities and next steps.'
---

# Work Alignment

First resolve the requested project and its checkout. Prefer an explicit project,
then the checkout's configured `task.project` or `repo`. Confirm the exact project
in `BLOON_AUTO_SYNC=0 bloon project list --json` when ordinary CLI access is
authorized. If the project is unknown, ask for scope or give a limited Git-only
summary for the verified checkout. Use the checkout for the requested project
when different from the invoking directory.

## Gather project state

```bash
BLOON_AUTO_SYNC=0 bloon status -p "$PROJECT" --json
BLOON_AUTO_SYNC=0 bloon stats -p "$PROJECT" --json
```

Check `filtered_project` in status and `project` in nonempty stats. Stats currently
returns plain text `No tasks found` for an empty result, even with `--json`. Use
that as an empty result after verifying scope. Report other parse or command
failures as evidence gaps. Status can show focus from the worktree even when
filtered to a different project. Only include focus analysis if `focus_task.project`
matches the requested project. If it matches, use
`BLOON_AUTO_SYNC=0 bloon show ID --full --json` for description, criteria, comments
and blockers as needed. Status `queue.next` is the first eligible queued task under
the same rule as `bloon queue next` and `bloon suggest`; `queue.items` are raw rows
that may be blocked, deferred or focused in another worktree.

The ordinary database initializer can still write locally. If strict read-only
access is required, use an authorized read-only source or snapshot before running
ordinary database commands. Reserve `bloon init` and external project sync for
authorized setup or sync under the [work alignment guide](../../docs/work-alignment-guide.md#quick-start).
An ordinary roadmap does not select work, set focus, create tracker shadows, or
fetch tracker assignments. Its scope and sync settings apply to follow-up reads.

## Read recent work and finish the roadmap

Read recent commits with `git log --oneline -15` and local branches with
`git branch --list` in the relevant checkout. Summarize commit themes and active
branches. If the checkout or history is unavailable, record the gap and continue.
Consult relevant conversation history only if the user permits access and it
would resolve a material gap.

Finish with scoped task counts and priorities, recent work, and the current focus
or its absence. Tie progress and blockers to available evidence. Recommend next
steps in priority order, including urgent blockers, continued work or a suitable
next task, and housekeeping if warranted. Report the material evidence gaps and
keep the roadmap as analysis unless the user separately requests changes.
