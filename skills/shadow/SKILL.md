---
name: shadow
description: Turn a problem (from the current conversation or a tracker issue) into an enriched bloon shadow that is ready for /execute. Auto-detects two modes by argument shape - bare /shadow distills the problem from the conversation (no Linear issue created); /shadow PROJ-XXXX reads that Linear issue read-only. Calls /tech-briefing to author the brief, runs a conditional review gate, creates the shadow in the correct project, attaches the brief --primary, derives a verification-mode-tagged done_when, and plans its work units with bloon decompose (coach-then-apply). Use when user says "/shadow", "/shadow PROJ-XXXX", "shadow this", "make a shadow for this", "shadow this issue", "create an enriched shadow", "turn this into a bloon task".
---

# Shadow Skill

Turn a problem into an enriched bloon shadow that is ready for `/execute`. `/shadow` is the **orchestrator** of the shadow skill family: it resolves the problem (from the current conversation or a tracker issue), calls `/tech-briefing` to author the engineering brief, optionally runs a review gate, creates the bloon shadow, attaches the brief, derives a `done_when` from the brief's behavior list, plans its work units with `bloon decompose` (coach-then-apply), and hands back a shadow id ready to drive through `/execute`.

This skill does **not** write code and does **not** run `/tdd`. There is no implementation at shadow time. It produces a definition-phase bloon task and stops.

## Working stance

Work as a principal software engineer scoping a piece of work before anyone touches code. The output of `/shadow` is the contract that `/execute` later implements against, so be precise about what the shadow proves and resist padding the `done_when` with hypothetical future work. Read the issue and the relevant code before describing them; the heavy authoring lives in `/tech-briefing`, but `/shadow` owns the routing and the `done_when` derivation, and both must be correct.

bloon is internal tooling, so real tool, repo, and file names are used directly in this skill and in the artifacts it orchestrates. The reference-app-naming and client-facing rules still apply to anything that later lands in a product repo or a client-facing surface (PR text, Linear writes), but the brief and the shadow are internal working records.

## Trigger Phrases

- `/shadow` (bare, no issue id) - Mode A
- `/shadow PROJ-XXXX` or `/shadow --ref linear:PROJ-XXXX` - Mode B
- "shadow this" / "shadow this problem" - Mode A
- "shadow this issue" / "make a shadow for PROJ-XXXX" - Mode B
- "create an enriched shadow"
- "turn this into a bloon task"

## Two modes (auto-detected by argument shape)

The **invocation argument decides the mode**. Do not ask the user which mode to use; detect it.

| Invocation shape | Mode | Behavior |
|------------------|------|----------|
| A tracker id is present: `/shadow PROJ-XXXX`, `/shadow PROJ-123`, `/shadow --ref linear:PROJ-XXXX` | **Mode B** | Read that Linear issue (read-only) plus the current conversation for context. The shadow is created with `--ref linear:PROJ-XXXX`. |
| No tracker id: bare `/shadow`, "shadow this", "turn this into a bloon task" | **Mode A** | Distill the problem from the current conversation. No Linear issue is read and **none is created**. The shadow has no `--ref`. |

**Detection rule:** scan the invocation for a tracker id token - a `TEAM-NNNN` pattern (e.g. `PROJ-123`, `PROJ-456`, `OPS-789`) or an explicit `--ref linear:TEAM-NNNN`. If one is present, it is Mode B. Otherwise it is Mode A. If the user pastes an issue id into the conversation but invokes bare `/shadow`, treat the pasted id as a Mode B reference (the argument intent is clear); when ambiguous, prefer the explicit argument over loose conversation text.

## Linear is read-only

This skill never mutates a tracker issue and never creates one.

- **Mode B** reads the referenced Linear issue **via the `linear-integration` skill**, read-only, for title, description, comments, and state context. It does **not** add comments, change status, reassign, or otherwise write to Linear unless the user explicitly asks in the current turn (and even then, the write is a separate, user-requested action, not part of the `/shadow` flow). The issue id is carried into the shadow as `--ref linear:PROJ-XXXX` so the bloon shadow links back to it.
- **Mode A** creates **no** Linear issue. The problem lives only as a bloon shadow plus its attached brief. If the work later warrants a Linear issue, that is a separate, explicit user decision.

**Hard call-level restriction.** When invoking the `linear-integration` skill from `/shadow`, use **only READ operations** (read issue, read comments, read state). Do **not** call any comment / update / status-transition / assign / create API — not even to record a governance note. Governance notes, reconciliation notes, and any working commentary go on the **bloon shadow** (`bloon comment <task-id> "..."`), never on the Linear issue. The single exception is a Linear write the **current user turn explicitly requests**; even then it is a separate, user-authored action outside the `/shadow` flow, not something `/shadow` initiates on its own. This closes the indirect-mutation loophole where a reused skill or governance step writes to Linear without an explicit request.

This matches cross-cutting decision 5: Linear stays read-only by default; bloon is the working record.

## Relationship to `/tech-briefing`, `/tdd`, and `/execute`

- `/shadow` **calls** `/tech-briefing` to author the brief. It does not re-author the brief itself; `/tech-briefing` owns the bounded brief format, scoped file inventory, any material history pass, and the `## Behavior list`.
- `/shadow` **derives** the `done_when` from the brief's behavior list and **tags** each bullet with its verification mode, but it does **not run `/tdd`** - there is no code at shadow time. The tags remain useful whether implementation uses the default behavioral gate or user-requested TDD.
- `/execute` consumes the shadow this skill produces. `/execute` reads the verification-mode tags and routes each bullet to its evidence gate. Behavioral bullets use the normal impl-agent test gate by default and route to `/tdd` only when the user explicitly requests TDD for that run. The auto-shadow handoff lives in `/execute`; `/shadow` keeps a clean seam by returning a shadow id the caller can pass straight into `/execute`.

`/tech-briefing` is a bounded engineering implementation or diagnostic brief. It is not a product-requirements or spec-writing tool, and does not replace one.

## Model policy

`/shadow` runs in the main thread and has no writer subagents of its own; it delegates brief authoring to `/tech-briefing` and never writes code. See `skills/shadow/references/model-policy.md` for the family-wide policy governing any materially useful delegated seats.

## Project routing (AGENTS.md table)

The shadow is created in the bloon project that matches the work, per the AGENTS.md routing table:

| Work domain | bloon project (`-p`) | Prefix |
|-------------|----------------------|--------|
| Example product work (PROJ issues) | `product` | `pd-` |
| Cross-team architecture, tooling, shared infra (OPS issues) | `architecture` | `ex-` |
| Operations, parent-repo tooling, skills, agents, hooks, scripts | `orchestrator` | `or-` |
| Historical example work (only if explicitly revisited) | `example` | `ex-` |

Pick the project from the work's domain, not from the tracker team alone. PROJ product work → `product`; OPS architecture/tooling → `architecture`; operations and skill/agent/script work → `orchestrator`. When the domain is genuinely ambiguous, state the chosen project and why in the return so the user can redirect.

## Verification-mode classifier (done_when derivation)

`/shadow` derives the `done_when` from the brief's `## Behavior list`, where each bullet already carries exactly one verification-mode tag. The canonical taxonomy and routing live in `skills/shadow/references/verification-modes.md` - that file is the single source of truth; do not redefine the modes here.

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

Rules `/shadow` applies when deriving the `done_when`:

- **Carry the tags through verbatim.** The brief's behavior-list bullets already classify each outcome; the shadow's `done_when` is the same tagged block. Do not strip the tags - `/execute` reads them to route.
- **Only `[behavioral:new]` and `[behavioral:update]` bullets are TDD-eligible.** They use the normal impl-agent behavioral test gate by default and route to `/tdd` only after explicit user opt-in. `[behavioral:preserve]` routes to the green gate, and the other five modes route to their own gates.
- **`/shadow` derives, it does not choose TDD.** No code exists at shadow time; the current user request at execute time decides whether eligible behavioral bullets use `/tdd`.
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

Skip the gate (proceed straight to shadow creation) only when the brief is a contained, single-surface change with a clear root cause, a short unambiguous behavior list, **and** no risk trigger fired.

When the gate runs: invoke `/review-loop` against the brief artifact if that skill is installed (it is an optional integration, not bundled with bloon). If it is not installed, review the brief yourself with this checklist instead: every behavior bullet is observable and tagged with a verification mode, the file inventory matches the code, risks and dependencies are stated, and the plan does not exceed the stated scope. Then fold in-scope approved findings back into the brief without expanding its user story or constraints, then continue. When it is skipped, note in the return that the review gate was skipped and why (so the user can ask for it).

Watch item: if conditional skips later prove to miss briefs that needed review, tighten the heuristic toward always-on.

## Algorithm

1. **Resolve mode.** Scan the invocation for a tracker id (`TEAM-NNNN` or `--ref linear:TEAM-NNNN`). Present → Mode B; absent → Mode A. (See "Two modes" above.)
2. **Recon the subject.**
   - **Mode B:** read the referenced Linear issue via the `linear-integration` skill (read-only) for title, description, comments, and state. Also read the current conversation for context. Do not mutate the issue.
   - **Mode A:** distill the problem from the current conversation. Create no Linear issue.
   - In both modes, derive a kebab-case `<slug>` for the brief (from the issue id or a short problem summary, e.g. `proj-123-logs-toolbar`, `metric-seed-crash`).
3. **Author the brief - call `/tech-briefing`.** Hand it the resolved problem and (Mode B) the issue ref. `/tech-briefing` writes `/tmp/<slug>-briefing.md` ending in one tagged `## Behavior list`, and returns the brief path and those same bullets as paste-ready `done_when` text. Do not author the brief inline; `/tech-briefing` owns it.
4. **Conditional review gate (D2).** Apply the review-worthiness heuristic above. If review-worthy, run `/review-loop` on the brief and fold findings back in. If simple, skip and record that it was skipped.
5. **Check for an existing shadow (Mode B), before creating one.** Run `bloon search --ref linear:PROJ-XXXX` (use `bloon search --ref`, NOT `bloon list --ref` — `list` has no `--ref` flag). If a shadow already exists, do not create a duplicate: enrich the existing one (attach the brief, update the `done_when`) and return its id, or surface it and ask whether to enrich or start fresh. See "Finding an existing shadow" for the full rule. (Mode A has no `--ref`, so this check is skipped.)
6. **Create the bloon shadow.** Choose the project from the AGENTS routing table.
   - **Mode B:** `bloon add -p <project> "Shadow: PROJ-XXXX <short title>" --ref linear:PROJ-XXXX`
   - **Mode A:** `bloon add -p <project> "<short problem title>"`  (no `--ref`)
   Capture the new task id from the command output.
7. **Attach the brief as primary.** `bloon attachment add <task-id> /tmp/<slug>-briefing.md --primary`. The `--primary` label elevates the brief so `/execute`'s context loader keeps it (32KB budget for a primary attachment).
8. **Derive and set the `done_when`.** Take the brief's sole tagged `## Behavior list`, confirm every bullet carries exactly one verification-mode tag (classify any untagged bullet against `verification-modes.md`, including behavioral `:new` / `:update` / `:preserve` intent), then set it. Prefer writing the tagged block to a file and setting it with the file form so multi-line bullets survive intact:
   ```bash
   # write the tagged bullets to /tmp/<slug>-done-when.md, then:
   bloon edit <task-id> --done-when @/tmp/<slug>-done-when.md
   ```
   Only `[behavioral:new]` and `[behavioral:update]` bullets are TDD-eligible, but the tags do not request TDD; do not run `/tdd`.
9. **Decompose into work units.** Steps 7 and 8 are trigger events (a primary brief attached, `done_when` set), and bloon prints a decompose nudge for each. Act on it now rather than leaving it to `/execute`:
   - `bloon decompose <task-id> --json` for the coaching packet (items with stable IDs, the brief's Implementation Plan heading, the unit rules and the plan schema).
   - Write `/tmp/<slug>-plan.json`, slicing from the brief's Implementation Plan: one concern per unit and not finer than a deliverable, every item exactly once (or in `parent_items`), real dependencies in `blocked_by`, a `kind` per unit, operator decisions as gate units, unmade decisions `conditional`, and each unit's `sections`, `files`, `commands` and `proof`.
   - `bloon decompose <task-id> --units @/tmp/<slug>-plan.json`, fix every refusal and weigh every warning, then re-run with `--execute`.
   - A small, step-shaped brief (a few items, one edit surface) may skip units: say so in a comment (`bloon comment <task-id> "No work units: <reason>"`) so the next agent does not re-plan it.
   - If the shadow already had subtasks (an enriched existing shadow), use `bloon decompose <task-id> --refresh --json` and apply with `--units @plan.json --refresh --execute`.
10. **Verify.** `bloon attachment dump <task-id>` and confirm the brief is attached as primary and the `done_when` is present and tagged. Then `bloon decompose <task-id> --refresh --json` and confirm no item is uncovered, every unit has a kind, and the plan is attached (`last_plan.version`). If the dump shows the brief missing, the `done_when` empty, or the packet shows uncovered items, re-run the failed step before returning.
11. **Return and offer `/execute`.** Print the shadow id, the project, whether the review gate ran, the counts for each behavioral intent submode and the other modes, the number of work units and the ready set, and a one-line offer to drive it: `Shadow <id> ready. Run /execute <id> to drive it to completion.`

## Finding an existing shadow

Before creating a new shadow in Mode B, check whether one already exists for the issue:

```bash
bloon search --ref linear:PROJ-XXXX
```

Use `bloon search --ref`, **not** `bloon list --ref` (the `list` command has no `--ref` flag). If a shadow already exists, do not create a duplicate: enrich the existing one (attach the brief, update the `done_when`) and return its id, or surface it to the user and ask whether to enrich it or start fresh.

## Output budget

Return to the caller with:

- The shadow id and its project (e.g. `pd-1` in `product`).
- The mode that was detected (A or B) and, for Mode B, the linked Linear ref.
- The brief path (`/tmp/<slug>-briefing.md`).
- Whether the review gate ran or was skipped, and why.
- The count of `[behavioral:new]`, `[behavioral:update]`, `[behavioral:preserve]`, and other-mode bullets in the `done_when`.
- The number of work units, the gate units, and the ready set (or the recorded reason for no units).
- A one-line offer to run `/execute <shadow-id>`.

Do not dump the full brief or the full `done_when` inline; the shadow id, the brief path, and the behavior-count summary are the load-bearing return.

## Critical invariants

1. **Mode is auto-detected by argument shape.** Tracker id present → Mode B (read-only Linear); absent → Mode A (no Linear issue created). Never prompt the user to pick the mode.
2. **Linear stays read-only.** Mode B never mutates the referenced issue without an explicit user request; Mode A never creates a Linear issue.
3. **`/tech-briefing` authors the brief.** `/shadow` orchestrates; it does not re-author the bounded brief or behavior list itself.
4. **The brief is attached `--primary`.** The shadow's canonical reasoning artifact is the primary attachment.
5. **`done_when` is derived from the behavior list and verification-mode tagged.** Carry the tags through; classify any untagged bullet against `verification-modes.md`; only `[behavioral:new]` and `[behavioral:update]` bullets are TDD-eligible.
6. **`/shadow` does not run or request `/tdd`.** No code exists at shadow time. The user must explicitly opt in at implementation time.
7. **Conditional review gate.** Run `/review-loop` on the brief only for complex/ambiguous/high-risk briefs; simple briefs skip it (D2).
8. **Verify before returning.** `bloon attachment dump <task-id>` must confirm the primary brief and a non-empty tagged `done_when`.
9. **Use `bloon search --ref` to find existing shadows**, never `bloon list --ref`. Do not create duplicate shadows for the same Linear issue.
10. **Project routing follows the AGENTS table.** Product → `product`, architecture/tooling → `architecture`, ops/skills/scripts → `orchestrator`, historical examples → `example`.
