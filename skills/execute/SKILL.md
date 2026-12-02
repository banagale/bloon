---
name: execute
description: Drive a bloon task from definition through completion via specialized agent delegation. If the task lacks done_when, enters escort mode to draft criteria — silent-commit when confidence is high, one approval round-trip only when confidence is low. Use when user says "/execute", "execute this task", "drive this to completion", "implement end to end", "run this through". For "/ready ... and /execute", continue from the verified task handed over by /ready.
---

# Execute Skill

Drive a bloon task from definition through completion via specialized agent delegation. The bloon task tree serves as the state machine.

## Working stance

When running `/execute`, work as a **principal software engineer**: slowly, methodically, deliberately. Treat every output as if a panel of similarly senior engineers will review it. That means: read code before changing it, check assumptions explicitly, verify tests cover the actual failure mode, write commit messages that explain *why*, and keep the change set surgical.

**Do not gold-plate, but do not turn a blind eye either.** A principal engineer recognizes that the smallest correct change is usually right for the change at hand — resist growing the current scope with surrounding-code refactors, abstractions for hypothetical futures, or optional improvements the spec didn't ask for. That restraint is not the same as ignoring problems you notice while working. When you spot credible cruft, an implementation gap affecting correctness or customer experience, a measurable opportunity to improve, or a load-bearing concern the spec doesn't address, **file a follow-up bloon issue** (`bloon add ... -p <project>`) with enough context that it stands on its own, then keep working the current scope. Drive-by improvements belong in their own tickets where they get the attention they deserve.

The pace matters too. When in doubt between speed and care, choose care. Pause to confirm direction at meaningful decision points (merge gate, scope changes, ambiguous failure modes), but do not pause for routine procedural steps the skill already prescribes (e.g., the synthetic audit — that runs automatically).

## When to Use

Use `/execute` for complex multi-phase work (3+ done_when items) that benefits from specialized agents (research, design, implementation, audit). Simple tasks ("add --limit flag") don't need this; the AI implements directly.

If you invoke `/execute` against a tracker issue id (e.g. `PROJ-XXXX`) that has no bloon shadow yet, `/execute` hands off to `/ready` to create and enrich one first (see the auto-`/ready` step under Entry Point Algorithm). Use `/ready ... and /execute` to prepare and execute a task in one turn.

If the task is in `captured` or `research` phase but has enough context to propose done_when (Linear ref, description ≥ 40 chars, or a parent task with its own done_when), `/execute` enters **escort mode** (Step 0 below) to draft criteria. Default behavior is silent commit when the AI is confident in the draft — no round-trip. Approval is requested only when confidence is genuinely low (thin description with no parent shape, conflicting source signals, or scope ambiguity). This replaces the historical two-skill handshake (/bloon to escort, then re-run /execute) and removes the always-confirm round-trip when the user has done decent up-front research.

## Trigger Phrases

- `/execute` or `/execute pd-12`
- `/ready ... and /execute` (start with `/ready`)
- "execute this task"
- "drive this to completion"
- "implement end to end"
- "run this through"

## Preconditions

Before starting, verify:
1. `bloon` CLI is available
2. Task ID is resolved (from argument or `bloon focus`)
3. Either (a) task has `done_when` criteria (phase ≥ defined) OR (b) task is in `captured`/`research` phase with **sufficient context to draft done_when**. Sufficient context heuristic: any one of — non-empty Linear ref, description ≥ 40 chars, OR a parent task with its own done_when. If none of these hold, stop and ask the user to enrich the task.
4. Task is not already done
5. Task is not blocked

**Agent types:** This skill delegates to four subagents — `research-agent`, `design-agent`, `impl-agent`, `audit-agent` — via the `Agent` tool's `subagent_type` parameter. Definitions are bundled in `skills/execute/agents/`.

**Note on agent `skills:` field:** Agent definitions support a `skills:` frontmatter field for preloading skills at startup, but it is static (same skills every invocation). Since /execute needs per-task dynamic context, Step 2b uses prompt injection instead. This was evaluated and the static `skills:` approach was deliberately skipped.

## Entry Point Algorithm

For a direct invocation, resolve the target using [Task and tracker IDs in `/ready`](../ready/SKILL.md#task-and-tracker-ids). Use the canonical bloon id from `bloon show <id> --json`; a tracker target follows the shadow lookup below. Use the returned `phase` for routing. For subtask details, run `bloon subtasks <id> --json`.

### Handoff from `/ready`

For `/ready ... and /execute`, start with `/ready`. When it verifies the task, use the canonical id it passes back and reload task state. Continue through normal preflight and phase routing with the verified brief, criteria and plan. Re-brief or re-plan only if the underlying task state changed and the relevant checks fail.

### Tracker-ref target (auto-`/ready`)

1. **Resolve the shadow** using the [exact-ref lookup in `/ready`](../ready/SKILL.md#finding-an-existing-shadow).
2. **Shadow exists:** load it via `bloon show <shadow-id> --json` and proceed to Phase Routing.
3. **No shadow exists:** invoke `/ready --ref linear:<ID>` to prepare the shadow. Continue with the verified task as in the handoff above.

**D3 confirmation policy (mirror the escort-mode HIGH/LOW framing).** The auto-`/ready` step is silent when context is rich and asks once when context is thin:

- **HIGH confidence (silent, default):** the Linear issue is detailed AND the current conversation makes the work clear. Invoke `/ready --ref linear:<ID>` without prompting, print a one-line update (`No shadow for <ID>; created shadow <shadow-id> via /ready. Proceeding.`), and continue.
- **LOW confidence (ask once):** the issue is thin OR the conversation gives little shape. Ask a single confirmation (`No shadow exists for <ID>. Create one via /ready and execute it?`) before invoking `/ready`. One round-trip only; do not re-ask after approval.

When in doubt between HIGH and LOW, prefer HIGH — `/ready`'s own review gate and the `/execute` merge gate are downstream checks, and a shadow is cheap to edit.

**Worked example — `/execute PROJ-XXXX` with no shadow:**

```
/execute PROJ-4321

1. The shared ID rule resolves PROJ-4321 as a tracker ref.
2. bloon search --ref linear:PROJ-4321 --global --json
   -> (no results) — no shadow exists.
3. HIGH confidence (issue is detailed, conversation is clear) -> silent auto-shadow:
   /ready --ref linear:PROJ-4321
   -> Mode B: reads PROJ-4321 read-only, /tech-briefing authors the brief,
      brief attached --primary, tagged done_when set, work-unit plan applied.
   -> returns shadow pd-1850.
   Print: "No shadow for PROJ-4321; created shadow pd-1850 via /ready. Proceeding."
4. Continue with pd-1850: bloon show pd-1850 --json -> phase routing as normal.
```

(Documents the demonstrable path. A live `/execute` against a named real Linear-ref-without-shadow is recorded as a manual follow-up.)

### Phase Routing

**captured or research** (no done_when):
Check the sufficient-context heuristic from Preconditions item 3. If the task passes, branch to **Step 0: ESCORT** (below) to draft and approve done_when, then fall through to DECOMPOSE. If the task fails (no Linear ref, short description, no parent done_when), STOP with:
> "This task has no done_when criteria and not enough context to propose them. Add a Linear ref, a longer description, or enrich via the escort pattern in `/bloon` SKILL.md, then re-run `/execute`."

**defined** (has done_when, no subtasks):
Start at the DECOMPOSE step below. This is the most common entry point.

**decomposed** (has subtasks, none in_progress):
Check coverage first: `bloon decompose <parent-id> --refresh --json`. If items are uncovered or the definition changed since the last applied plan, re-plan (Step 1, "If subtasks already exist"). Then load existing subtasks, classify them, queue them, and begin the EXECUTION LOOP.

**in_progress** (some subtasks done, some open):
This is a resume. Read completed subtask notes to recover artifact paths. **Check first:** if all subtasks (including audit) are done but the parent is still open, this means a previous session completed the audit but did not merge. Skip directly to **4c. Merge gate**. Otherwise, find the next incomplete subtask and continue the EXECUTION LOOP from there.

**done**:
> "Task is already complete."

### Pre-flight

After phase routing, before execution:
1. Set focus: `bloon focus <task-id>`
2. Mark the parent task in progress: `bloon edit <task-id> --status in_progress` (only if the parent itself is the active work item and has no active subtasks yet)
3. Check for blockers in `blocked_by` field. If blocked, report blockers and stop.
4. Load parent context if this task has a `parent_id` (for broader context).
5. **Project-level preflight hook.** If the repo-root `project-config.yaml` defines `hooks.pre_execute`, invoke it with the task id as the sole argument. The hook's exit code governs flow: exit 1 means BLOCKED — print the hook's stderr output and stop (do NOT decompose or dispatch subagents). Exit 0 means proceed; any stdout the hook emits is structured data (e.g., a Linear reconciliation report) that the orchestrator should interpret per the project's `.claude/rules/*.md`. If `hooks.pre_execute` is unset or the file is missing, treat as a no-op. This lets projects enforce their own issue-governance rules (e.g. Linear Epic→Feature→Capability decomposition) without this skill knowing the details.
6. **Stacked-branch upstream guard.** When executing in a nested product repo on a local work branch (`fix/`, `feature/`, `hotfix/`, or `release/`), verify that the branch is not still tracking a different remote work branch from an earlier stacked-PR setup. This guard is intentionally narrow: it must NOT delete, reset, rebase, or push anything; it only clears stale tracking metadata when the upstream is another work branch with a different name. Run this before implementation and again before the first commit if the active repo changed:
   ```bash
   branch="$(git branch --show-current)"
   upstream="$(git rev-parse --abbrev-ref --symbolic-full-name @{u} 2>/dev/null || true)"
   case "$branch:$upstream" in
     fix/*:origin/fix/*|feature/*:origin/feature/*|hotfix/*:origin/hotfix/*|release/*:origin/release/*)
       if [ "$upstream" != "origin/$branch" ]; then
         git branch --unset-upstream
       fi
       ;;
   esac
   ```
   This catches the edge case where a branch was created from an unlanded dependency branch (for example `feature/A` tracking `origin/feature/B`), then later reoriented to `origin/dev` after the dependency landed. Correctly tracked feature branches, branches with no upstream, and branches tracking `origin/dev` are left alone.

## Execution Flow

### Step 0: ESCORT (captured/research phase only)

Skip this step if the task is already `defined` or later. Runs ONLY when Phase Routing directed here from `captured`/`research`.

Goal: produce a done_when and proceed to DECOMPOSE. Most of the time the AI has enough up-front research to draft criteria with high confidence and should NOT stop to ask — silent commit is the default. Only stop for explicit approval when confidence is genuinely low.

1. Load task context: `bloon show <task-id> --json`. If a `linear:XXX-NNN` ref is present, also read the Linear issue via the `linear-integration` skill. If a `parent_id` is present, read the parent's done_when via `bloon show <parent-id>`.
2. Also read auto-loaded bloon task context (Step 2b-5b) and any relevant briefing attachments on the task.
3. Draft a bullet-formatted done_when modeled on the user's recent approved shape (look at `/tmp/*-done-when.md` or recently-closed sibling tasks under the same parent for style). Keep bullets granular: one observable behavior per bullet. Include a closing `Review:` item and a `Documentation:` item per the project's `task.decompose.closing_subtasks` config (or bloon's defaults if unconfigured).
   - **Apply verification-mode tags when confident.** When the escort draft expresses a clear observable behavior, tag each bullet with its verification mode per `skills/ready/references/verification-modes.md` (e.g. `[behavioral]`, `[static]`, `[manual]`) so `/execute` can select the right verification gate. Tags describe evidence; they do **not** opt the run into `/tdd`. Legacy untagged `done_when` (drafted without confident tags, or pre-existing on the task) remains on the existing impl-agent path. Do not force a tag onto a bullet whose mode is genuinely unclear — leave it untagged and it follows the impl-agent path.
4. **Self-assess confidence in the draft.** Classify as HIGH or LOW using this rubric:
   - **HIGH** (default — proceed without asking): any of —
     - The Linear ref (or task description) is detailed enough that the bullets are direct paraphrases of behavior already described, with no scope ambiguity.
     - A parent task with its own done_when supplies the shape and scope; the draft is a sibling-style refinement.
     - Recon artifacts on the task (attached briefs, recon manifests, screenshots) make the behavior unambiguous.
   - **LOW** (stop and ask): any of —
     - Description is thin (≤120 chars) AND there is no parent done_when AND no recon artifact.
     - The draft introduces scope the source material doesn't clearly justify (new pages, new APIs, new integrations not mentioned).
     - Source signals conflict (e.g., Linear says X, attached brief says Y) and the draft picks one.
     - The task spans multiple distinct surfaces and the boundary between in-scope and out-of-scope is judgment-dependent.
   When in doubt between HIGH and LOW, prefer HIGH. The user is on the loop and can interrupt; round-trips are more expensive than a wrong-but-recoverable draft, since done_when can be edited anytime.
5. **On HIGH confidence (silent commit, default path):** write the bullets directly via `bloon edit <task-id> --done-when "<bullets>"`, log a comment summarizing the source signals (e.g., `bloon comment <task-id> "Escort: drafted from Linear PROJ-XXXX description (high confidence, no approval round-trip)."`), then fall through to Step 1 DECOMPOSE. Print a one-line update to the user so the silent commit is visible in the transcript: `Escort committed done_when (HIGH confidence, source: <signal>). Proceeding to DECOMPOSE.`
6. **On LOW confidence (ask):** present the draft to the user with the specific reason confidence is low (e.g., "Description is short and no parent shape — please confirm or edit before I proceed."). Wait for approval, edit, or rejection.
   - **On approval (including edit-then-approve):** write via `bloon edit <task-id> --done-when "<approved bullets>"`, then fall through to Step 1 DECOMPOSE.
   - **On rejection or abort (user cancels before approving):** do NOT write anything. Record `bloon comment <task-id> "Escort draft presented but not approved (session <session-id>, <timestamp>). Re-running /execute will regenerate a draft."` Then STOP.
7. **On user interruption (Ctrl-C mid-draft):** same behavior as rejection — leave the task in `captured` phase with a comment. The draft is cheap to regenerate on the next session.

### Step 1: DECOMPOSE

If starting from "defined" phase (no subtasks yet), plan work units with coach-then-apply. Do not
run a bare `bloon decompose --execute`; bloon refuses it.

1. **Coach.** Run `bloon decompose <parent-id> --json`. Read the packet: the items and their
   stable IDs, the primary brief (`bloon attachment show <hash>`, especially its Implementation
   Plan), existing subtasks, the closing subtasks, the unit rules and the schema.
2. **Plan.** Write `/tmp/<parent-id>-plan.json` per the packet's schema and rules: one concern
   per unit, not finer than a deliverable, every item covered exactly once (or kept in
   `parent_items`), items verbatim, every real dependency in `blocked_by`, a `kind` on every unit,
   operator decisions as gate units, unmade decisions as `conditional`, `files`, `sections`,
   `commands` and `proof` on each unit, and landed work recorded with `status` plus `evidence`.
   When planning is hard (a large brief, many items), plan in the main thread or with the
   strongest available model; implementation subagents never plan units.
3. **Validate.** Run `bloon decompose <parent-id> --units @/tmp/<parent-id>-plan.json --json`.
   Fix every refusal. Read every warning and either fix the plan or note why it stands.
4. **Apply.** Re-run with `--execute`. Parse the JSON: `units[]` carries each unit's `subtask`,
   `kind`, `gate`, `conditional`, `needs_brief`, `wave` and `ready_now`; `closing_subtasks[]`
   lists the closers (added once at the parent, blocked by every unit, skipped when a unit has
   the same kind). **Trust bloon's output** for closing-subtask policy: it reads
   `task.decompose.closing_subtasks[]` from `project-config.yaml` if present, or emits its
   defaults. The skill never re-creates closing subtasks.
5. Queue all subtasks: `bloon queue add --from-subtasks <parent-id>`
6. Proceed to classification

**Small, step-shaped tasks** (a few items that are already steps, one edit surface): use
`bloon decompose <parent-id> --per-item --execute --json` instead, or skip subtasks entirely and
implement directly.

**If subtasks already exist** (the "decomposed" phase, or a definition change during the run):
run `bloon decompose <parent-id> --refresh --json` first. If any item is uncovered, or the brief
or definition changed since the last applied plan, re-plan with the same unit keys and apply with
`--units @plan.json --refresh --execute`. Never pass `--confirm` (which rewrites or deletes
in-progress or done subtasks) without the operator's agreement.

### Step 2: CLASSIFY SUBTASKS

**Route by unit kind first.** A subtask created from a plan carries the `unit` tag and its kind
as a tag (`bloon show <id> --json` -> `tags`), and the apply output lists `kind` per unit. Route
on it, not on title keywords:

| Unit kind | Route |
|-----------|-------|
| `research` | research-agent |
| `design` | design-agent |
| `implementation`, `rollout`, `docs`, `verification` | impl-agent (batched when units share an edit surface) |
| `review` | main thread (3c-review) |
| `operator` or tag `gate` | **operator gate**: prepare what the operator needs (dry-run output, a summary, the exact command), post it as a comment, `say` it, and stop that lane. Only the operator closes a gate (`bloon done <id> --operator`); never pass `--operator` yourself. Units it blocks wait. |

Also, before dispatching any unit:
- **`conditional` tag:** skip it; it waits on a decision not yet made. Report it as waiting.
- **`needs-brief` tag:** do not implement it directly. Write its brief (/tech-briefing or
  /ready), attach it `--primary` to that subtask, run coach-then-apply on it, then execute its
  own units.
- **Start context:** each unit's description names the brief sections, files and commands it
  needs, and its proof. Load that slice of the brief for the agent instead of the whole brief,
  and make the proof the agent's completion check.
- **Ready set:** dispatch only units whose blockers are done; `ready_now` and `wave` in the
  apply output give the parallel waves.

Subtasks without a unit kind (per-item mode, hand-made, or created before coach-then-apply) fall
back to the title-keyword heuristic below:

| Keywords in title | Agent type | When to use |
|------------------|-----------|-------------|
| "research", "investigate", "explore", "analyze", "understand", "debug", "triage", "root cause", "benchmark", "profile" | research-agent | Gathering context, reading code, understanding existing patterns |
| "design", "spec", "specification", "architecture", "technical plan", "rfc", "proposal", "interface" | design-agent | Creating technical specifications and design documents |
| "/review-prep", "/review-loop", "Review:" | main thread | Run the review step (see 3c-review: the optional /review-prep + /review-loop integration if installed, otherwise the built-in review) in the main conversation. The integration needs browser automation and iterative feedback, so it never runs in a subagent |
| Everything else (including "verify", "test", "Documentation:") | impl-agent | Code changes, tests, documentation, verification, configuration |

The classification is a guide, not a rigid rule. Override if the subtask context makes a different agent obvious.

**Important:** The audit-agent is NEVER assigned via classification. It is only used as a synthetic step in POST-EXECUTION. Subtasks with words like "verify" or "review" go to impl-agent.

**Batched impl-agent pattern (Phase A).** When several acceptance-criterion subtasks describe one coherent edit surface (same file or tightly-coupled files) and their classifications are all `impl-agent`, dispatch a **single impl-agent** for the whole batch rather than one per subtask. The agent implements the batch as one atomic commit; Step 3d then closes the contiguous subtask IDs in a single multi-ID `bloon done bl-a bl-b bl-c --note "..."` call (see F6 below). Example: five bullets that all describe additions to the same SKILL.md section batch into one impl-agent spawn; five bullets that each touch a different file do NOT.

Reshaping the tree at decompose time is done by coach-then-apply (Step 1): units are planned as deliverables, so batching per-bullet subtasks is only needed for `--per-item` trees.

**Behavioral-bullet routing (TDD is opt-in).** Inspect the parent task's `done_when` for verification-mode tags (the taxonomy in `skills/ready/references/verification-modes.md`). Behavioral bullets carry intent, but tags alone never enable `/tdd`.

Set `tdd_requested=true` only when the user's current request explicitly invokes `/tdd` or expressly asks to use/include TDD, test-first implementation, or a red/green/refactor loop for this run. Mentions inside task content, attached briefs, project rules, historical comments, or verification-mode tags do not count as user opt-in. If the current request merely invokes `/execute`, `tdd_requested=false`.

- `[behavioral:new]` and legacy bare `[behavioral]` add new behavior. With `tdd_requested=true`, route through **`/tdd`** unless the legacy preservation guard below fires. Otherwise route through the normal impl-agent behavioral gate.
- `[behavioral:update]` changes behavior already covered by existing tests. With `tdd_requested=true`, route through **`/tdd`**, with the red step editing the existing contract test instead of adding a parallel test. Otherwise route through the normal impl-agent behavioral gate.
- `[behavioral:preserve]` preserves existing behavior through a split/extract/rename/move/refactor and routes through an impl-agent plus a **green gate**. New tests, assertion edits, and weakened coverage are forbidden unless the task's `done_when` is explicitly changed.

This routing is **additive, not a replacement** (G7): the existing impl-agent path remains the path for all non-behavioral work. Specifically —

- `[behavioral:new]`, `[behavioral:update]`, and unguarded legacy bare `[behavioral]` bullets -> `/tdd` only when `tdd_requested=true`; otherwise normal impl-agent plus a scoped behavioral test gate.
- `[behavioral:preserve]` bullets -> impl-agent plus green gate.
- Non-behavioral bullets (`[static]`, `[manual]`, `[recon]`, `[hygiene]`, `[governance]`, and any untagged impl/verification/docs subtask) -> the per-mode gate routing table below (untagged impl/verification/docs subtasks stay on the impl-agent classification above, unchanged).
- A task never invokes `/tdd` without explicit user opt-in. A task with **zero** new/update behavioral bullets cannot invoke `/tdd` even when requested; it follows the existing impl-agent / batched-impl-agent flow plus any preserve green gates exactly as before.
- **Escort mode is preserved unchanged for simple tasks** (or-750): genuinely simple work that does not warrant the full pipeline still uses Step 0 ESCORT and the lone impl-agent. `/tdd` is engaged only when behavioral bullets are present, not as a blanket replacement for direct implementation.

Because this is a new routing branch beside the existing one (no impl-agent routing line is deleted), the hard-cutover citation does not apply.

**Legacy preservation guard.** Bare `[behavioral]` is legacy syntax and normally means `[behavioral:new]`. Before invoking `/tdd` for a bare `[behavioral]` block, scan the parent title, description, primary brief, and `done_when` for preservation/refactor signals. If any signal hits, downgrade the bare behavioral block to the `[behavioral:preserve]` path and log a one-line routing note: `routing: behavioral->green-gate (refactor/preserve detected: <signal>)`.

Signals include:

- Title or description contains `split`, `extract`, `refactor`, `move`, `rename`, `decompose`, `behavior-preserving`, `file-size`, or `file-reduction`.
- A `done_when` bullet contains `no assertion added`, `no assertion removed`, `no assertion weakened`, `no test reworded`, `byte-identical`, `pure move`, `deleted (no shim)`, `unchanged hash`, or `multiset preserved`.
- The intended diff is test-file to test-file relocation/splitting and the task demands matching test count, assertion inventory, or unchanged coverage.

When the guard fires, do not invoke `/tdd`. Route to impl-agent with an explicit green gate: run the existing scoped test command(s), confirm the count/inventory/assertion-preservation checks, and close with the routing note plus gate evidence. Green tests prove the suite passes, not that behavior is unchanged (a weakened-but-passing assertion stays green), so for a preservation contract include an artifact-matched preservation check (for a test-file move, a body/assertion-level comparison such as a normalized body-hash multiset) even when the `done_when` does not explicitly request one.

#### Default behavioral implementation branch

When `tdd_requested=false`, route new/update behavioral bullets to a single impl-agent (or the normal batched impl-agent when they share an edit surface). Require the agent to add or update appropriate behavioral tests and run the narrowest scoped test command, but do not require a recorded red failure, separate red/green agents, one commit per behavior, a refactor agent, or a TDD risk-review. Record the implementation summary, test files, commands, and results in the close note. This is the default path.

#### `/tdd` opt-in dispatch branch (concrete handoff)

When `tdd_requested=true` and the parent `done_when` carries `[behavioral:new]`, `[behavioral:update]`, or unguarded legacy bare `[behavioral]` bullets, `/tdd` **replaces the impl-agent spawn for that behavioral slice** in the Step 3 queue loop. It runs **once per parent**, consuming the whole new/update behavioral block (not once per decomposed subtask). The dispatch procedure:

1. **Extract the TDD behavioral block.** Collect every `[behavioral:new]`, `[behavioral:update]`, and unguarded legacy bare `[behavioral]` bullet from the parent's `done_when` into one behavior list. This is `/tdd`'s acceptance contract.
2. **Invoke `/tdd <parent-id>`** with that behavior list plus the primary-attachment context (the brief; already loaded into `project_context` via Step 2b-5b). One invocation per parent consumes all behavioral bullets; `/tdd` internally loops red/green/refactor once per bullet.
3. **Treat `/tdd`'s completion summary as the implementation artifact** for the behavioral slice (the same role an impl-agent's `impl-report.json` plays). Its summary lists behavioral bullets covered, commits created, and verification commands run.
4. **Close the corresponding behavioral implementation subtask(s)** per Step 3d's artifact/close-note expectations: if `bloon decompose` produced subtasks that map to the behavioral bullets, close those contiguous subtasks in a single multi-ID `bloon done` call with `/tdd`'s summary as the note. If no clean mapping exists (decompose did not split the behavioral block into discrete subtasks), create and close one synthetic subtask `bloon add "TDD behavioral implementation" -p <project> --parent <parent-id>` then `bloon done <synthetic-id> --note "Implemented via /tdd. <summary>. Commits: <hashes>."`.
5. **Continue with non-behavioral gates.** After `/tdd` returns, resume the Step 3 queue loop for the remaining non-behavioral subtasks, routing each by the gate table below.

If `bloon decompose` rewrites or strips behavioral tags from the subtask titles, re-read the **parent** `done_when` (not the subtask titles) as the authoritative tag source — the parent's tagged bullets are the contract; the decomposed subtasks are execution scaffolding.

**Idempotency on resume.** Before invoking `/tdd`, check whether the behavioral slice is already done: if the synthetic "TDD behavioral implementation" subtask, or the mapped behavioral subtasks, are already closed, do NOT re-run `/tdd`. A resumed `/execute` skips straight to the non-behavioral gates. `/tdd` runs once per parent per run, never twice.

**Availability fallback (when explicitly requested `/tdd` is not installed).** `/tdd` is not present in every environment. If `tdd_requested=true`, confirm it resolves (a `tdd` skill / `.claude/skills/tdd*`); if it does not, preserve the user's requested test-first discipline by routing the behavioral block to a single impl-agent with an explicit TDD instruction: author the failing test(s) first, confirm they fail for the right reason (record the red evidence), then implement, then confirm green. When `tdd_requested=false`, do not perform this availability check or fallback.

#### Behavior-preserving green-gate branch

When the parent `done_when` carries `[behavioral:preserve]` bullets, or the legacy preservation guard downgrades bare `[behavioral]` bullets, keep the implementation on the impl-agent path and attach a green gate:

1. **Extract the preserve block.** Collect every `[behavioral:preserve]` bullet plus any downgraded legacy bare `[behavioral]` bullet.
2. **Dispatch impl-agent with preservation constraints.** Include the preserve block, the detected routing signal if applicable, and the explicit rule: do not add tests, remove tests, weaken assertions, or rewrite assertions unless the task already says to update behavior.
3. **Run the green gate.** Execute the existing scoped test command(s) named by the task or discovered from the affected tests. "Scoped" means an **explicit file list** (the affected tests plus named adjacent files covering the change), recorded with file names and counts — a workspace's bare test script counts as full-suite regardless of workspace scoping and belongs to CI, never a local gate. Also run any requested inventory checks: matching test count, matching describe/test-name list, assertion multiset preservation, deleted-original/no-shim check, or unchanged hash checks.
4. **Close preserve subtasks with evidence.** Record the routing note, implementation summary, scoped command(s), and preservation checks in the `bloon done` note. If no clean subtask mapping exists, create and close one synthetic subtask named `Behavior-preserving implementation`.

#### Non-behavioral gate routing table

Non-behavioral bullets must be **verified at their own gate**, not silently dropped to impl-agent. Route each tagged non-behavioral bullet as follows and record the gate output on the closing subtask note:

| Tag | Gate action |
|-----|-------------|
| `[static]` | Run the explicit grep / lint / type / knip command over the diff and record the command output. |
| `[manual]` | Produce and run an interactive QA script that **drives the actual running route and asserts the observable transition** (DOM/URL/state change), not just a screenshot; capture screenshots and an LLM-inspection summary. |
| `[recon]` | Verify the brief / decision artifact exists and contains the recorded finding. |
| `[hygiene]` | Run naming / private-path / leak scans over the changed artifacts and record the result. |
| `[governance]` | Verify the closure note, evidence, follow-up task, or deferral marker exists and is linked. |

Untagged impl/verification/docs subtasks (legacy `done_when` with no verification-mode tags) stay on the existing impl-agent classification unchanged.

**Live behavioral probe (recommended for UI behavior).** Unit tests (from `/tdd` or the impl-agent) prove the contract in isolation, but for behavioral UI bullets the single highest-signal verification is **driving the running app and asserting the real observable**. When a dev server is available, after the behavioral slice is green, drive the actual route (headless browser over the running server) and assert the concrete transition the bullet promises — e.g. focus the control and assert the menu opens, type and assert the list filters, select and assert the URL/state persists. This routinely catches two classes of problem unit tests and blind audits miss: (a) behavior that is *data-dependent* (works only with a populated fixture/seed — see the Choose/Recon data-dependence check in `/super-execute`), and (b) wiring that passes a mocked test but is inert against the real render path. Record the probe command and observed result on the closing subtask note. Treat a failed probe as a blocker even when unit tests are green.

### Step 2b: LOAD PROJECT CONTEXT

Before starting the execution loop, gather project-specific rules and skills so subagents operate with the same constraints and conventions as the parent session. This step scans the project's `.claude/` directory (relative to CWD, not `~/.claude/`) and loads relevant content for injection into all subagent prompts.

**2b-1. Extract task keywords**

Collect all text from the parent task's `title`, `description`, and `done_when` fields. Lowercase the combined text and split into individual words. These are the task keywords used for domain matching.

**2b-2. Match keywords against domain map**

Compare task keywords against the following domain keyword map. A domain is "matched" if ANY of its keywords appear as a substring in any task keyword (e.g., domain keyword "build" matches task word "builds" or "rebuild").

| Domain | Keywords |
|--------|----------|
| testing | test, spec, coverage, assertion, vitest, jest, mock, fixture, unit |
| e2e | e2e, playwright, smoke, browser, end-to-end, cypress |
| frontend | component, ui, layout, style, css, tailwind, react, vue, page, render |
| backend | api, router, endpoint, trpc, procedure, middleware, server, handler |
| database | migration, schema, prisma, model, seed, drizzle, sql, postgres |
| infra | ci, docker, deploy, build, config, workflow, pipeline, github-actions |
| cli | cli, command, flag, argument, parser, click, argparse |
| docs | docs, documentation, readme, guide, manual, wiki, changelog, sync, library |
| scripting | script, bash, shell, zsh, utility, utils, automation, cron, setup |
| platform | sandbox, linux, macos, windows, entitlement, codesign, notarize, platform, arch, arm64 |

Multiple domains can match simultaneously. A task about "test the API endpoint" matches both `testing` and `backend`.

**2b-3. Scan project directories**

List files in the project's `.claude/rules/` and `.claude/skills/` directories (relative to CWD):

- Rules: list all `.md` files in `.claude/rules/`
- Skills: list all `.md` files directly in `.claude/skills/` (flat skill files like `my-skill.md`) AND all `SKILL.md` files in `.claude/skills/*/` (subdirectory skills like `my-skill/SKILL.md`)

If neither directory exists, skip the rest of Step 2b (no project context to load).

**2b-4. Match files to domains**

For each file found in 2b-3, check whether any keyword from the matched domains appears in the **match name** (case-insensitive):

- For rule files (`.claude/rules/*.md`): the match name is the **filename** (e.g., `test-quality.md`)
- For flat skill files (`.claude/skills/my-skill.md`): the match name is the **filename** (e.g., `appstore-sandbox-constraints.md`)
- For subdirectory skill files (`.claude/skills/*/SKILL.md`): the match name is the **skill directory name** (the `*` part, e.g., `docs-library-management`), NOT the literal filename `SKILL.md`

Examples:

- If `testing` domain matched, a rule named `test-quality.md` matches because "test" appears in the filename
- If `frontend` domain matched, a skill directory named `react-conventions` matches because "react" appears in the directory name
- A rule named `architecture.md` does not match the `testing` domain because none of the testing keywords appear in that filename

Additionally, always-load rules: read the first 5 lines of each rule file. If the YAML frontmatter contains `alwaysApply: true`, load that file regardless of domain match.

**2b-4b. Direct keyword fallback**

After domain-based matching, also perform a direct substring match: for each task keyword that is 4+ characters long, check if it appears as a substring in any rule filename or skill directory name (case-insensitive). Load any files that match. This catches cases where task keywords directly name relevant files but the domain keyword map has no matching domain.

For example, a task with keyword "docs-library" directly matches a skill directory named "docs-library-management" even if no domain matched.

No hardcoded filenames. Matching is purely keyword-based: domain keywords against match names, plus direct task keywords against match names as fallback.

**2b-5b. Load bloon task context**

Before reading matched rules/skills, load the parent bloon task's description, substantive comments, and text-like attachments. This is the one skill-level place where bloon task enrichment surfaces into every subagent prompt — it eliminates the starter-prompt workaround of telling the next agent to "read the attachments before starting."

Pick the budget dynamically, then dump:

```
# 1. Ask the look-ahead helper which budget this task warrants.
bloon attachment recommend-budget <parent-task-id> --json

# 2. Pass that budget into the dump.
bloon attachment dump <parent-task-id> --budget <bytes>
```

`<parent-task-id>` is the active parent task being executed (the task passed to `/execute`). Parse the JSON from `recommend-budget` and use its `budget` field as `<bytes>` for the dump.

The recommendation policy (priority order):

1. **Config override:** If `project-config.yaml` defines `task.execute.context_budget` as a positive int, the helper returns that value.
2. **Primary attachment present:** A single attachment tagged `--label primary` elevates the budget to **32768** (32KB) so the canonical brief survives.
3. **Multiple text attachments:** Two or more text-like attachments (`.md`, `.txt`, `.yaml`, etc., minus binaries) also elevate to **32768** (32KB).
4. **Otherwise:** The baseline **12288** (12KB) — same as Bloon's conservative dump default.

This is a `/execute`-side workflow decision; Bloon's `attachment dump` CLI default stays at 12288 so non-`/execute` callers (humans, ad-hoc scripts) keep small, predictable output. If `recommend-budget` is unavailable in an older Bloon install, fall back to invoking `attachment dump` without `--budget` (it will use Bloon's 12KB default) — do not abort dispatch.

The helper's stdout is a self-contained markdown document with these sections in order: Description, Done when, Comments (newest-first, body ≥100 chars, max 5), Attachments (text-like extensions only; primary-labeled attachment first when exactly one exists, otherwise newest-first by `added_at`), and a terminating `### Bloon context manifest` listing every loaded/skipped/truncated item with byte counts. Binary attachments (PDF, images, archives) are excluded from the text sections but listed in the manifest so the subagent can request them via Read if needed.

Prepend the helper's stdout to `project_context` under a top-level `## Bloon task context (auto-loaded)` header. Do NOT strip or summarize the manifest — it is the deterministic surface the subagent uses to judge whether to request skipped content.

If the helper exits non-zero, emit a stub `## Bloon task context (auto-loaded)\n\n### Bloon context manifest\n- error: <stderr>` block and continue to matched rules/skills; do not abort dispatch.

**Integration with Step 0 ESCORT (landed separately via bl-375 Tier 2).** Escort-mode drafting for captured/research-phase tasks MUST also consume 2b-5b output so enriching context is available to all task phases, not just defined-phase execution.

**2b-5. Read matched files and build project context**

Read the content of each matched file. Assemble into a single `project_context` string formatted as:

```
## Project Context (auto-loaded by /execute)

### Rules
<filename>:
<content>
---
<filename>:
<content>

### Skills
<skill-name>:
<content>
```

If no files matched, set `project_context` to empty (do not inject an empty section).

**2b-6. Token budget check**

If the combined project context exceeds approximately 4000 tokens (~16KB of text), truncate to the most relevant matches using this priority order:

1. Always-load rules (highest priority)
2. Domain-matched rules
3. Domain-matched skills (lowest priority)

Within each tier, prefer files whose filenames contain keywords from more matched domains.

Store the final `project_context` string for use in Step 3.

### Step 3: EXECUTION LOOP

For each subtask, in queue order:

**3a. Get next subtask for this parent**

Use `bloon queue list --json` and select the first item where `parent_id == <parent-id>` and status is open and not blocked. Do not use `bloon queue next` directly, as it may return unrelated queued work.

If no eligible subtask is found in the queue, fall back to `bloon subtasks <parent-id> --json` and pick the first open, unblocked subtask in creation order. If neither source has eligible work, proceed to POST-EXECUTION.

Only execute subtasks belonging to the parent epic. Never execute unrelated queued work during an `/execute` run.

**3b. Load context**

Gather inputs for the agent:
- The subtask itself: `bloon show <subtask-id> --json`
- The parent task context: title, done_when, project
- Predecessor artifacts: read completion notes from done subtasks to find `/tmp/<id>-*.ext` paths. Verify the files still exist before passing to agents.
- For impl subtasks after a design subtask: pass the design-spec artifact path
- For impl subtasks after a research subtask: pass the research artifact path
- Bloon-loaded parent task context (description, substantive comments, text-like attachments) is already injected into `project_context` via Step 2b-5b; no additional action is needed here. Step 3b still matters for artifact paths and predecessor outputs that live on disk.

**3c. Execute subtask**

Before executing, mark the subtask in progress:
```
bloon edit <subtask-id> --status in_progress
```

Check the classification from Step 2. If the subtask is classified as **main thread**, go to **3c-review** below. Otherwise, continue with **3c-agent**.

**3c-agent. Spawn agent**

Use the Task tool to spawn the appropriate agent. The prompt should include (in this order):
- Project context (rules and skills): if `project_context` from Step 2b is non-empty, include it BEFORE the task-specific content. This ensures the agent treats project rules as constraints that govern its work. Place the full `project_context` string as-is at the top of the prompt.
- The subtask description and success criteria
- The parent task's done_when for overall context
- Paths to predecessor artifacts (research.json, design-spec.md, etc.)
- The project's codebase location (use `bloon project list --json` to get the registered path, or use cwd)

Agent file references are in `skills/execute/agents/`. Each agent has specific output format requirements documented in its .md file.

**Agent spawn parameters:**

| Agent | subagent_type | model |
|-------|--------------|-------|
| research-agent | research-agent | sonnet |
| design-agent | design-agent | opus |
| impl-agent | impl-agent | opus |
| audit-agent | audit-agent | sonnet |

**3c-review. Execute review in main thread**

This step reviews the branch before merge. Where this document says "`/review-prep` + `/review-loop`" below, it means the **integrated review**, which only applies when those skills are installed. They are optional integrations and are not bundled with bloon.

**Pick the mode first.** Check whether both `/review-prep` and `/review-loop` appear in your available skills list.

- **Both installed: integrated review.** Follow the procedure below as written. It runs directly in the main conversation and MUST NOT be delegated to a subagent, because `/review-loop` needs browser automation (Playwright) and iterative feedback implementation.
- **Either missing: built-in review.** Run this instead, and treat every later reference to the review loop as meaning this:
  1. Capture `CHANGESET_LINES` as in procedure step 1, so the large-changeset rule still applies.
  2. If `/code-review` is available, run it on the branch diff against the base. Otherwise dispatch a fresh subagent (no implementation history) with only the diff (`git diff $(git merge-base origin/main HEAD)..HEAD`), the parent task's `done_when`, and this checklist: correctness against each `done_when` bullet; edge cases and error paths; tests that would fail without the change; leftover debug code, secrets and unrelated edits; docs or `--help` text that no longer match; security-sensitive paths.
  3. Have the reviewer label each finding P0, P1, P2 or P3. Fix every P0 and P1, rerun the tests, and re-review until no P0/P1 remains. Fixing P2/P3 is optional; note what you deferred.
  4. Close the subtask with `bloon done <subtask-id> --note "Built-in review: N rounds, no remaining P0/P1. Deferred: <list or none>"`. The "interrupt to skip" rule below still applies.
  The built-in review has no ChatGPT round, so the round-2 second pass for large changesets becomes a second fresh-subagent pass.

The rest of this step describes the integrated review.

Large changesets (default: > 1500 added + deleted lines vs the base branch) run the review twice — first in the current flow, then a second fresh-conversation pass with a carry-forward exclusion list from round 1. This catches correctness bugs that a single reviewer anchored to their own prior framing tends to miss. Round 2 is an additive quality signal, not a gate — round 1's ship status governs merge eligibility.

> [!IMPORTANT]
> In integrated mode, run both `/review-prep` and `/review-loop` to their own termination. Mark the subtask done only after the loop terminates on an approval signal. A `block` or `request-changes` verdict on iter-01 requires iter-02: implement the blockers, submit iter-02 to the same conversation, and terminate on iter-02's approval.

**Default behavior: auto-run, interrupt-to-skip. Do NOT prompt the user with an AskUserQuestion asking which review approach to take. The default is the full `/review-prep --loop-mode` + `/review-loop branch` flow.** Before submitting iter-01, print a single user-visible line announcing the imminent submission and the size of the changeset, e.g. `Running /review-loop on bl-XXX (N lines, M commits). Interrupt with "skip review" if you want to bypass it.` That announcement IS the interrupt window — the user can opt out by saying any of: `skip review`, `no review`, `don't review`, `skip the loop`, or by canceling the next tool call. If the user interrupts before submission, close the review subtask with note `bloon done <subtask-id> --note "Review skipped by user (CHANGESET_LINES=<N>). Manual review recommended."` and continue to POST-EXECUTION.

For `CHANGESET_LINES > 125` the auto-run path is non-negotiable except via the explicit interrupt above. For `CHANGESET_LINES <= 125` the same default applies, but the announcement may include the size hint (`small changeset, interrupt with "skip review" to skip`) so the user knows skipping is a reasonable choice.

Procedure:

1. **Capture changeset size (before round 1).** Measure the incoming branch size vs the base branch. Do this ONCE, before `/review-prep` runs, so round 1's fixes don't move the goalpost.
   ```bash
   BASE="$(git config --get init.defaultBranch 2>/dev/null || echo main)"
   # Prefer the project's canonical landing branch if project-config.yaml defines one.
   if command -v bloon >/dev/null 2>&1; then
     CANONICAL=$(bloon project show --json 2>/dev/null \
       | python3 -c "import json,sys; d=json.load(sys.stdin); print((d.get('worktrees') or {}).get('canonical_branch') or '')" 2>/dev/null)
     [ -n "$CANONICAL" ] && BASE="$CANONICAL"
   fi
   # Fetch is optional — stale counts are still indicative.
   git fetch origin "$BASE" --quiet 2>/dev/null || true
   if git rev-parse --verify "origin/$BASE" >/dev/null 2>&1; then
     CHANGESET_LINES=$(git diff --numstat "origin/${BASE}..HEAD" 2>/dev/null \
       | awk '{added+=$1; removed+=$2} END {print (added+removed)+0}')
   else
     # Fallback: treat as below threshold; round 2 will not fire.
     CHANGESET_LINES=0
   fi
   ```
   Store `CHANGESET_LINES` for use in step 4.

2. **Read the large-changeset threshold.** From the repo-root `project-config.yaml`, read `task.review.large_changeset_threshold_lines`. Default when unset: **1500**. A value of **0** disables the second-pass branch entirely (opt-out). Negative or non-integer values fall back to the default.
   ```bash
   THRESHOLD=$(python3 -c "
   import yaml, sys
   from pathlib import Path
   for p in [Path.cwd(), *Path.cwd().parents]:
       f = p / 'project-config.yaml'
       if f.exists():
           data = yaml.safe_load(f.read_text()) or {}
           v = ((data.get('task') or {}).get('review') or {}).get('large_changeset_threshold_lines')
           if isinstance(v, int) and v >= 0:
               print(v); sys.exit()
           break
   print(1500)
   " 2>/dev/null || echo 1500)
   ```
   Bloon's typed accessor `config.get_large_changeset_threshold()` returns the same value for scripts that prefer a library call over inline YAML.

3. **Run round 1 — `/review-prep` + `/review-loop`.**
   ```
   /review-prep --loop-mode
   /review-loop branch
   ```
   `/review-prep --loop-mode` produces `/tmp/review-loop-<slug>/iter-01-request.md`. `/review-loop branch` submits to ChatGPT and iterates up to 4 rounds.

4. **If round 1 ships, decide whether to run round 2.** Round 2 fires when all of these are true:
   - Round 1 reported a ship signal (reviewer approved)
   - `THRESHOLD > 0`
   - `CHANGESET_LINES > THRESHOLD`

   If any condition is false, skip to step 6.

5. **Run round 2 — fresh conversation, carry-forward exclusion list.**
   1. Read `/tmp/review-loop-<slug>/iter-NN-decisions.md` (the latest decisions file from round 1). Extract rows whose "Address Now?" column contains "No - defer" or "defer".
   2. Regenerate the round-2 request via `/review-prep --loop-mode`, then rewrite its intent section to append an "Out-of-scope reminder (from round 1)" section listing each deferred row as `<issue title>: <rationale>`. If round 1 deferred nothing, the section is omitted (empty carry-forward is a valid state).
   3. Invoke round 2 with a distinct artifact directory:
      ```
      /review-loop branch --slug-suffix round2
      ```
      The `--slug-suffix` argument causes `/review-loop` to write into `/tmp/review-loop-<slug>-round2/` instead of clobbering round 1's directory. Round 2's iter-01 submission omits `--conversation-url` (the `/review-loop` default for first iterations), which makes it genuinely a fresh ChatGPT conversation.

6. **Handle failures.**
   - **Round 1 failure** (3 retries exhausted): leave the subtask open, log `bloon comment <subtask-id> "SKIPPED: round 1 review-loop failed after 3 retries (<reason>). Manual review recommended."`, `say "Review loop failed. Proceeding with warning."`, and continue. Round 1 failure is the gate — do not attempt round 2.
   - **Round 2 failure** (3 retries exhausted): do NOT leave the subtask open. Round 2 is non-blocking. Close the subtask with a failure-note that records the round-1 success:
     ```
     bloon done <subtask-id> --note "Round 1: N iterations, approved. Round 2 (large changeset, <CHANGESET_LINES> lines > <THRESHOLD>): failed after 3 retries (<reason>). Manual round 2 recommended. Artifacts: /tmp/review-loop-<slug>/"
     ```
     Notify: `say "Round 2 review failed. Round 1 approved; proceeding."`

7. **On success, record close-note.**
   - **Round 2 ran and shipped:**
     ```
     bloon done <subtask-id> --note "Round 1: N iterations, approved. Round 2 (large changeset, <CHANGESET_LINES> lines > <THRESHOLD>): M iterations, approved. Artifacts: /tmp/review-loop-<slug>/, /tmp/review-loop-<slug>-round2/"
     ```
   - **Round 2 did NOT run** (threshold not crossed, threshold=0, or `CHANGESET_LINES` measurement failed):
     ```
     bloon done <subtask-id> --note "Review loop: N iterations, approved. Artifacts: /tmp/review-loop-<slug>/"
     ```
   Notify: `say "Review loop complete"`.

**3d. Process result**

When the agent returns (for 3c-agent) or the review completes (for 3c-review):
1. Read the artifact it produced (path returned in agent output)
2. **MANDATORY: inspect git state in the affected repo before closing the subtask.**
   - Run `git status --short` in the repo that contains the changed files
   - If the subtask produced tracked file changes, create an atomic commit for that subtask before marking it done
   - If the work spans more than one logical slice, split it into multiple atomic commits before marking it done
   - Follow the active repo's branching policy automatically:
     - parent/tooling repo work: commit on the current worktree branch
     - nested product repo work: use a proper feature branch from the repo's landing branch
3. Mark the subtask(s) done. For a single-subtask spawn: `bloon done <subtask-id> --note "Artifact: /tmp/<subtask-id>-<type>.<ext>. Summary: <brief>. Commits: <hashes or none>"`. For a **batched impl-agent** that closed multiple contiguous acceptance-criterion subtasks in one atomic commit (Step 2's batched pattern), close them all in a single multi-ID call: `bloon done bl-a bl-b bl-c --note "Artifact: /tmp/bl-a-impl-report.json. Summary: <brief>. Commits: <hashes>"`. This is the canonical close shape for batched work — do NOT loop one `bloon done` per subtask.
4. Notify: `say "<type> complete for <subtask title>"`
5. Loop back to 3a for next subtask

**3e. Handle agent failure**

If an agent returns blocked or failed:
1. Record the issue: `bloon comment <subtask-id> "Agent failed: <reason>"`
2. If retryable: spawn a NEW agent (never resume) with failure context
3. If blocked on external dependency: pause and ask user for guidance
4. After 2 failed attempts on same subtask: pause and present the issue to user

### Step 4: POST-EXECUTION

After all subtasks from done_when are complete:

**4 pre-audit. Project-level pre-review hook.**

Before running the synthetic audit (4a), if the repo-root `project-config.yaml` defines `hooks.pre_review`, invoke it with the parent task id as the sole argument. This hook is intended for project-level rule-vs-diff verification — e.g. scoring the branch diff against the project's loaded rule files before any audit or external-reviewer round, so the project owns rule enforcement rather than delegating it to `/review-loop`.

Exit-code semantics:

- **0 = PASS:** continue to 4a (audit) normally. Any stdout the hook emits is informational; surface it briefly to the user but do not gate on it.
- **1 = BLOCK:** treat as a hard failure unrelated to fixable findings (e.g., missing dependency, malformed diff, infrastructure problem). Print the hook's stdout and stderr to the user, leave the parent task open, and stop. The next `/execute` resume picks up here.
- **2 = FIX REQUESTED:** the hook found in-scope violations and produced a fix list on stdout. Treat the stdout as input for a fresh impl-agent spawn whose subtask is "Address pre-review findings: <one-line summary>". After the impl-agent completes its commit, re-run the hook. Cap retries at **2 iterations**; if findings persist after the cap, surface the third-iteration findings to the user and ask whether to proceed to audit anyway, file follow-up tasks for the unresolved findings, or stop.

If `hooks.pre_review` is unset or the file is missing, treat as a no-op and continue to 4a.

The hook script owns its own output format. Recommended shape: stdout starts with either the literal token `PASS` or a list of findings prefixed with `[blocking]` (gates exit 2) or `[advisory]` (informational, exits 0). The orchestrator should NOT try to parse the hook's reasoning — it just dispatches based on exit code and feeds stdout to the next agent when exit is 2.

This hook is distinct from `hooks.pre_execute` in two ways: (a) it fires post-implementation, when a real diff exists, rather than pre-decomposition; (b) it has a third "fix requested" exit code that loops back to impl-agent, while `pre_execute` only has block / proceed.

**4a. Synthetic audit**

**Run automatically. Do NOT pause to ask the user before running the audit.** Audit is a non-blocking blind review — it produces a verdict; the merge gate (4c) is where user input is required, not here. Going straight from "all subtasks done" into the audit is the expected behavior.

Add an audit subtask: `bloon add "Audit implementation" -p <project> --parent <parent-id> --priority 1`

**Audit has its own input assembly. Do NOT reuse Step 3b's generic context gathering.**

Allowed inputs for audit-agent (exhaustive list):
- The design-spec artifact (if one was produced by a design subtask)
- The parent task's done_when criteria (as the "spec" if no formal design-spec)
- The git diff of all changes: `git diff "$(git merge-base origin/main HEAD)"..HEAD` (requires clean working tree; if `origin/main` doesn't exist, use `main` as fallback)
- Test results: run the project's test command and capture output

**Never pass to audit-agent:** impl-report.json files, bloon checkpoints, bloon comments, completion notes, project_context from Step 2b, or any implementation agent reasoning. This enforces blind review. (Project context is intentionally omitted from audit-agent prompts to preserve blind review.)

**4b. Handle audit result**

If PASS:
- Run pre-push checks if the project has them (check project-config.yaml or AGENTS.md for lint/test commands)
- Mark audit subtask done
- Proceed to **4c. Merge gate** (do NOT mark parent done yet)

If FAIL:
- Present audit findings to user
- Ask: "The audit found N issues. Fix them and re-audit, or mark complete anyway?"
- If fix: create new subtasks for each critical issue, add to queue, return to EXECUTION LOOP
- If proceed: mark audit done with note, proceed to **4c** with caveat

**4c. Merge gate**

The task is not done until the code is in main. This step is biased toward merging: merge is the default, review is the opt-in.

1. **Show merge state:**
   ```bash
   git log --oneline "$(git merge-base origin/main HEAD)"..HEAD
   git diff --stat "$(git merge-base origin/main HEAD)"..HEAD
   ```
   Present: branch name, commit count, diff stat summary.

2. **Dry-run merge check:**
   ```bash
   git merge-tree "$(git merge-base origin/main HEAD)" origin/main HEAD
   ```
   If conflicts detected, warn the user and ask for guidance before proceeding.

3. **Measure changeset and prompt:**

   ```bash
   # Count insertion lines for size assessment
   INSERTIONS=$(git diff --stat "$(git merge-base origin/main HEAD)"..HEAD | tail -1 | grep -oE '[0-9]+ insertion' | grep -oE '[0-9]+')
   ```

   **If insertions > 550 AND this is the first review round:** Strongly recommend a second review pass (`/review-prep` + `/review-loop` if installed, otherwise another built-in review) before merging. Large changesets benefit from fresh-eyes review - the first round catches structural issues, the second catches edge cases that only emerge after the first round's fixes.

   > "Audit passed. **This is a large changeset (+X insertions).** Strongly recommend running a second /review-prep /review-loop before merging. Merge `<branch>` to main (N commits, +X/-Y lines), or run another review round first?"

   **If insertions <= 550 OR this is already the second+ review round:**

   > "Audit passed. Merging `<branch>` to main (N commits, +X/-Y lines). Or run another round of /review-prep /review-loop first?"

   Default is merge. The user must actively choose review.

4. **If merge (default):**
   ```bash
   git checkout <landing-branch>
   git pull origin main --no-rebase --no-edit
   git merge --no-ff <feature-branch> -m "Merge <branch>: <parent task title>"
   git push origin <landing-branch>:main
   git branch -d <feature-branch>
   ```

   **Paired repos:** Check `project-config.yaml` for a `paired_repo` field. If present, repeat the merge sequence in the paired repo's matching worktree. Always use the same worktree number (e.g., if in `example-app-wb3`, use `example-app-cloud-wb3`).

   After merge:
   - `bloon done <parent-id> --note "All criteria met. Audit passed. Merged to main (<commit-hash>)."`
   - `bloon comment <parent-id> "Branch <branch> merged to main and pushed. Branch deleted."`
   - Notify: `say "Task complete. Merged to main."`

5. **If review:**
   - Run the review as chosen in 3c-review: `/review-prep --loop-mode` then `/review-loop branch` when both are installed, otherwise the built-in review
   - After review completes, loop back to step 3 of this gate (re-prompt for merge)

6. **If merge is blocked** (conflicts, CODEOWNERS team review pending, CI red on a required check), leave the parent task open and record the blocker in a comment. The next `/execute` run on this parent will resume at step 4c when the gate clears.

## Artifact Naming Convention

All artifacts go to `/tmp/` with the task ID prefix for auto-attachment by the artifact watcher daemon.

```
/tmp/<subtask-id>-research.json        # Research agent output
/tmp/<subtask-id>-design-spec.md       # Design agent output
/tmp/<subtask-id>-impl-report.json     # Implementation agent report
/tmp/<parent-id>-audit.md              # Audit agent output (attaches to parent)
```

The artifact watcher daemon automatically attaches files from `/tmp/` that contain a bloon task ID in their filename. However, the daemon runs on a 5-minute cadence, so for critical artifacts (design-spec, audit), attach immediately after creation:

```
bloon attachment add <design-subtask-id> /tmp/<design-subtask-id>-design-spec.md
bloon attachment add <parent-id> /tmp/<parent-id>-audit.md
```

Note: the audit artifact attaches to the **parent task** (not the audit subtask) since it's the parent's overall audit report. This matches the naming convention (`/tmp/<parent-id>-audit.md`).

Duplicate attachment is safe (bloon deduplicates by content hash). This ensures the artifact survives `/tmp/` cleanup even if the daemon hasn't swept yet.

**Artifact discovery on resume:** When resuming an in-progress task, read the `--note` on each completed subtask. The note contains the artifact path. Verify the file exists before passing to subsequent agents. If the file is missing, recover via `bloon attachment list <subtask-id> --json` and `bloon attachment export <hash> /tmp/<filename>` to restore it.

## Error Recovery

### Resume

The bloon task tree IS the state. An interrupted `/execute` resumes cleanly because:

1. Parent task still has subtasks with accurate status
2. Completed subtasks have notes with artifact paths
3. Queue position persists across sessions
4. Git commits persist on the branch
5. Artifacts persist in `/tmp/` (until system restart)

**Resume flow:**
- `/start` detects the focused task or queue position
- User says `/execute` (or AI recognizes the task needs it)
- Entry algorithm routes to "in_progress" (some done, some open)
- Orchestrator reads completion notes from done subtasks to recover artifact paths
- Spawns NEW agent for the current subtask with accumulated artifacts
- Continues from where it left off

**Review and merge are the last gates.** When resuming, check:
1. The review subtask (title starts with "Review:"). If open, prioritize it.
2. Whether all subtasks (including audit) are done but the parent is still open. This means the merge gate (4c) was not reached. Complete the merge before doing anything else.

If a user interrupts `/execute`, record the current repo state before stopping:
- affected repo path(s)
- active branch name(s)
- committed vs uncommitted status from `git status --short`
- whether parent repo `/sync-parent`, nested-repo push, review, or merge is still pending

### Agent Failure

**Never resume agents. Always spawn new ones.**

If a spawned agent fails:
1. Read any artifacts it produced before failing
2. Record in a comment: `bloon comment <subtask-id> "Agent attempt failed: <reason>"`
3. Spawn a NEW agent with the failure context added to the prompt
4. If 2 consecutive failures: pause and ask user

### Missing Artifacts

If `/tmp/` files are cleaned up (system restart):
1. Check bloon attachments: `bloon attachment list <subtask-id> --json` to find the hash
2. Export to restore: `bloon attachment export <hash> /tmp/<subtask-id>-<type>.<ext>`
3. If no attachment exists (daemon didn't sweep before cleanup): reconstruct from git commits (code changes are there) and bloon comments (summaries are there)
4. For research/design artifacts with no attachment: re-run the producing agent

## Scope Change

If during execution the AI discovers the done_when criteria are incomplete or wrong:

1. Pause execution
2. Present findings: "While implementing, I discovered X. The done_when should also include Y."
3. Wait for user approval
4. If approved: `bloon edit <parent-id> --done-when "<updated criteria>"` (bloon prints a decompose nudge)
5. Re-plan: `bloon decompose <parent-id> --refresh --json`, update the plan with the same unit keys, then `bloon decompose <parent-id> --units @/tmp/<parent-id>-plan.json --refresh --execute`. Landed units stay on their subtasks; changes to in-progress or done units need the operator's `--confirm`.
6. Re-queue: `bloon queue add --from-subtasks <parent-id>`

The same re-plan applies when a gate unit closes with a decision, when a comment adds a new problem to the task, or when a review rewrites the tree.
7. Resume execution loop

## Notifications

Use `say` for audio notifications at key milestones (macOS only; skip if `say` is not available):
- After research subtask completes: `say "Research complete for <task title>"`
- After design subtask completes: `say "Design spec ready"`
- After all implementation subtasks: `say "Implementation complete. Running audit."`
- After audit passes: `say "Audit passed. Ready to merge."`
- After merge: `say "Task complete. Merged to main."`
- After audit fails: `say "Audit found issues. Review needed."`

## Critical Invariants

1. **Never resume subagents.** If a subagent fails, spawn a new one with filesystem artifacts.
2. **Never accumulate implementation context.** Pass artifacts via `/tmp/` files, not conversation history.
3. **Blind audit.** The audit agent never sees implementation reasoning or progress notes.
4. **Definition gate is either pre-existing (phase ≥ defined) OR runs as Step 0 (escort mode).** Once a done_when exists for this run (pre-existing, silent-committed under HIGH confidence, or user-approved under LOW confidence), do NOT re-validate it. Escort-mode drafts that are rejected or aborted in the LOW-confidence branch do NOT persist: the task stays in `captured` phase and the next `/execute` invocation re-drafts from scratch. This prevents phase-ambiguity bugs from half-written done_when. Silent-commit drafts under HIGH confidence DO persist (that is the whole point of the silent path) and are normal, editable done_when content from that point on.
5. **Subagent output budget.** Expect 5-10 bullet summaries from agents, not full context dumps.
6. **No separate state file.** The bloon task tree is the single source of truth. Never create state.json or workflow directories.
7. **Queue is authoritative.** Use `bloon queue next` for ordering, not subtask creation order.
8. **Run the review subtask.** The review closing subtask must execute to its termination on an approval signal (integrated mode: /review-prep + /review-loop when installed; otherwise the built-in review in 3c-review), or explicitly fail (non-blocking). Marking it done without running the review is a skill violation. A `block` or `request-changes` iter-01 verdict requires iter-02 — see review-loop SKILL.md for the canonical block→fix→iter-02→approve path.
9. **Never mark parent done without merging.** Audit pass is not task completion. The merge gate (4c) must run before `bloon done` on the parent. If merge is blocked (conflicts, CODEOWNERS, CI red), leave the parent open and record the blocker in a comment.
10. **Parent-task context is mandatory.** Any dispatched subagent that relies on parent-task context MUST receive the parent task's description, substantive comments, and text-like attachments (up to the bloon-context budget), along with a deterministic manifest of what was loaded, skipped, or truncated. It is a failure mode to dispatch a research, design, or impl agent against only the done_when bullets when enriching context exists on the parent. Step 2b-5b enforces this; audit-agent is the sole exception (blind-review requirement, invariant 3).

## Integration with /mission

The `/mission` skill (multi-worktree orchestrator) reads task progress from bloon, not from filesystem state:

- Mission queries: `bloon show <task-id> --json` for phase, `bloon subtasks <task-id> --json` for N/M progress
- No `/tmp/workflow-*/` directories to poll
- Worktree assignment is tracked in mission's `current-mission.yaml`, not in bloon

This means `/execute` works transparently with `/mission` - no special integration needed. Mission sees subtask completion progress in real-time via bloon queries.

## Example Walkthrough

Given task bl-100 with done_when:
```
- Research: understand current search implementation and FTS5 capabilities
- Design: specify new index schema and migration plan
- Implement FTS5 index on tags column
- Add migration script
- Tests pass with new index, search under 100ms for 500+ results
```

```
/execute bl-100

1. DECOMPOSE
   bloon decompose bl-100 --json            # coaching packet: items i-..., schema
   write /tmp/bl-100-plan.json              # units: research, design, implementation x2, verification
   bloon decompose bl-100 --units @/tmp/bl-100-plan.json --execute --json
   -> Creates bl-101 through bl-105 (one per unit) plus closing subtasks
   bloon queue add --from-subtasks bl-100

2. CLASSIFY
   bl-101 kind research -> research-agent
   bl-102 kind design -> design-agent
   bl-103 kind implementation -> impl-agent
   bl-104 kind implementation -> impl-agent
   bl-105 kind verification -> impl-agent
   bl-106 "Review: /review-prep..." -> main thread (review-loop)
   bl-107 "Documentation: check..." -> impl-agent

2b. LOAD PROJECT CONTEXT
   Task keywords: "research", "fts5", "index", "schema", "migration", "test", ...
   Matched domains: testing (keyword "test"), database (keywords "schema", "migration")
   Scanned .claude/rules/: test-quality.md (matches "test"), database.md (matches "database")
   Scanned .claude/skills/: (none found)
   -> project_context loaded with 2 rules for injection into all agent prompts

3. EXECUTION LOOP
   bl-101: Spawn research-agent -> /tmp/bl-101-research.json
   say "Research complete"
   bloon done bl-101 --note "Artifact: /tmp/bl-101-research.json"

   bl-102: Spawn design-agent (input: research.json) -> /tmp/bl-102-design-spec.md
   say "Design spec ready"
   bloon done bl-102 --note "Artifact: /tmp/bl-102-design-spec.md"

   bl-103: Spawn impl-agent (input: design-spec.md + research.json) -> commits
   bloon done bl-103 --note "FTS5 index added. Artifact: /tmp/bl-103-impl-report.json"

   bl-104: Spawn impl-agent (input: design-spec.md) -> commits
   bloon done bl-104 --note "Migration script created"

   bl-105: Spawn impl-agent -> commits + test results
   bloon done bl-105 --note "All tests passing, <50ms search time"

   bl-106: Run /review-prep --loop-mode, then /review-loop on the branch
   Implement feedback, re-submit until approved or max iterations
   bloon done bl-106 --note "Review approved after 2 iterations"

   bl-107: Spawn impl-agent to audit docs (ops guides, env vars, API docs)
   Update affected docs, create follow-up issues for gaps
   bloon done bl-107 --note "Updated ops docs, created bl-108 for UI gap"

4. POST-EXECUTION
   bloon add "Audit implementation" -p search --parent bl-100
   Spawn audit-agent (input: design-spec.md + git diff + test output)
   -> /tmp/bl-100-audit.md: PASS

   "Audit passed. Merging bl-100-fts5-tags to main (5 commits, +380/-12). 
    Or run another round of /review-prep /review-loop first?"
   -> User: [enter] (default = merge)

   git checkout main-wb1
   git merge --no-ff bl-100-fts5-tags -m "Merge bl-100-fts5-tags: FTS5 index on tags"
   git push origin main-wb1:main
   git branch -d bl-100-fts5-tags

   bloon done bl-100 --note "All criteria met. Audit passed. Merged to main (a1b2c3d)."
   say "Task complete. Merged to main."
```
