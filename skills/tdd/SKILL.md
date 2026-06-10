---
name: tdd
description: Run a multi-agent red/green/refactor TDD loop at implementation time with strict write-scope isolation between roles. Consumes a verification-mode-tagged new/update behavior list and writes or updates runnable red tests, then green code, then a refactor pass, gated by a red verifier, a reviewer, and a risk-review. Use when user says "/tdd", "run tdd", "tdd this", "red green refactor", "write the failing test first", or when /execute routes a task with new/update behavioral done_when bullets.
---

# TDD Skill

Run a multi-agent **red/green/refactor** loop at implementation time. `/tdd` takes a behavior list (the `[behavioral:new]`, `[behavioral:update]`, or legacy bare `[behavioral]` bullets from a brief or `done_when`), writes or updates one runnable failing test at a time, confirms it fails for the right reason, writes the smallest code that makes it pass, reviews, refactors, commits, and after the loop is stable runs a risk-review pass for ticket-scoped gaps.

The loop is built from six roles with **strict write-scope isolation**: no two active roles share file ownership. The red agent owns only test files. The green agent owns only implementation files and may not touch tests. The verifier, reviewer, refactor gate, and risk-review read and decide but do not author feature behavior. This isolation is the core safety property: it makes it impossible for the same actor to both write a test and weaken it to pass.

This skill is invoked by `/execute` (when a task carries `>=1 [behavioral:new]`, `[behavioral:update]`, or unguarded legacy `[behavioral]` `done_when` bullet) or directly by the user. It runs at IMPLEMENTATION time, not at brief time. The behavior PLAN arrives from brief time; `/tdd` writes or updates the runnable RED tests here (resolution D1).

## When to use

Use `/tdd` for any feature or bugfix where new or intentionally changed behavior must be proven by a runnable test before the code is written. The entry artifact is a behavior list (see Entry point). If the task has zero new/update behavioral bullets, do not invoke `/tdd`; non-behavioral outcomes route to their own gates (grep/lint, interactive QA, recon artifact, naming scan, evidence check) per `skills/shadow/references/verification-modes.md`.

Do not use `/tdd` for behavior-preserving refactors. If the behavior list carries `[behavioral:preserve]`, or the title/description says to split, extract, move, rename, decompose, reduce file size, preserve tests, or keep assertions unchanged, stop and redirect to `/execute`'s behavior-preserving green gate. The correct proof is existing tests staying green plus any requested count/inventory/assertion-preservation checks, not a new red test.

This skill is the multi-agent successor to the single-agent Product `commands/tdd.md`. That command is not deployed to consumers (commands are not symlinked), so there is no naming collision; this is the canonical TDD skill for the family.

## Trigger phrases

- `/tdd` or `/tdd <task-id>`
- "run tdd" / "tdd this"
- "red green refactor"
- "write the failing test first"
- Invoked by `/execute` when the task has `>=1 [behavioral:new]`, `[behavioral:update]`, or unguarded legacy `[behavioral]` `done_when` bullet

## Working stance

Work as a principal software engineer running TDD a panel of senior engineers will audit. Read the code before testing it. Pick the smallest unmet behavior. Write one test, watch it fail for the right reason, then write the smallest code that turns it green. Do not broaden scope, do not gold-plate, do not weaken a test to pass it. When you discover the behavior itself is wrong (not just the test), that is a scope change to surface to the user, not a silent rewrite (discovery-pivot protocol, below).

bloon is internal tooling, so real tool, repo, and file names are used directly in this skill. The reference-app-naming and client-facing rules still apply to anything that lands in a product repo: test names, code comments, and commit messages use the branded names. The skill itself is internal.

## Entry point (resolution D1: plan in, runnable red written here)

`/tdd` consumes a **behavior list** as its red-test source. It does not invent behaviors and it does not re-derive scope.

1. **Receive the behavior list.** The hand-off artifact is a `## Behavior list` section (from a `/tech-briefing` brief, or the task's `done_when`). Extract only the `[behavioral:new]`, `[behavioral:update]`, and legacy bare `[behavioral]`-tagged bullets. Each bullet is a CRITERION: an observable behavior a user can trigger and observe (see criterion-vs-evidence, below). Preserve and non-behavioral modes (`[behavioral:preserve]`, `[static]`, `[manual]`, `[recon]`, `[hygiene]`, `[governance]`) are NOT red-test sources and route to their own gates.
   - When invoked by `/execute`: the behavior list is passed in the prompt (the parent task's behavioral `done_when` bullets).
   - When invoked directly: read it from the task's `done_when` (`bloon show <task-id> --json`) or the primary brief attachment, or accept it inline from the user.
2. **Confirm the scope.** The behavioral bullets are the acceptance contract. If no new/update behavioral bullets are present, stop and report: this task has no `/tdd`-eligible behavioral bullets, so `/tdd` is not the right gate.
3. **Refuse preserve-refactor work.** If the task includes `[behavioral:preserve]` bullets, or legacy bare `[behavioral]` bullets with preservation signals (`split`, `extract`, `refactor`, `move`, `rename`, `decompose`, `behavior-preserving`, `file-size`, `file-reduction`, `no assertion added/removed/weakened`, `pure move`, `deleted (no shim)`, `unchanged hash`, `multiset preserved`), stop and return: `route to green gate: behavior-preserving refactor detected (<signal>)`.
4. **Order the bullets.** Smallest, most foundational behavior first. Run the loop once per behavior.

The behavior list is a PLAN written at brief time. `/tdd` turns each `[behavioral:new]` plan bullet into a runnable RED test here, at execute time. For `[behavioral:update]`, the red step edits the existing test that already owns the contract and confirms it fails against old code; it does not add a parallel test unless no suitable existing contract test exists. Brief time never writes runnable tests; that is this skill's job.

## Roles and inter-agent interface

Six roles, each with a fixed write scope and a defined input/output contract. Spawn each as a subagent via the `Agent` tool's `subagent_type` parameter, modeled on the dispatch pattern in `skills/execute/SKILL.md`. State is passed between roles via the **filesystem (staged git changes and `/tmp/` artifacts)**, never via accumulated conversation context, exactly as `/execute` passes artifacts. Each role returns a compact structured result (5-10 lines), not a full dump.

The write-scope isolation invariant: **no two roles may own the same files.** The red agent owns test files. The green agent owns implementation files. The remaining roles own nothing (they read, decide, and stage/commit). This is enforced by the contracts below and verified by the reviewer (it rejects any diff that crosses a role's write scope).

### Role 1: Red agent (write scope: test files ONLY)

- **Receives:** one behavioral bullet (the criterion), the file inventory / affected paths, and the one-workspace test command to use.
- **Does:** writes exactly ONE failing behavioral test for a `[behavioral:new]` bullet, or edits exactly ONE existing contract test for a `[behavioral:update]` bullet. Owns only test files and fixtures. May NOT edit implementation files. Names the test after observable user behavior per `rules/test-quality.md`. Runs the narrowest relevant test command (one workspace, one file) and captures the exact failure.
- **Returns (structured):**
  ```
  test_file: <path>
  test_name: <behavioral name>
  command: pnpm --filter <pkg> test '<relative/path>'
  failure: <exact assertion failure, verbatim>
  blocked: <none | product question that needs the user>
  ```
- **Does NOT** commit. It leaves the new or updated red test unstaged for the verifier to judge. If product clarification is needed, it stops and returns the blocking question rather than guessing.

### Role 2: Red verifier (write scope: staging only; commits nothing)

Confirms the right test fails for the right reason. This is the gate that prevents false-positive red tests (failures from setup, import, timing, leakage, or an unrelated regression rather than the intended missing behavior).

- **Receives:** the red agent's structured return and the diff of the new or updated test file.
- **Checks (all must hold):**
  1. The test fails for the **intended** reason (the behavior is absent), not setup/import/timing/leak/unrelated regression.
  2. The test name describes **observable user behavior**, not implementation detail.
  3. The test is **scoped to this behavior** (one externally observable behavior; `rules/test-quality.md`).
  4. Only **test-scope files** changed (no implementation file touched).
- **Returns (pass/fail shape):**
  ```
  verdict: pass | fail
  reason: <one line>
  failure_mode: <intended | setup | import | timing | leak | regression | wrong-scope | impl-detail-name>   # required when verdict=fail
  staged: <true if verdict=pass>
  staged_test_blob: <git rev-parse :<test_file> of the staged index entry, when verdict=pass>   # tamper guard
  ```
- **On pass:** `git add` the red test (stage only, do NOT commit), record the staged index blob (`git rev-parse :<test_file>`, which hashes the index entry, not the worktree file) in `staged_test_blob`, and return `verdict: pass, staged: true`. The staged red test is how the test passes to the green agent: green sees a staged failing test it must not edit. The reviewer later recomputes `git rev-parse :<test_file>` and compares it against `staged_test_blob` before committing, so any post-staging change to the test (staged or unstaged) is caught.
- **On fail:** leave nothing staged, record `failure_mode` and `reason`, and send the red agent back with that context. Never proceed to green on a fail.

### Role 3: Green agent (write scope: implementation files ONLY)

- **Receives:** the staged red test (path + name), the failure output, and the affected implementation paths from the inventory.
- **Does:** writes the **smallest** implementation change that makes the staged test pass. Owns only implementation files. May NOT edit tests, fixtures, snapshots, or config. No refactoring beyond what passing requires. Runs the narrowest test command first, then broadens only to the named adjacent test files touched by or covering the change (an explicit file list) — never a workspace's bare test script.
- **Returns (structured):**
  ```
  impl_files: <paths>
  command: pnpm --filter <pkg> test '<relative/path>'
  result: pass | fail
  regressions: <none | list>
  escalation: <none | "cannot pass without changing the test: <why>">
  ```
- **Hard rule:** if the test cannot pass without changing the test itself, the green agent **STOPS and escalates** (`escalation:` set). It never weakens, rewrites, or deletes the staged test to go green. A test that must change to pass is either a wrong test (send back to red) or a scope discovery (surface to user). The green agent decides neither; it escalates.

**Fixture, snapshot, and shared-config ownership.** Resolving the edge cases of green's write scope:

- **Snapshots are test artifacts** and belong to the red agent's domain. Green does not author or update snapshot files; a snapshot that must change is a red-side change.
- **Generated fixtures** may be updated by green **only where the ecosystem requires it** (e.g. a codegen step the test depends on regenerates a committed fixture). Green updates the generated fixture as a mechanical consequence of the implementation, not as test authoring; if updating it changes asserted behavior, that is a red/scope question, not a green decision.
- **Test-setup config changes** (test runner config, setup files, fixtures the test harness loads) belong to the **red agent** (it owns the test surface), or to a dedicated setup step, or to explicit user approval — **never silently to green**. Green never edits shared test-setup config to make a test pass; if the test needs a setup change, that routes back through red.

### Role 4: Reviewer (write scope: commits only; authors nothing)

- **Receives:** the staged red test diff and the green agent's implementation diff.
- **Checks:** the implementation satisfies the staged test and the ticket slice; the test still proves the behavior for the right reason; the code is minimal, maintainable, and consistent with existing patterns; edge cases are handled or explicitly noted; **no files outside the two role write-scopes changed** (this is where cross-scope violations are caught); lint/typecheck pass for the changed files.
- **Returns:**
  ```
  verdict: approve | reject
  reason: <one line>
  needed_fixes: <list, when verdict=reject>
  ```
- **On approve:** commit the red test + green code **together** as one atomic commit. The green agent wrote implementation files but did not stage or commit them; the reviewer stages and commits. Explicit mechanics:
  ```bash
  git add <impl_files>          # stage the green agent's implementation (the red test is already staged by the verifier)
  git diff --cached             # confirm staged set = red test + green impl, nothing else
  git commit -m "feat(reports): wire pin-to-dashboard action"   # conventional message communicating client value
  ```
  **Red-test-unchanged guard (run before the commit).** Confirm the staged red test is byte-for-byte the one the verifier staged, and that no worktree edit slipped into the test after staging:
  ```bash
  git diff --cached -- <test_file>   # the staged red test, exactly as the verifier left it
  git diff -- <test_file>            # MUST be empty: no unstaged change to the test after verifier staging
  test "$(git rev-parse :<test_file>)" = "<staged_test_blob from the verifier return>"   # index-blob match
  ```
  If `git diff -- <test_file>` is non-empty, or the `git hash-object` blob hash does not match the verifier's recorded `staged_test_blob`, a role edited the test in the worktree after the verifier staged it (the "green changed the test in the worktree but not staged" loophole). Reject: do not commit. Send back through the loop and re-verify the red test before retrying. The blob-hash compare is the authoritative tamper check; the `git diff` checks are the human-readable corroboration.
  Write-scope reconciliation: this keeps the reviewer at "commits only; authors no behavior" — staging the green agent's already-written files and committing is not authoring. The reviewer writes no test or implementation content; it only stages and records.
  The combined red+green commit is the loop's unit of progress.
- **On reject:** send the green agent back with ONLY the needed fixes, then re-run the narrow test and re-review. Do not send back to red unless the reject reason is that the test is wrong.

### Role 5: Refactor gate (write scope: refactor commits only)

Runs after a green commit, before looping to the next behavior.

- **Receives:** the just-committed red+green diff.
- **Checklist (inspect the diff for each; clean up only what is present):**
  1. Unnecessary instructions or dead branches added by the green pass.
  2. Undemonstrated defensive code (guards for cases no test exercises and the spec does not require).
  3. Duplication introduced or now visible across the changed files.
  4. Premature abstraction (an interface/indirection with a single caller).
  5. Naming clarity and single-responsibility on the new/changed units.
  6. Obvious local performance issues the change introduced (N+1, needless re-render, missing `take`/pagination); note, do not gold-plate.
- **Rule:** clean up code only. Do NOT alter the behavior test unless it is proven wrong (and if it is, that routes back through red, not the refactor gate). Re-run the narrow verification after cleanup.
- **Returns:**
  ```
  refactor: applied | none-needed
  changes: <one line per cleanup, or "gate passed, no changes">
  verification: <command + pass>
  ```
- **On applied:** commit the cleanup as a **separate** commit (refactor commits stay distinct from the behavior commit). On none-needed: state the gate passed and loop on.

### Role 6: Risk-review (write scope: none directly; routes findings back through the loop)

Runs ONCE after the behavior loop is stable (all new/update behavioral bullets covered, committed, refactored).

- **Receives:** the ticket scope (the new/update behavioral bullets) and the full branch diff.
- **Does:** scoped to the ticket, finds defects, gaps, or missed edge cases tied to the implemented behavior. Risk-review authors nothing — it reads and classifies. For each real, in-scope finding, it **emits a proposed behavioral criterion plus a rationale** for the defect (not a test). The normal opus **red agent then writes the failing test** for that criterion, which runs through the standard red -> verifier -> green -> reviewer -> refactor flow. Risk-review never writes a test directly (that would violate both the model policy and write-scope isolation — test authoring is the opus red agent's job).
- **Returns:**
  ```
  findings: <count>
  in_scope_criteria: <list of proposed behavioral criteria + rationale, each handed to the red agent>
  out_of_scope: <list left as ticket/shadow observations, not expanded>
  ```
- **Rule:** a finding that is real but **out of scope** does NOT expand the loop. It becomes a ticket/shadow observation (`bloon comment <task-id> "..."`, or a follow-up `bloon add ... -p <project>`), per the family's "file a follow-up, keep the change surgical" stance. Risk-review never broadens scope; it either fixes in-scope-via-the-loop or records out-of-scope.

### State-passing summary

| From -> To | Carrier | What passes |
|---|---|---|
| Red -> Verifier | unstaged test file + structured return | the failing test and its exact failure |
| Verifier -> Green | **staged** test (git add) + structured return | a staged red test green must satisfy and must not edit |
| Green -> Reviewer | impl diff + structured return | the implementation to judge against the staged test |
| Reviewer -> Refactor gate | the committed red+green diff | the unit to clean up |
| Refactor gate -> next loop | separate cleanup commit (or none) | a clean baseline for the next behavior |
| Risk-review -> loop / tracker | proposed behavioral criteria (in-scope, red agent writes the test) or observations (out-of-scope) | post-loop hardening |

No role reads another role's reasoning; only its filesystem output (staged changes, commits, `/tmp/` artifacts) and its structured return. This mirrors `/execute`'s "never accumulate implementation context" invariant.

## The loop

For each `[behavioral:new]`, `[behavioral:update]`, or unguarded legacy `[behavioral]` bullet, smallest first:

1. **Select one behavior:** the smallest unmet behavioral bullet. Ask only the narrow blocking question if genuinely ambiguous.
2. **Red agent:** one failing test for new behavior, or one edited existing contract test for update behavior (test files only). Capture the exact failure.
3. **Red verifier:** confirm it fails for the right reason; on pass, `git add` (do not commit); on fail, send red back.
4. **Green agent:** smallest passing code (impl files only); escalate rather than weaken the test.
5. **Reviewer:** verify against the staged test + slice; on approve, commit red+green together; on reject, send green back with only the needed fixes.
6. **Refactor gate:** run the checklist, clean up if needed, commit cleanup separately, re-verify.
7. **Coverage decision:** new/update behavioral bullets remain -> loop to step 1. All covered -> run **risk-review** (Role 6) once, then run the final verification and report.

## Product guardrails (merged from commands/tdd.md)

These constraints are mandatory for any role that runs tests or quality gates in a Product (or sibling product) repo. They are merged from the single-agent `commands/tdd.md`.

### Test command scoping (critical)

- **NEVER run `pnpm test` from a repo root.** The product repos are turbo monorepos; a root `pnpm test` fans out across every workspace and spikes the machine into critical memory pressure. Passing a single file path to the root `pnpm test` does NOT scope it down.
- **Always scope to ONE workspace**, using the narrowest of:
  1. `pnpm --filter <package-name> test '<relative/path/to/file.test.ts>'`
  2. From inside the app directory: `cd apps/<app> && pnpm test '<file>'` (add `--grep "<pattern>"` and cap workers where supported).
- Always wrap file paths in quotes (e.g. `pnpm --filter @example/example-app test 'app/api/v1/[...path]/route.test.ts'`).
- The red agent and green agent run only their narrow one-file command first; broaden only to the **named adjacent test files** touched by or covering the change — an explicit file list, recorded with file names and counts. **A workspace's full test script counts as full-suite regardless of workspace scoping and belongs to CI — never run it locally** (large workspaces run 300+ files / 15+ min, and overlapping a dev-DB migrate/seed produces unattributable failures).

### Product test-path conventions

Place new tests by layer (from `commands/tdd.md`). For `[behavioral:update]`, prefer the existing test file that already owns the contract over adding a new file:

- tRPC integration: `app/api/trpc/routers/{domain}.integration.test.ts`
- REST schema validation (OpenAPI endpoints): `tests/api-runtime-validation/{domain}.test.ts`
- React component: `Component.test.tsx` alongside the component
- Utility: `utils.test.ts` alongside the function

The file inventory in the brief identifies the affected surface; map each behavioral bullet to the matching layer above.

### E2E policy

Do **not** author or modify E2E (Playwright) tests as part of this loop unless explicitly requested. The full E2E policy lives in `rules/e2e-testing.md`; load it before any E2E work. If a behavioral bullet appears to need E2E coverage, surface that to the user rather than silently writing an E2E test. A run that needs an E2E regression check uses the existing package script (e.g. `pnpm e2e`, `pnpm test:e2e`) only if one exists and only when asked.

### Lint and typecheck gates

- Before the reviewer commits, lint and typecheck must pass for the changed files. Use check-only commands matching CI: `pnpm turbo typecheck lint --filter=<app>`. Do NOT run `lint:fix` (it auto-fixes the whole app and rewrites unrelated files).
- Never add lint/type/format suppression comments to make a gate pass. Fix the underlying code; if a suppression is genuinely required, get explicit user approval with the narrowest scope (`rules/code-quality.md`).

## Model plan (family model policy)

Per the family policy, any seat that **writes code or product artifacts is opus**; read/verify/classify seats use cheaper models. Spawn parameters:

| Role | subagent_type | model | Why |
|------|--------------|-------|-----|
| Red agent | impl-agent | **opus** | writes test code (a product artifact) |
| Green agent | impl-agent | **opus** | writes implementation code |
| Refactor gate | impl-agent | **opus** | rewrites code (a product artifact) |
| Red verifier | audit-agent | sonnet | reads + judges pass/fail; authors nothing |
| Reviewer | audit-agent | sonnet | reads + judges; commits but authors no behavior |
| Risk-review | audit-agent | sonnet | reads + classifies findings into proposed criteria; authors no test — in-scope criteria route to the opus red agent which writes the test |

Caveat (from `rules/agent-behavior.md`): native subagents re-inject the system prompt and MCP schemas (~10x token cost per turn), so only split a role into its own subagent when the work is genuinely isolatable. The write-scope isolation here is exactly such a case (red and green must not share a context that could let one weaken the other's work), so the split is justified. Keep each role's return compact (5-10 lines) to control cost.

## Criterion vs evidence, and the discovery-pivot protocol

A behavioral bullet is the **criterion** (the observable behavior, stable across a pivot). The test is the **evidence** (revisable). The full semantics are in `skills/shadow/references/verification-modes.md`; the operational rule for this loop:

- **Changing the test or approach to satisfy the same behavior is free.** Rewriting a test, picking a different test layer, restructuring the implementation are all evidence-level. The green agent and refactor gate may do this within their scope. No approval needed.
- **Changing the BEHAVIOR itself is a scope change.** If implementation discovery shows a criterion is wrong, infeasible, or should differ, STOP and surface it to the user (what was discovered, what the criterion should become, why). Do not silently rewrite a criterion to match what was built. This is the one thing the green agent's escalation path feeds: "cannot pass without changing the test" is either a wrong test (back to red) or a moved behavior (surface to user).

## Standards live elsewhere, do not duplicate

This skill specifies the multi-agent ORCHESTRATION. It does not restate testing standards.

- **Test quality, naming, assertion depth, bug-discovery protocol, skip/xfail governance:** `rules/test-quality.md` and the kept `/test` skill (`/skills/test/SKILL.md`). The red agent and verifier follow those for what makes a good test; this skill does not re-derive them.
- **Verification-mode taxonomy and `done_when` semantics:** `skills/shadow/references/verification-modes.md`. This skill consumes the new/update behavioral subset and references that doc; it does not redefine the modes.
- **E2E mechanics and policy:** `rules/e2e-testing.md`.
- **Code quality, types, architecture:** the project's `rules/*.md`, loaded by `/execute`'s project-context step before this skill runs.

If guidance here ever conflicts with those sources, those sources win for their domain; this skill owns only the role contracts and the loop.

## Ticket observations

Any role may record a ticket/shadow observation only when it is in the ticket area, actionable, not already covered, not inconsequential, and likely to affect correctness, reliability, security, data integrity, or UX. Follow the repo's approval policy before posting anything externally (Linear stays read-only by default; record internal observations on the bloon shadow). Out-of-scope findings become observations, not loop expansion.

## Completion report

End the run with:

- New/update behavioral bullets covered (criterion text per bullet).
- Commits created (red+green per behavior, plus separate refactor commits).
- Exact verification commands and their results (the narrow one-workspace runs).
- Risk-review outcome: in-scope behaviors run back through the loop, out-of-scope observations recorded.
- Any criterion surfaced as a scope change (and the user's resolution), plus any remaining new/update behavioral bullets not covered and why.

If invoked by `/execute`, return this as a compact structured summary (the parent reads the return, not a file). If invoked directly, present it to the user.

## Critical invariants

1. **Write-scope isolation is absolute.** Red owns tests; green owns impl; neither crosses. The reviewer rejects any cross-scope diff. No two active roles share file ownership.
2. **Never weaken a test to pass it.** The green agent escalates instead. The verifier and reviewer enforce that the test still proves the behavior for the right reason.
3. **One behavior, one red test change, one red+green commit.** Refactor cleanups are separate commits.
4. **Red is verified before green.** A red test that fails for the wrong reason never reaches the green agent.
5. **Never run `pnpm test` from a repo root.** Scope to one workspace, narrowest file first.
6. **Behavior list in, runnable red out.** `/tdd` consumes `[behavioral:new]`, `[behavioral:update]`, and unguarded legacy `[behavioral]` plan bullets and writes or updates the runnable red tests at execute time (D1). It does not invent behaviors, broaden scope, or handle behavior-preserving refactors.
7. **Standards are referenced, not duplicated.** `/test` + `rules/test-quality.md` own test quality; `verification-modes.md` owns the taxonomy; this skill owns the loop.
8. **State passes via filesystem, not conversation.** Roles exchange staged changes, commits, and structured returns; no role reads another's reasoning (mirrors `/execute`).
9. **Out-of-scope findings are observations, not scope.** Risk-review files follow-ups; it never expands the loop.
10. **No E2E without an explicit request** (`rules/e2e-testing.md`), and no lint/type suppressions without approval.
