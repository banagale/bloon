# Escort and decomposition

Complete preflight and Step 2b-5b from the Execute entry before drafting or planning. An existing,
committed definition stays in effect unless an approved scope change requires a refresh.

## Step 0. Escort a captured or research task

Use only when phase routing selected escort. Read `bloon show <task-id> --json`, the exact tracked
issue through a read-only lookup if referenced, the ancestor's criteria if present and the verified
primary if any. Use recent approved sibling criteria or task artifacts for style. Draft one
observable outcome per bullet. Include review and documentation expectations per configured
`task.decompose.closing_subtasks` or Bloon's defaults. Apply the shared verification tags when
clear. Unclear modes may stay untagged and use the implementation route.

- **High confidence** is the default for direct paraphrases of detailed issue or task text, a
  sibling refinement bounded by the ancestor's definition, or unambiguous recon artifacts. Write
  `bloon edit <task-id> --done-when "<bullets>"`, comment with the source and confidence, and tell
  the user what was committed before continuing.
- **Low confidence** applies to a thin description (120 characters or fewer) without ancestor
  criteria or recon, unsupported new scope, conflicting evidence or a judgment-dependent boundary
  across distinct surfaces. Present the draft and the reason once. Write only the approved
  criteria, incorporating the operator's edits.
- On refusal, cancellation or interruption before approval, leave the definition unset. Record
  a comment that the draft was unapproved, with session and time, and stop. The next execution
  drafts afresh.

Do not repeat approval after a high-confidence write, explicit approval or a pre-existing
definition. Use one dispatch for simple work, subject to the normal verification and delivery
gates.

## Step 1. Plan and apply

Use coach-then-apply. Bloon refuses bare `bloon decompose --execute`.

1. Read `bloon decompose <parent-id> --json` and the verified primary's Implementation Plan.
   The packet supplies stable item IDs, current children, closing subtasks, rules and schema.
2. Write a task-prefixed plan under `/tmp/`, with the packet's basis hash, kinds, real
   dependencies, operator gates, conditional work and useful files, sections, commands and proof.
   Each unit is one deliverable. Assign each item exactly once or retain it as a parent item.
   Preserve item text and record evidence for landed or in-progress work. Use the main thread or
   strongest available planning model for hard plans. Implementation workers never plan units.
3. Preview with `bloon decompose <parent-id> --units @/tmp/<parent-id>-plan.json --json`.
   Fix refusals and address or explain every warning.
4. Repeat with `--execute`. Read `subtask`, `kind`, `gate`, `conditional`, `needs_brief`,
   `wave` and `ready_now` from the units and retain the returned closers. Bloon applies the
   project or user closing-task settings or its defaults. It skips closers of a kind the plan
   already covers. Never recreate the returned closers yourself.
5. Run `bloon queue add --from-subtasks <parent-id>`. Classify and schedule from the Execute entry.

For a few step-shaped items on one surface, `bloon decompose <parent-id> --per-item --execute --json`
or direct implementation is sufficient.

## Refresh an existing tree

Read `bloon decompose <parent-id> --refresh --json`. Keep the existing plan when evidence and
coverage still match. For changed brief or definition, uncovered items or a resolved gate whose
decision changes the plan, refresh using the same unit keys or explicit existing-subtask mappings.
Preview with `--refresh`, then apply with `--refresh --execute` and requeue. Keep landed work and
evidence on its existing children. Never pass `--confirm` to rewrite or delete an in-progress
or done subtask without operator agreement. A change to the acceptance contract requires approval
through the scope-change route in the Execute entry.
