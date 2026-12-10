# Classify units

Prefer the plan's `kind` from its apply output or the unit's tags. Read current blockers and
statuses before dispatch. `wave` and `ready_now` describe the ready set at apply time.

| Unit kind | Route |
|---|---|
| `research` | Research seat for an open question. |
| `design` | Design seat for a decision or specification another unit needs. |
| `implementation`, `rollout`, `docs`, `verification` | Implementation setting and verification routes from the Execute entry. |
| `review` | Step 3c-review in the main thread. |
| `operator` or `gate` tag | Operator gate below. |

- **Conditional**: report its outstanding decision and skip dispatch. Refresh when the decision
  changes the plan.
- **Needs brief**: prepare the child through `/tech-briefing` or Ready. Attach its brief as primary,
  coach and apply a plan for that child, then execute the resulting tree. Do not directly implement
  the oversized unit. Validate the child's primary before its planning or dispatch.
- Use the brief sections, files and commands named by the plan to orient the worker in the full
  brief and use the unit's proof as its completion check.

## Operator gates

Prepare the summary, dry-run result or exact command the operator needs. Put the handoff on the
gate as a comment, surface it to the user, and leave dependent work waiting. Use
`bloon done <id> --operator` only if the operator approved closing this gate in the current
conversation or performed the gated action themselves and you verified and recorded its result
on the gate. Otherwise leave closure to the operator. Never use the flag to bypass an unmade
decision. Continue any other eligible work in the active tree.

## Legacy titles and shared surfaces

Use title matching only for units without a kind (including manual and per-item trees). Override
a heuristic when the task context clearly indicates a different role.

| Title signal | Route |
|---|---|
| `Review:` or exact configured `review.closing_titles` match | Step 3c-review. |
| Research, investigate, explore, analyze, understand, debug, triage, root cause, benchmark, profile | Research. |
| Design, spec, specification, architecture, technical plan, RFC, proposal, interface | Design. |
| Other titles including verify, test and Documentation | Implementation route. |

Use the audit seat for the final blind audit only. Where eligible per-item implementation
children share the same edit surface, dispatch a contiguous batch in one seat and close it with
one atomic commit and one multi-ID call after proof. Distinct surfaces can run separately when
ownership and dependency constraints allow. Coach-then-apply should generally already group a
deliverable into one unit.
