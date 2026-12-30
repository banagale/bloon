# Execute the active parent's units

## Select eligible work

Use `bloon queue list --json` in the worktree and retain queue order among eligible open or
interrupted `in_progress` children of the active parent. Check `parent_id`, status and live
blocker states and deferrals with `bloon show <id> --json`. Check both `blocked_by` and incoming
`blocks` links, whose `target_task_id` is the child. Look up the status of their source tasks.
Queue rows do not carry blockers. Never dispatch unrelated queue items or select with global
queue-next. Recover progress before taking over an interrupted unit, and leave a live worker in
control of its own unit.

If the queue has no eligible child, use `bloon subtasks <parent-id> --json` and choose the first
eligible child by `created_at`. The listing may sort by priority first. Apply classification to
both sources. An actionable operator gate can receive a handoff, never an implementation worker.
A conditional or blocked child remains waiting. An existing audit child belongs to the
post-execution route, including after interruption. If neither source has an eligible unit, check
the entire active tree and report unresolved children. Do not advance to final audit or closure
while prerequisite work, an operator gate or an implementation dependency is unresolved. When
only the audit child remains, resume post-execution.

## Dispatch

Read the selected child with `bloon show <id> --json`. Recover required research or design
artifacts from predecessor close notes and check that they exist. Include recorded operator
decisions where relevant. Use the verification branch from the Execute entry for any proof or
test-first gate, and Step 3c-review for reviews. Before marking a unit `in_progress`, check that its worker runtime, model,
tools and permissions are available using local capabilities and known provider errors.
Avoid paid probe runs. Handle any availability error first reported at launch the same way.

For every seat below, apply [Claude availability fallback](../SKILL.md#claude-availability-fallback)
if Claude is unavailable, including after dispatch.

Apply the resolved `implementation` setting to every implementation dispatch including
batches, pre-review, review or audit fixes and retries. With a `model` setting spawn the
implementation seat with that model (default `opus`). With a `workflow` setting use the
selected skill or document with the same brief and output obligations.

Apply the resolved `design` setting to every classified design unit and every fresh design retry,
including a rerun that replaces a specification missing on resume. With a `model` setting,
including the default `opus`, spawn the [design seat](../agents/design-agent.md) with that alias.
With a `workflow` setting, invoke the selected skill or document instead of the design seat with
the same inputs, scope and [specification contract](../agents/design-agent.md#specification-contract).
The workflow only designs. It must not implement, mutate the tracker, approve its own design or
invoke Ready, Tech Briefing or Execute. If it returns the specification as output, write it to
`/tmp/<child-id>-design-spec.md` yourself. An explicit design setting takes precedence over the
model policy's writer guidance. If the design route remains unavailable, pause the design
unit and anything that depends on it, report the setting and its source, and continue other
eligible work. Keep the selected workflow intact.

Research uses the research seat (`sonnet`) and blind audit the audit seat (`sonnet`) through its
restricted route. Use the role files and model policy linked from the Execute entry. Confirm the
runtime can provide the required role, model and ownership. Use fresh seats or workflow
invocations for each dispatch or retry, without prior conversations.

Give the worker or workflow, in order:

1. Applicable project rules and skills, then the budgeted parent task context and its manifest.
2. The full verified primary once, inline if it fits. Otherwise give the exact
   `bloon attachment show <full-hash>` command with hash filled in, expected bytes and an
   instruction to save the raw output, compare its size and read through EOF before work.
   For a worker without shell access provide the raw verified file path and require a full read.
   For no primary record the confirmed absence. Use this handoff for one worker, a batch or a retry.
3. The child description, success criteria and proof, with pointers to any plan sections,
   intended files and commands.
4. The parent criteria for overall context, required predecessor artifacts and project checkout
   location (confirmed from the active cwd or `bloon project list --json`).

Keep ownership explicit for any batch or parallel dispatch. Expect a compact summary of five to
ten bullets and the role's artifacts. Pass filesystem outputs and structured results without
carrying implementation conversations across seats.

## Verify and record the result

Read the outcome and its artifacts. For a design unit from either seat or workflow, check that
`/tmp/<child-id>-design-spec.md` meets the specification contract and
[attach it](artifacts-and-recovery.md#artifacts) before closing. Treat a missing or incomplete
specification as a failed return. Before closing a successful unit, inspect `git status --short`
in the affected repo. Commit tracked edits before closure, separating distinct logical slices.
Follow the owning repo's branching rules. Tooling work uses the current worktree branch where
permitted. Nested product work uses its proper feature branch from the landing base.

Close with `bloon done <subtask-id> --note "Artifact: <path>. Summary: <result>. Commits: <hashes or none>"`.
For one atomic batch of contiguous units, pass all its IDs to one `bloon done` call with the
shared note. Do not loop one closure command per batched unit. Notify with `say` where available
and continue selecting from the parent. Use the recovery route in the Execute entry for a blocked
or failed return.
