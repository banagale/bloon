---
name: execute
description: 'Use for "execute this task" or "drive this to completion". Run the task tree through implementation, verification, audit and the project’s landing procedure.'
---

# Execute

Resolve the named task or the current focus to one canonical Bloon ID. For a tracker ID, use
[Ready's ID rules](../ready/SKILL.md#task-and-tracker-ids) and
[exact shadow lookup](../ready/SKILL.md#finding-an-existing-shadow).
For `/ready … and /execute`, start with Ready and reload the ID it returns. Use Execute for work
that benefits from specialized roles. A simple task can use one implementation dispatch.

In operator updates, [describe the work first](../../docs/ai-integration.md#citing-tickets-to-people). Add a linked ID in parentheses when useful. Keep canonical IDs in worker handoffs.

## Execution route

1. [Resolve the task and run preflight](references/entry-and-preflight.md) for every run, including
   resume. Return if the task is done. Check blockers, the owning repo, the pre-execute hook and the
   resolved design, implementation, review and landing settings.
2. **Step 2b-5b.** [Load and verify the current primary](references/load-context.md#step-2b-5b).
   Before escort, planning or dispatch, read one complete current primary or confirm its absence.
   Optional project rules and skills can be absent. That never bypasses primary validation.
3. [Route escort and decomposition](references/escort-and-decompose.md) for captured or research
   tasks with sufficient evidence, defined tasks without a plan, and existing trees with changed
   coverage. Read [unit classification](references/classify-units.md) to interpret the plan,
   handle operator gates and route legacy units.
4. [Route verification](references/verification-routing.md) from the parent's criteria. Only an
   explicit request in the current run opts in to
   [test-first work](references/verification-routing.md#test-first-work-on-request) for new and
   changed behavior. Preserve work uses its green gate and other modes use their
   respective proof. Read the shared [verification modes](../ready/references/verification-modes.md)
   and [model policy](../ready/references/model-policy.md) when selecting gates and seats.
5. [Run the scoped worker loop](references/worker-loop.md) while eligible children remain.
   [Recover artifacts and refresh approved scope](references/artifacts-and-recovery.md) on resume,
   interruption, failure or a changed decision. Use the [worked route](references/walkthrough.md)
   when you need an example spanning these branches.
6. **Step 3c-review.** [Run the resolved review route and, for complex or high-risk work, the separate blind audit](references/review-and-audit.md).
   Unresolved prerequisite work prevents final audit. The blind audit has its own restricted inputs.
7. [Apply and verify landing](references/landing.md) after review and any audit. If an open parent has a completed
   audit, resume here once preflight succeeds and confirm there is no reopened work or required audit still pending.
   Close the parent only after the owning repo's landing procedure succeeds. Record a blocker and
   leave it open when landing is pending.

Use the [lifecycle](../../docs/task-lifecycle.md#the-six-phases),
[definition gate](../../docs/task-lifecycle.md#the-definition-gate),
[decomposition flow](../../docs/decompose.md#the-flow),
[unit rules](../../docs/decompose.md#unit-rules), [operator gates](../../docs/decompose.md#gate-units),
[refresh rules](../../docs/decompose.md#refresh) and
[execution settings](../../docs/configuration.md#execution-workflows) for CLI and project policy.

## Roles and authority

Read the corresponding task contract before dispatching
[research](agents/research-agent.md), [design](agents/design-agent.md),
[implementation](agents/impl-agent.md) or [blind audit](agents/audit-agent.md).
A bundled template and a registered runtime role are separate. Check availability and the model
before spawning. A configured design or implementation workflow replaces that role's seat, so
confirm the runtime can resolve the skill or document and hold it to the role's contract. If a
bundled role is missing, use an authorized equivalent only if it can honor the same ownership and
input restrictions. Otherwise report the missing capability and pause that route. Apply [Claude availability fallback](#claude-availability-fallback) to model
seats. For any other unavailable model or workflow, report the setting and its source and pause
the affected route.

Follow the owning project's checkout and delivery rules. Read the code before changing it, check
assumptions and actual failure modes, and keep the diff surgical. Record consequential discoveries
outside the scope for follow-up without expanding the task. Ask at meaningful scope or authorization
decisions. Proceed through routine steps and the blind audit automatically.

The Bloon tree is the state of record. Use artifacts, commits and short structured returns as
handoff. Never create a separate workflow directory or state file, resume a failed worker's
conversation, or transfer implementation reasoning to audit.

## Claude availability fallback

When Claude is unavailable at preflight or during execution, switch to a comparable OpenAI
model through Codex for roles and data already authorized for that provider. Honor standing
approval across runs without asking again. If authorization is unclear, ask before transferring
the work. A missing runtime, unavailable model, failed authentication,
quota exhaustion, rate limit or provider outage qualifies. Check the actual error. A failed test,
a refusal, a permissions boundary or an operator gate never triggers a provider switch.

Choose an available tier by responsibility first. Use a strong reasoning tier for complex design,
security, independent review and blind audit, even when the original alias was Sonnet. Otherwise
map Opus to strong reasoning, Sonnet to standard coding and Haiku to lightweight retrieval. Preserve the role's tools, scope, evidence requirements and isolation, including
blind audit restrictions. Respect explicit provider restrictions and data boundaries. A named
workflow still controls its own internal routing.

Report the original model and source, reason and replacement. Record the switch on the task.
Confirm the previous worker has stopped and reconcile any partial edits before starting a fresh
seat. Reuse that route for affected retries during the outage without changing saved settings.
If Codex is unavailable or cannot honor the contract, pause that route and continue eligible work.
