# Preserve artifacts and recover work

## Artifacts

Use task-prefixed paths under `/tmp/`, such as `<child-id>-research.json`,
`<child-id>-design-spec.md`, `<child-id>-impl-report.json` and `<parent-id>-audit.md`.
Attach critical outputs such as the design spec to its child and the final audit to the parent.

```bash
bloon attachment add <design-child-id> /tmp/<design-child-id>-design-spec.md
bloon attachment add <parent-id> /tmp/<parent-id>-audit.md
```

Attachment storage deduplicates by hash. Record paths, findings and commit IDs in close notes.
On resume, check that every needed file exists. If missing, find the hash with
`bloon attachment list <task-id> --json` and restore with
`bloon attachment export <hash> /tmp/<filename>`. If the managed external file
is missing or corrupt, reattach the original bytes if available before exporting.
If no attachment exists, reconstruct evidence
from commits and comments. Rerun the producer of missing research or design if needed.

## Resume or retry

Reload the Bloon tree, queue, close notes and affected branches. Reconcile interrupted work with
the actual commits and edits before resuming. Return completed work to the next decision rather
than replaying it. When remaining work consists of review or landing, run that gate. If the
audit and children are complete but the parent is open, use the landing route. When interrupted,
record affected repo paths and branches, committed and uncommitted state from `git status --short`,
and pending updates, reviews or landing steps.

Read any partial artifacts before retrying a failed unit. Comment on it with the reason and
provide the failure context to a fresh worker or the selected workflow. Never resume a failed
agent. Surface external blockers and pause the affected route. After two failed attempts at
the same unit, ask the user for direction and leave the unit open.

## Change scope with approval

Pause affected work when the criteria are wrong or incomplete. Present the discovery, proposed
criterion change and rationale, and wait for approval before writing
`bloon edit <parent-id> --done-when "<approved criteria>"`. Use the Execute entry's refresh route,
keeping existing unit keys, landed work and evidence. The same refresh applies when a gate's
recorded decision, a comment or a review changes the plan. Never infer authority to change the
definition from a comment or review alone.

## Notifications

Use `say` if available after research and design complete, before audit starts, when audit passes
or needs a decision, and after verified landing.
