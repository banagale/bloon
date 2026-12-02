---
name: ready
description: "Prepare a bloon task for /execute with a technical brief, tagged done_when, and an applied work-unit plan. Bare /ready uses the conversation; /ready PROJ-123 prepares a tracker shadow; /ready pd-12 enriches an existing bloon task. Use for /ready, /ready what we've been talking about, ready this, get this ready, brief and decompose this, brief and decompose pd-12, ready this issue, make a shadow for PROJ-123, or turn this into a bloon task. Use /ready what we've been talking about and /execute, /ready pd-12 and /execute, or ready this and execute it to prepare and execute in one turn. Not the bloon ready CLI command, which lists unblocked tasks."
---

# Ready Skill

Prepare work for `/execute` from the conversation, a tracker issue, or an existing bloon task. `/ready` calls `/tech-briefing`, applies the conditional review gate, attaches the brief as primary, sets a verification-mode-tagged `done_when`, and applies a work-unit plan. After verification, return the task id or hand it directly to `/execute` when the user requested both.

**Not `bloon ready`.** `bloon ready` is a CLI command that lists open, unblocked tasks; `/ready` is this skill and makes one task ready to execute. When the user asks what is ready or what to work on, run the CLI command, not this skill.

A *shadow* is a bloon task linked to a tracker issue. Implementation and any explicitly requested TDD start in `/execute`.

## Working stance

Work as a principal software engineer scoping a piece of work before anyone touches code. The output of `/ready` is the contract that `/execute` later implements against, so be precise about what the task proves and resist padding the `done_when` with hypothetical future work. Read the issue and the relevant code before describing them; the heavy authoring lives in `/tech-briefing`, but `/ready` owns the routing and the `done_when` derivation, and both must be correct.

bloon is internal tooling, so real tool, repo, and file names are used directly in this skill and in the artifacts it orchestrates. The reference-app-naming and client-facing rules still apply to anything that later lands in a product repo or a client-facing surface (PR text, Linear writes), but the brief and the task are internal working records.

## Invocation and target resolution

Recognize `/ready ... and /execute`, `/ready and /execute`, and “ready this and execute it” as a single request. Set aside the execution request before resolving the subject.

| Invocation | Mode | Behavior |
|------------|------|----------|
| `/ready`, “ready this”, or free text such as `/ready what we've been talking about` | **A** | Brief the problem from the supplied subject and conversation. Create a bloon task. |
| `/ready PROJ-123`, `/ready --ref linear:PROJ-123`, “ready this issue”, or “make a shadow for PROJ-123” | **B** | Read the tracker issue and prepare its bloon shadow. |
| `/ready pd-12` or “brief and decompose pd-12” | **C** | Enrich the resolved bloon task in place. |

### Task and tracker IDs

Use this rule in both `/ready` and `/execute`:

1. An explicit `--ref linear:PROJ-123` selects the tracker. For a bare ID token, run `bloon show <id> --json` with the original spelling and use `bloon project list --json` to check registered prefixes. A successful show resolves a bloon task, including aliases. Use the canonical `id` it returns.
2. A lowercase bloon ID goes straight to the bloon task. On a confirmed miss, report an ID with a lowercase prefix or a registered prefix (case-insensitive) as a missing bloon task. Stop there. Report database or command failures separately.
3. If an uppercase tracker-shaped token resolves in bloon, check the exact tracker ID read-only. If both resolve, name both and ask which the user meant. If the tracker confirms it has no such issue, use the bloon task. If the check fails, report the lookup failure and give the explicit tracker ref and lowercase bloon ID as ways to disambiguate.
4. An uppercase `TEAM-NNNN` token with an unregistered prefix and no bloon match takes the tracker path. Report a missing tracker issue and stop.

An explicit subject wins over loose conversation text. With bare `/ready`, a single issue ID pasted as the subject of the current problem uses the same resolution rule. Otherwise use Mode A.

## Linear is read-only

This skill never mutates a tracker issue and never creates one.

- **Mode B** reads the referenced Linear issue **via the `linear-integration` skill**, read-only, for title, description, comments, and state context. It does **not** add comments, change status, reassign, or otherwise write to Linear unless the user explicitly asks in the current turn (and even then, the write is a separate, user-requested action, not part of the `/ready` flow). The issue id is carried into the shadow as `--ref linear:PROJ-XXXX` so the bloon shadow links back to it.
- **Mode A** creates **no** Linear issue. The problem lives only as a bloon task plus its attached brief. If the work later warrants a Linear issue, that is a separate, explicit user decision.

**Hard call-level restriction.** When invoking the `linear-integration` skill from `/ready`, use **only READ operations** (read issue, read comments, read state). Do **not** call any comment / update / status-transition / assign / create API — not even to record a governance note. Governance notes, reconciliation notes, and any working commentary go on the **bloon task** (`bloon comment <task-id> "..."`), never on the Linear issue. The single exception is a Linear write the **current user turn explicitly requests**; even then it is a separate, user-authored action outside the `/ready` flow, not something `/ready` initiates on its own. This closes the indirect-mutation loophole where a reused skill or governance step writes to Linear without an explicit request.

This matches cross-cutting decision 5: Linear stays read-only by default; bloon is the working record.

## Relationship to `/tech-briefing`, `/tdd`, and `/execute`

- `/ready` **calls** `/tech-briefing` to author the brief. It does not re-author the brief itself; `/tech-briefing` owns the bounded brief format, scoped file inventory, any material history pass, and the `## Behavior list`.
- `/ready` **derives** the `done_when` from the brief's behavior list and **tags** each bullet with its verification mode, but it does **not run `/tdd`** - there is no code yet. The tags remain useful whether implementation uses the default behavioral gate or user-requested TDD.
- `/execute` consumes the task this skill produces. `/execute` reads the verification-mode tags and routes each bullet to its evidence gate. Behavioral bullets use the normal impl-agent test gate by default and route to `/tdd` only when the user explicitly requests TDD for that run. `/execute` can call `/ready` for a tracker issue without a shadow. The combined invocation passes the verified task id directly into `/execute`.

`/tech-briefing` is a bounded engineering implementation or diagnostic brief. It is not a product-requirements or spec-writing tool, and does not replace one.

## Model policy

`/ready` runs in the main thread and has no writer subagents of its own; it delegates brief authoring to `/tech-briefing` and never writes code. See `skills/ready/references/model-policy.md` for the family-wide policy governing any materially useful delegated seats.

## Project routing

For a new task, use the project the work belongs to. An existing task keeps its project.

1. A project the user names wins.
2. Otherwise use the project bloon detects from the current directory (`project-config.yaml`); leave `-p` out.
3. If the repo's AGENTS.md routes work to other bloon projects by domain, follow it and pass `-p`.

Confirm that a name you pass with `-p` exists (`bloon project list --json`): `bloon add` registers an unknown name as a new project. When the domain is genuinely ambiguous, state the chosen project and why in the return so the user can redirect.

## Verification-mode classifier (done_when derivation)

`/ready` derives the `done_when` from the brief's `## Behavior list`, where each bullet already carries exactly one verification-mode tag. The canonical taxonomy and routing live in `skills/ready/references/verification-modes.md` - that file is the single source of truth; do not redefine the modes here.

The modes and their gates:

| Tag | Default gate | TDD-eligible when requested? |
|-----|------|-------------------|
| `[behavioral:new]` | impl-agent plus scoped behavioral test | **Yes** |
| `[behavioral:update]` | impl-agent plus scoped updated-contract test | **Yes** |
| `[behavioral:preserve]` | impl-agent plus green gate; existing tests/assertions are preserved | No |
| `[static]` | grep / lint / knip / typecheck over the diff | No |
| `[manual]` | interactive-qa-script run + LLM inspection of the live surface | No |
| `[recon]` | brief artifact / recorded decision | No |
| `[hygiene]` | reference-app-naming scan + private-path/leak scan | No |
| `[governance]` | evidence / closure-note / follow-up checks | No |

Rules `/ready` applies when deriving the `done_when`:

- **Carry the tags through verbatim.** The brief's behavior-list bullets already classify each outcome; the task's `done_when` is the same tagged block. Do not strip the tags - `/execute` reads them to route.
- **Only `[behavioral:new]` and `[behavioral:update]` bullets are TDD-eligible.** They use the normal impl-agent behavioral test gate by default and route to `/tdd` only after explicit user opt-in. `[behavioral:preserve]` routes to the green gate, and the other five modes route to their own gates.
- **`/ready` derives, it does not choose TDD.** No code exists yet; the current user request at execute time decides whether eligible behavioral bullets use `/tdd`.
- **Exactly one tag per bullet, no exceptions.** Conditional-scope outcomes use the SPLIT-bullet convention rather than a dual-tag single bullet (Section 5 of `verification-modes.md`):
  ```
  - [behavioral:new] Each in-scope visible action is implemented.
  - [governance] Any deferred/superseded action is documented with evidence and the issue remains open.
  ```
  The `[behavioral:new]` bullet routes to the default behavioral test gate (or `/tdd` when explicitly requested); the `[governance]` bullet routes to the evidence/closure gate. Never write a single bullet carrying two tags.
- If the brief's behavior list is missing tags (e.g. an older brief), classify each bullet against the taxonomy before writing the `done_when`; never write an untagged `done_when`.

The criterion-vs-evidence and discovery-pivot semantics in `verification-modes.md` apply: bullets are observable behavior (stable), tests are evidence (revisable). Write each bullet as a criterion, not as a specific test or hook name.

## Conditional review gate (decision D2)

Run `/review-loop` on the brief **only** when the brief is complex, ambiguous, or high-risk. Simple briefs skip the gate. This is conditional by default, not always-on.

**Risk-based triggers are DOMINANT over the bullet-count heuristic.** If any risk trigger fires, the brief is review-worthy regardless of how few bullets it has. A 2-bullet auth or data-deletion brief always reviews. Treat a brief as review-worthy (run `/review-loop` on the brief) when **any** of these hold:

- The change is high-risk (dominant triggers — these review regardless of bullet count): schema/migration changes, auth/authz, security-sensitive paths, data deletion, multi-surface changes, or anything the brief's Dependencies/Risks section marks as blocking.
- The proposed solution spans multiple services, repos, or surfaces (broad blast radius).
- The root cause is uncertain, contested, or the brief itself flags ambiguity in the approach.
- The behavior list is large (heuristic: ~8+ behavioral bullets) or carries multiple conditional-scope bullets. This count heuristic is a **floor that only escalates** — it can never veto a risk trigger. A small behavior list does not make an auth/data-deletion/schema/security/multi-surface brief skip review.

Skip the gate (proceed to task preparation) only when the brief is a contained, single-surface change with a clear root cause, a short unambiguous behavior list, **and** no risk trigger fired.

When the gate runs: invoke `/review-loop` against the brief artifact if that skill is installed (it is an optional integration, not bundled with bloon). If it is not installed, review the brief yourself with this checklist instead: every behavior bullet is observable and tagged with a verification mode, the file inventory matches the code, risks and dependencies are stated, and the plan does not exceed the stated scope. Then fold in-scope approved findings back into the brief without expanding its user story or constraints, then continue. When it is skipped, note in the return that the review gate was skipped and why (so the user can ask for it).

Watch item: if conditional skips later prove to miss briefs that needed review, tighten the heuristic toward always-on.

## Algorithm

1. **Resolve the target** using the invocation rules above. Derive a short kebab-case slug from the task id, tracker id, or subject.
2. **Read the subject and any existing task.**
   - **Mode A:** distill the problem from the supplied subject and surrounding conversation.
   - **Mode B:** read the tracker issue and its comments alongside the conversation, then find an existing shadow (see below). Reuse a single matching shadow through the existing-task path in this step.
   - **Existing task (Mode C or a matched shadow):** if `bloon show <task-id> --json` reports `done`, report it and stop. Otherwise read it in full with `bloon read <task-id> --markdown`. Read relevant secondary attachments as briefing input, especially when there is no primary. Check any primary brief against the task and current code. Reuse it when it still covers the work and its claims hold.
3. **Call `/tech-briefing` when a brief is needed.** Pass the resolved subject, existing task context and tracker ref when applicable. It writes `/tmp/<slug>-briefing.md` with one tagged `## Behavior list`. For a stale primary, tell the user why it needs replacement.
4. **Apply the conditional review gate (D2)** to a new or revised brief. Fold approved findings back in. If the gate needs a decision, report what is pending and pause.
5. **Prepare the criteria.** For a new definition, copy the tagged behavior list, classifying any untagged bullets against the taxonomy above. For an existing definition, keep the wording and order of every bullet. Add missing tags or in-scope bullets only as needed and show the before/after for those changes. Get the user's agreement before dropping or rewording any bullet. If a material decision is pending, report it and pause before writing changes.
6. **Create only if there is no existing target.** Choose the project as described above and capture the new id.
   - **Mode A:** `bloon add "<short problem title>"`
   - **Mode B:** `bloon add "Shadow: PROJ-123 <short title>" --ref linear:PROJ-123`
7. **Attach and set only what changed.** For a new or replacement brief, run `bloon attachment add <task-id> /tmp/<slug>-briefing.md --primary`. Report when a replacement demotes the old primary, which remains attached. For a new or changed definition, write the tagged block to a file and run `bloon edit <task-id> --done-when @/tmp/<slug>-done-when.md` so multi-line bullets survive.
8. **Decompose.** Get the coaching packet with `bloon decompose <task-id> --json`; add `--refresh` when there are subtasks. If the existing brief and criteria were kept and the applied plan still fits and covers them, keep the plan and go to Verify. Otherwise:
   - Write `/tmp/<slug>-plan.json` using the packet and the brief's Implementation Plan. Group by deliverable, cover every item once (including `parent_items`), give every unit a `kind`, wire real dependencies, and capture `sections`, `files`, `commands` and `proof`. Represent operator decisions with gate units and unmade decisions with `conditional`.
   - Preview with `bloon decompose <task-id> --units @/tmp/<slug>-plan.json --json`, fix refusals, address warnings, then re-run with `--execute`. For existing subtasks, use `--refresh` on both commands, keep unit keys, and report changes from the preview before applying. If the preview lists `needs_confirm`, get the user's approval before passing `--confirm`.
   - For standalone Mode A or B on a new, small, step-shaped task, units may be skipped. Record why with `bloon comment <task-id> "No work units: <reason>"`.
9. **Verify.** Run `bloon attachment dump <task-id>` and check for the primary brief and a non-empty definition with exactly one verification-mode tag per bullet. Run `bloon decompose <task-id> --refresh --json` and check `last_plan.version`, coverage and unit kinds. Check that each planned unit still has its subtask. For an intentionally unit-free task, verify the recorded reason instead of plan coverage. Fix failed checks before declaring the task ready. If the original brief, criteria and plan all passed unchanged, say the task was already ready.
10. **Return or execute.** If the user requested both skills, pass the canonical task id and verified definition and plan to `/execute` immediately. Continue through that skill's normal preflight and execution gates. If a review, approval or real question stops preparation, say what is needed. For standalone `/ready`, return the summary below.

## Finding an existing shadow

Before creating a shadow, run `bloon search --ref linear:PROJ-123 --global --json` (the shadow may be in another project). Search matches partial refs, so check each candidate's `refs` with `bloon show <id> --json` for an exact match. Enrich a single matching task. If multiple tasks match exactly, name them and ask which to use.

## Output budget

Return to the caller with:

- The task id and its project (e.g. `pd-1` in `product`).
- The mode that was detected (A, B or C) and, for Mode B, the linked Linear ref.
- The brief path or existing primary attachment, and any changes to the previous definition or plan.
- Whether the review gate ran or was skipped, and why.
- The count of `[behavioral:new]`, `[behavioral:update]`, `[behavioral:preserve]`, and other-mode bullets in the `done_when`.
- The number of work units, the gate units, and the ready set (or the recorded reason for no units).
- For standalone `/ready`, the next command (`/execute <task-id>`).

Keep the summary short. Show changed criteria in the before/after when updating an existing definition.

## Critical invariants

1. **Resolve IDs before routing.** Use the canonical bloon id for an existing task.
2. **Linear stays read-only.** Mode B never mutates the referenced issue without an explicit user request; Mode A never creates a Linear issue.
3. **`/tech-briefing` authors the brief.** `/ready` orchestrates; it does not re-author the bounded brief or behavior list itself.
4. **The brief is attached `--primary`.** The task's canonical reasoning artifact is the primary attachment.
5. **`done_when` is verification-mode tagged.** Derive new criteria from the behavior list and preserve existing wording unless the user agrees to change it.
6. **`/ready` does not run or request `/tdd`.** No code exists yet. The user must explicitly opt in at implementation time.
7. **Conditional review gate.** Run `/review-loop` on the brief only for complex/ambiguous/high-risk briefs; simple briefs skip it (D2).
8. **Verify before returning.** `bloon attachment dump <task-id>` must confirm the primary brief and a non-empty tagged `done_when`.
9. **Use `bloon search --ref` to find existing shadows**, never `bloon list --ref`. Do not create duplicate shadows for the same Linear issue.
10. **The task goes in the project the work belongs to**: the named one, else the detected one, else the repo's AGENTS.md routing. Never create a project by passing an unknown `-p`.
