---
name: tech-briefing
description: Author an engineering deep-technical brief to /tmp/<slug>-briefing.md for a problem apparent from conversation or a tracker issue. Produces a full file inventory, an implementation plan, a Total Recall history pass, and a verification-mode-tagged behavior list ready to become a bloon done_when. Use when user says "/tech-briefing", "write a technical brief", "brief this", "deep-dive this problem", "scope this engineering work", or when /shadow needs a brief.
---

# Tech Briefing Skill

Author an engineering deep-technical brief for a problem that is apparent from the current conversation or a referenced tracker issue. The brief is the canonical reasoning artifact a bloon shadow attaches `--primary`, and the `done_when` derives from its behavior list.

This skill is **standalone**: invoke it directly, or `/shadow` invokes it as the authoring step in its orchestration. It does not create a bloon shadow, does not write code, and does not run tests. It writes one artifact and returns its path plus a `done_when`-ready bullet block.

## What this skill is (and is not)

`/tech-briefing` produces an **engineering diagnostic and solution brief**: problem, root cause, proposed solution, the exact files involved, and a plan to prove the work. It is the reasoning that precedes implementation.

It is not a product-requirements or spec-writing tool.

## Trigger Phrases

- "/tech-briefing" or "/tech-briefing PROJ-XXXX"
- "write a technical brief"
- "brief this" / "brief this problem"
- "deep-dive this problem"
- "scope this engineering work"
- Invoked by `/shadow` as its authoring step

## Working stance

Work as a principal software engineer authoring a brief a panel of senior engineers will read before they touch any code. Read the relevant code before describing it. Name real files with full paths, not vague areas. State root cause explicitly, not symptoms. The brief is a contract for the implementation that follows, so be precise about what changes and how it will be verified, and resist padding it with hypothetical future work.

bloon is internal tooling, so real tool, repo, and file names are used directly in the brief and in this skill. The reference-app-naming and client-facing rules still apply to anything that later lands in a product repo or a client-facing surface, but the brief itself lives in `/tmp/` and is an internal artifact.

## Preconditions

Before authoring, verify:

1. There is a problem to brief: either a referenced tracker issue (e.g. `PROJ-XXXX`, `--ref linear:PROJ-XXXX`) or a problem distilled from the current conversation.
2. The relevant codebase is reachable (a registered bloon project path, a worktree, or cwd).
3. A slug for the brief can be derived from the issue ID or a short kebab-case summary of the problem (e.g. `proj-123-logs-toolbar`, `metric-seed-crash`).

## Output

One file: `/tmp/<slug>-briefing.md`.

The brief has exactly these seven sections, in this order:

1. **Executive Summary** - two to four sentences: what the problem is, the proposed fix in one line, and the expected blast radius.
2. **Problem Statement** - the observable problem and its root cause(s). Symptoms, the conditions that trigger them, and the underlying defect or gap. Cite specific code where the root cause lives.
3. **Proposed Solution** - the approach, the key decisions, and why this approach over alternatives. Keep it surgical; note anything deliberately out of scope.
4. **File Inventory** - see the dedicated section below. This is the most-emphasized requirement.
5. **Implementation Plan** - ordered steps to implement the solution. Each step names the file(s) it touches and the change it makes. This is the plan, not the tests; test authoring is referenced out to `/tdd`.
6. **Dependencies / Risks** - upstream/downstream coupling, migrations, sequencing constraints, blast radius, and known risks. Note any blocking dependency that must land first.
7. **Related Documents** - prior briefs, tracker issues, design docs, and the Total Recall history findings (see below). Link by path or ID.

After the seven sections, the brief ends with the `## Behavior list` section (below), which is the hand-off artifact.

## File Inventory (most-emphasized requirement)

The File Inventory lists **every file related to the work**, each as a **full absolute or repo-relative path followed by a one-to-two-sentence role description**. This is non-negotiable: a brief without a complete file inventory is incomplete.

Include:

- Files that will be modified.
- Files that will be created.
- Files that will be read or depended on but not changed (callers, types, schemas, tests, config).
- Test files that cover the affected surface (their existence informs the behavior list and the `/tdd` hand-off).

Format each entry as:

```
- `<full/path/to/file.ext>` - <1-2 sentence role: what it does and why it is in scope>
```

Example:

```
- `repos/example-product/services/example-app/example-view.tsx` - The metrics view surface that renders the toolbar; the dead-click handler lives here.
- `repos/example-product/services/example-app/example-view.test.ts` - Existing coverage for the metrics view; new behavioral tests for the wired toolbar actions extend this file.
```

Do not summarize the inventory as "the files in the example-app directory". Enumerate each path explicitly. The inventory is what lets a fresh implementer and the `/tdd` loop locate every seam without re-deriving the map.

**Scope the inventory; do not over-collect.** Inventory every file required to **understand, modify, or verify the slice** — and stop there. Do NOT include broad neighboring files just because they sit in the same directory or import the same module. A neighboring file belongs in the inventory only when it is a **direct caller, a contract (type/schema/interface), config, a test covering the affected surface, or a direct dependency** of the changed code. "Every related file" means every file in the slice's blast radius, not every file in the area.

## Total Recall history pass

Before finalizing the brief, run a history sweep for prior occurrences of this problem, prior fixes, prior regressions, and prior decisions about the affected surface. **Delegate this to the existing history-research agent. Do not define a new history-search agent.**

- On Claude: invoke `query:contextify-researcher`.
- On Codex: invoke `contextify_researcher`.

Give it the problem statement and the file inventory as its query seed. Fold its findings into the Problem Statement (prior root-cause context) and the Related Documents section (prior briefs, issues, and conversations it surfaces). If it finds a prior fix that regressed, that is a first-class Problem Statement detail. If the sweep returns nothing relevant, record that explicitly in Related Documents ("History sweep: no prior occurrences found") so the absence is a deliberate finding rather than a skipped step.

## Behavior list (hand-off artifact)

After the seven sections, the brief carries a `## Behavior list` section. This is the single hand-off artifact to `/execute` and, when the user explicitly opts in, `/tdd`. It contains one observable behavior per bullet, each tagged with exactly one verification mode as its first token, per resolution A5.

The canonical mode taxonomy and tag syntax are defined in `skills/shadow/references/verification-modes.md`. Use it as the source of truth; do not redefine the modes here. Behavioral bullets must include an intent submode:

```
- [behavioral:new] <new observable behavior the user can trigger and observe>
- [behavioral:update] <changed observable behavior already covered by existing tests>
- [behavioral:preserve] <existing behavior that must remain unchanged through a refactor/move>
- [static] <code-shape fact checkable by grep/lint/knip/type>
- [manual] <outcome confirmable only by inspecting the running surface>
- [recon] <investigation or decision deliverable, no code>
- [hygiene] <naming/leak discipline on a client-facing artifact>
- [governance] <evidence/closure/follow-up obligation>
```

Example bullet:

```
- [behavioral:new] Custom range opens a picker and applied values change the query payload
```

Rules for writing the behavior list:

- One observable outcome per bullet, exactly one tag per bullet, no exceptions. If a bullet seems to need two tags, it is two outcomes; split it.
- Use `[behavioral:new]` for new uncovered behavior, `[behavioral:update]` when existing tests must be edited to encode a changed contract, and `[behavioral:preserve]` for behavior-preserving split/extract/rename/move/refactor work where existing tests are the gate and new tests/assertion edits are forbidden.
- Conditional-scope outcomes use the SPLIT-bullet convention, not a dual-tag bullet (Section 5 of `verification-modes.md`): emit a `[behavioral:new]` bullet for the in-scope action and a separate `[governance]` bullet for the deferral path, e.g.
  ```
  - [behavioral:new] Each in-scope visible action is implemented.
  - [governance] Any deferred/superseded action is documented with evidence and the issue remains open.
  ```
- Write each bullet as a **criterion** (observable behavior, stable across an implementation pivot), not as **evidence** (a specific test, hook name, or file). "Applied values change the query payload" is a criterion; "useRangePicker returns the applied value" is evidence masquerading as a criterion.
- The `[behavioral:new]` and `[behavioral:update]` bullets require runnable test evidence. They use `/execute`'s normal impl-agent test gate by default; `/tdd` turns them into red-first evidence only when the user explicitly requests TDD. `[behavioral:preserve]` routes to an impl-agent plus a green gate. The other five modes route to their own gates (grep/lint, interactive QA + LLM inspection, recon artifact, naming scan, evidence check).

### done_when-ready bullet block

Immediately after the `## Behavior list`, emit a `### done_when (ready to paste)` fenced block containing the same tagged bullets, formatted so `/shadow` (or a human) can paste them directly into `bloon edit <task> --done-when "..."`. This block is the literal text the shadow's `done_when` will carry; keep it identical to the behavior-list bullets so the tags survive into routing.

## Tests are referenced, not specified here

This skill produces the behavior list and stops. It does **not** specify test mechanics, test layers, framework choice, file placement, or red/green/refactor procedure. Test authoring happens at implementation time through `/execute`'s default impl-agent path or the explicitly requested `/tdd` path.

When the brief needs to point at how behavioral bullets get proven, call for scoped behavioral tests without forcing a workflow. Mention `/tdd` only when the user explicitly requested TDD for the eventual implementation. For `[behavioral:preserve]`, state that `/execute` should preserve the existing tests and run the named green gate. Testing standards themselves come from the kept `/test` skill and `rules/test-quality.md`; do not restate them here.

## Subagent and model plan

This skill splits work across seats and routes each seat to the cheapest model that fits its job, per the family model policy (writers = opus; readers, verifiers, classifiers, recon = cheaper). Split only when work is genuinely parallel or isolatable, since native subagents re-inject the system prompt and MCP schemas (roughly 10x token cost per `agent-behavior.md`).

| Seat | Job | Model |
|------|-----|-------|
| Codebase recon fan-out | Read the affected code paths in parallel, locate the root cause and seams, gather inputs for the inventory. Read-only. | sonnet |
| File-inventory formatter | Turn the recon findings into the formatted File Inventory (full path + 1-2 sentence role per file). Mechanical formatting. | haiku |
| History sweep | Total Recall pass on prior occurrences. | `query:contextify-researcher` (Claude) / `contextify_researcher` (Codex) |
| Synthesizer | Write the brief: all seven sections plus the behavior list. This seat WRITES the artifact. | opus |

The synthesizer is the only seat that authors prose and is therefore opus. The recon and inventory seats only read and format, so they run on cheaper models. The history seat is the existing shared agent and is not re-implemented.

## Algorithm

1. **Resolve the subject.** From the invocation argument or the conversation, determine the problem and derive `<slug>`. If a tracker ref is present (`PROJ-XXXX` / `--ref linear:XXX`), read that issue (via the `linear-integration` skill) read-only for context. **Use only READ operations** on `linear-integration`: do not call any comment / update / status-transition / assign / create API, even for governance or process notes. Working notes go on the bloon shadow (once one exists) or the brief, never on the Linear issue, unless the current user turn explicitly requests a Linear write.
2. **Codebase recon (sonnet, read-only).** Fan out over the affected paths. Identify the root cause and every related file. Gather the raw inputs for the File Inventory.
3. **History sweep (`query:contextify-researcher` / `contextify_researcher`).** Run the Total Recall pass on prior occurrences. Seed it with the problem statement and recon findings.
4. **Format the inventory (haiku).** Turn recon output into the File Inventory: every related file as `\`full/path\` - role`.
5. **Synthesize the brief (opus).** Write `/tmp/<slug>-briefing.md` with the seven sections, folding in the history findings, then append the `## Behavior list` and the `### done_when (ready to paste)` block. Tag every behavior bullet with its verification mode.
6. **Return.** Print the brief path and the `done_when`-ready bullet block to the caller. If invoked by `/shadow`, that is the hand-off; if invoked directly, the user can pass the path to `/shadow` to create and enrich a shadow.

## Output budget

Return to the caller with:

- The brief path (`/tmp/<slug>-briefing.md`).
- The `done_when`-ready tagged bullet block (the behavior list).
- A 5-8 bullet summary: problem, proposed solution, file count in the inventory, count of `[behavioral]` vs other-mode bullets, any blocking dependency, and whether the history sweep found prior occurrences.

Do not dump the full brief inline; the path and the bullet block are the load-bearing return.

## Critical invariants

1. **Seven sections, in order.** Executive Summary, Problem Statement, Proposed Solution, File Inventory, Implementation Plan, Dependencies/Risks, Related Documents. Then the `## Behavior list`.
2. **File Inventory is complete.** Every related file, full path, 1-2 sentence role. No summarizing by directory.
3. **Reuse the history agent.** Total Recall delegates to `query:contextify-researcher` / `contextify_researcher`; never define a new history-search agent.
4. **Tag every behavior bullet.** Exactly one verification-mode tag per bullet, per `skills/shadow/references/verification-modes.md`. The tagged block is the `done_when` hand-off.
5. **Reference `/tdd`, do not specify tests.** This skill plans behavior; `/tdd` writes the tests at execute time.
6. **Writers are opus.** The synthesizer (the only seat that authors the brief) is opus; recon and inventory formatting use cheaper read/format models.
7. **No code, no shadow, no Linear writes.** This skill writes one `/tmp/` artifact and returns. It does not implement, does not create a bloon shadow, and does not mutate a tracker issue.
