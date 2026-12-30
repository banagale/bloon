---
name: ready
description: 'Use for "prepare this task" or "brief and decompose this issue". Attach the brief, verify criteria and apply work units before an explicitly requested execution. For external trackers, also use for “shadow this issue”.'
---

# Ready

Resolve the subject and read its current state before changing anything. Prepare one Bloon task with a primary engineering brief, tagged `done_when`, and verified work units. To list open, unblocked tasks, use the CLI command `bloon ready`.

## Choose the input

| Mode | Request | Route |
|---|---|---|
| A | Bare `/ready`, “ready this”, or a free-text subject | Brief the supplied problem using the conversation, then create a Bloon task. |
| B | An external tracker issue, “ready this issue”, or an explicit ref such as `/ready --ref linear:TEAM-123` | Read the issue, then reuse or create its Bloon shadow. |
| C | A Bloon task such as `/ready pd-12` | Enrich the canonical task in place. |

An explicit subject wins over loose conversation context. If bare `/ready` has a single issue ID pasted as the subject of the current problem, resolve that ID by the same rules. Otherwise use Mode A. For “ready this and execute it” or `/ready ... and /execute`, retain the execution request and resolve the subject first. Read [target resolution](references/target-resolution.md) for conversation context, task reads, or tracker lookup.

### Task and tracker IDs

1. An explicit tracker ref selects the tracker. For a bare ID, use `bloon show <id> --json` with the original spelling and check `bloon project list --json` for registered prefixes. When a Bloon task resolves, use its canonical response `id`, including for aliases.
2. A lowercase Bloon ID takes the Bloon route. For an uppercase tracker-shaped token that resolves in Bloon, check the exact tracker ID read-only before choosing. If both resolve, name both and ask which was meant. If the tracker confirms absence, use the Bloon task. If the lookup fails, stop and report the failure and explicit disambiguation options.
3. After a confirmed Bloon miss, a lowercase or registered-prefix ID is a missing Bloon task. An uppercase tracker-shaped ID with an unregistered prefix and no Bloon match takes the tracker route. Stop on confirmed tracker absence or lookup failure and report which occurred. A database or command failure is never a miss.

### External tracker authorization and disclosure

Use only tracker reads, including through other skills. Do not create, comment, update, transition or assign a tracker issue in Ready. Working and governance notes go on the Bloon task. Every tracker write requires explicit operator authorization and is a separate action outside Ready.

**Keep Bloon invisible in the external tracker unless the operator explicitly requests disclosure.** Omit Bloon’s name, task IDs, links and any indication that a shadow exists from issue titles, descriptions, comments, attachments and metadata. Authorization to update an issue does not authorize disclosure.

Keep the link in Bloon. Before sharing a draft, check link text, URLs, filenames, labels and hidden fields for local references. Remove any references the operator did not explicitly request. For an authorized update outside Ready, repeat this check on the final content and metadata before posting.

### Finding an existing shadow

When preparing an external issue, keep the detailed plan, decisions and evidence on the linked Bloon task. See [the paired issue example](../../docs/tracker-shadows.md) for the fields and how to draft a short tracker update.

For external issues only, “shadow TEAM-123”, “create a shadow for this issue” and “shadow this issue and prepare a /tech-briefing” select Mode B. Resolve the issue as above and follow the full preparation steps below. “Get it ready for execution” stops after preparation. Execute only on an explicit request to do the work.

For “find the shadow for TEAM-123” or another lookup alone, use the read-only [Bloon lookup](../bloon/SKILL.md). Stop after reporting matches or absence. Skip this section for free-text problems and native Bloon tasks.

A shadow is a Bloon task linked to the tracker issue. Run `bloon search --ref linear:TEAM-123 --global --json` before creating one. The search includes partial matches. Read each candidate with `bloon show <id> --json` and match both `refs[].type` and `refs[].value` to the exact reference. Reuse a unique exact match, even across projects. If multiple exact matches remain, name them and ask. Stop on failed lookups rather than assuming no shadow exists.

## Brief, review and prepare

**Preserve accepted work.** On existing tasks and subtasks, including work in progress or done, automatically fill only missing verification tags and canonical task references that preserve the accepted wording, order, scope, verification obligations and evidence. [Check the proposed changes](references/prepare-task.md#changes-to-accepted-work) before writing. Get operator confirmation before changing accepted criteria or verification obligations, removing evidence, reopening work or deleting tasks.

1. For an existing task, read `bloon read <task-id> --markdown`, relevant secondary attachments and the complete primary. For a completed task, verify and report any permitted corrections, then stop without replanning or starting Execute. Reuse the primary if it still covers the work and its claims hold against current code. Reuse commissions no design work. If it needs replacing or a change of direction, explain why. When a brief is needed, ask [Tech Briefing](../tech-briefing/SKILL.md) to author or revise it using the resolved subject and task or tracker context. Tech Briefing resolves and routes the [design](../tech-briefing/SKILL.md#route-the-design) before synthesis, including for briefs that later skip review. Ready orchestrates in the main thread, keeps review, attachment, definition and preparation authority, has no writer or design seats of its own and never implements code. When a design seat writes the brief, Ready uses its brief, done_when and proposed units as written and sends errors back to it. For material delegated work, use the [family model policy](references/model-policy.md).
2. Review a new or revised brief when any risk trigger applies, the cause or approach is uncertain, or the proposal is broad or complex. Roughly eight or more behavioral bullets or multiple conditional-scope bullets also trigger review. Review applies regardless of bullet count for schema or migrations, auth or authorization, security, data deletion, multiple surfaces, and blockers identified in the brief. Skip only for a clear, contained, single-surface proposal with a short, unambiguous list and no trigger. Read the [review procedure](references/brief-review.md) to resolve the project workflow, check the brief or handle a pending decision. Pause before changing the task when a material decision needs approval.
3. Derive a new `done_when` from the brief's `## Behavior list`. Carry tagged bullets verbatim and classify missing tags in older briefs. Use the canonical [verification modes](references/verification-modes.md) and read [verification cases](references/verification-cases.md) for mixed evidence, classification edge cases or preservation proof examples. Every bullet has exactly one tag. Never write untagged criteria or tests here.
4. Follow [task preparation](references/prepare-task.md) for project selection, creating or enriching the task, attaching with `--primary`, and saving multiline criteria. Reuse a sound existing plan. Preview plan changes and preserve stable keys on refresh. Ready may supply `--confirm` without asking the operator only after [checking the entire refresh](references/prepare-task.md#refresh-confirmation) and verifying that every protected change solely fills a missing verification tag or canonical task reference. Pause for any substantive or uncertain change, including any deletion. A standalone Mode A or B request for a new, small, step-shaped task can record why it has no work units. A combined request requires a plan.

## Verify and return

Run `bloon attachment dump <task-id>` and confirm the non-empty, singly tagged definition. Use the manifest to check the primary, then read its exact hash with `bloon attachment show <hash>` to verify the complete content. A truncated, missing or unreadable primary cannot pass on the dump alone.

Run `bloon decompose <task-id> --refresh --json` and verify persisted `last_plan.version`, each item's coverage, unit kinds and the existence of each planned subtask. For the standalone exception, verify the saved reason instead of plan coverage. Resolve failed checks before declaring readiness. See the [definition gate](../../docs/task-lifecycle.md#the-definition-gate) and [decompose flow](../../docs/decompose.md#the-flow).

After successful verification, a combined request immediately passes the canonical Bloon ID, verified definition and applied plan to [Execute](../execute/SKILL.md). Continue through its normal preflight and gates. If a lookup, approval or check blocks preparation, report the specific unresolved step and stop the handoff.

For standalone Ready, lead with a short description of the work and the [linked ID in parentheses](../../docs/ai-integration.md#citing-tickets-to-people). Include the project, mode and any tracker ref, primary brief, the design route Tech Briefing reported or that the primary was reused, changed criteria and plan, and whether review ran or was skipped and why. Include counts for new, update, preserve and other criteria, work units and gate units, and the ready set or saved reason for no units. If all existing inputs passed unchanged, say the task was already ready. Keep the summary short and give `/execute <task-id>` as the next command.
