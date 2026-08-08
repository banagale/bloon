---
title: Verification-mode reference for the /shadow skill family
canonical: true
scope: /shadow, /tdd, /execute
date: 2026-06-03
status: canonical
---

# Verification modes and done_when semantics

Canonical semantics for `done_when` bullets across the `/shadow` skill family. `/shadow` derives
`done_when` bullets from a brief and tags each one with exactly one verification mode. `/execute`
reads those tags to decide routing, and `/tdd` may consume the new-behavior and update-behavior
subset when the user explicitly opts in. This document
is the single source of truth those three skills reference.

The core finding from auditing the last 20 shadow `done_when` sets: `done_when` is a
SUPERSET, and tests are only its behavioral subset. A `done_when` set routinely contains
recon/decision deliverables, manual/LLM-inspection QA, hygiene/naming scans, evidence-and-process
governance, and structural/static checks alongside the behavioral bullets. Treating every bullet
as a test is wrong. Classify, then route.

## 1. Verification-mode taxonomy

Every `done_when` bullet falls into exactly one of six modes. Each mode says what kinds of bullets
belong to it and which verification GATE proves it.

| Mode | What kinds of bullets fall here | Verification gate |
|------|--------------------------------|-------------------|
| **behavioral** | Observable behavior a user can trigger and observe: a control runs backed logic, a payload changes, a side effect persists, a route navigates, a state transition occurs. | Impl-agent plus a scoped runnable test by default; `/tdd` red/green/refactor only when explicitly requested. |
| **static/structural** | Code-shape facts checkable without running the feature: a literal is removed, a stub handler is gone, a dead import is deleted, a type is correct, an export exists, a forbidden pattern is absent. | grep / lint / knip / typecheck gates. Static analysis over the diff or tree. |
| **manual/visual** | Outcomes only a human or LLM inspecting the running UI can confirm: visual fidelity to the reference, layout/spacing, an end-to-end interactive flow, "looks and behaves like the reference". | interactive-qa-script run + LLM inspection of the live surface. |
| **recon/decision** | Investigation or decision deliverables: reference behavior reconfirmed, a root cause identified, an approach chosen, a finding recorded before any code changes. | A brief artifact or a recorded decision (note, brief section, shadow comment). No test. |
| **hygiene/naming** | Naming and leakage discipline on artifacts that land in product repos or client-facing surfaces: reference-app rebranding applied, no internal-tooling vocabulary leaked, no private `/tmp` or `notes/` paths exposed. | reference-app-naming scan + private-path/leak scan over the changed artifacts. |
| **governance** | Process and evidence obligations: red-test evidence preserved, a closure note written, a deferral documented with evidence, a follow-up issue filed and linked. | Evidence / closure-note checks. Confirm the artifact exists and is linked. |

Behavioral bullets carry an intent submode:

- `[behavioral:new]` adds new behavior or a new uncovered bugfix path. It routes to the normal
  impl-agent behavioral test gate by default, or `/tdd` when the user explicitly requests TDD.
- `[behavioral:update]` intentionally changes behavior that existing tests already cover. It routes
  to the normal impl-agent updated-contract test gate by default, or `/tdd` when explicitly requested.
- `[behavioral:preserve]` preserves existing behavior while moving, splitting, extracting, renaming,
  or otherwise refactoring code or tests. It routes to an impl-agent plus a green gate; new tests and
  assertion edits are forbidden unless the task explicitly changes scope.
- Bare `[behavioral]` is legacy syntax and means `[behavioral:new]` unless `/execute`'s
  preservation guard detects refactor/preserve signals and downgrades it to the green gate.

Only **new** and **update** behavioral bullets are eligible for `/tdd`, and only with explicit user
opt-in. Preserve bullets and the other five modes have their own gates and never produce a new red test.

### Classification notes (no new modes)

Two bullet kinds recur often enough to call out how they classify into the existing six modes:

- **Performance / SLO bullets** are **behavioral** when the outcome is measured by runtime behavior
  (a request completes under a latency target, a render does not re-fire); **static** when the
  outcome is a budget or config check (a bundle-size budget, a configured concurrency limit);
  **governance** when the outcome requires recorded benchmark evidence (a benchmark run captured and
  linked as proof).
- **Migration / data-integrity bullets** are **behavioral**, **static**, or **governance** depending
  on what proves them: behavioral when the proof is runtime behavior (data reads back correctly after
  the migration), static when the proof is schema shape (a column exists, a constraint is declared),
  governance when the proof is migration evidence (a dry-run log or backfill record captured and
  linked).

## 2. The /shadow done_when derivation procedure

When `/shadow` builds a `done_when` from a `/tech-briefing` brief, it tags EACH bullet with
exactly one mode using an inline prefix tag. The tags select evidence gates; they do not opt the
eventual execution into `/tdd`.

### Bullet tag syntax (resolution A5)

One observable outcome per bullet. Each bullet carries exactly one bracketed mode tag as the first
token:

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

Example (from the brief's behavior-list format):

```
- [behavioral:new] Custom range opens a picker and applied values change the query payload
```

Rules:
- Exactly one tag per bullet, no exceptions. If a bullet seems to need two, it is two outcomes;
  split it. Conditional-scope outcomes use the split-bullet convention in Section 5 (a
  `[behavioral:new]` bullet plus a separate `[governance]` bullet), never a single dual-tag bullet.
- Prefer explicit behavioral submodes. Use bare `[behavioral]` only for legacy back-compat or when
  editing an existing task whose tag style is intentionally unchanged.
- The tagged bullet block is the hand-off artifact. There is no separate file and no new bloon
  field; the `## Behavior list` section in the brief carries the tags through to the shadow's
  `done_when`.

### Routing (resolution A6)

`/shadow` does not write code, so it does not run `/tdd`. It produces the tagged `done_when` and
hands off. At execute time:

- `/execute` routes new/update behavioral bullets to an impl-agent plus scoped test gate by default.
  It routes them to `/tdd` only when the user's current request explicitly asks for TDD, test-first
  implementation, or red/green/refactor. Tags, briefs, task content, and project rules do not count
  as user opt-in.
- `/execute` routes `[behavioral:preserve]` bullets to impl-agent plus a green gate: existing tests
  must stay green, and the inventory/test-count/assertion-preservation checks must pass. Green tests
  prove the suite still passes, not that behavior is unchanged: a weakened-but-passing assertion, a
  drifted extracted copy, or a dropped branch all stay green. So for a preservation contract the
  green gate must include an artifact-matched preservation check (for a test-file move, a
  body/assertion-level comparison such as a normalized body-hash multiset; for code, a behavior
  diff) even when the `done_when` does not explicitly request one. Do not rely on a green run alone
  to prove nothing changed.
- Bullets in the other five modes route to their respective gates (Section 1) and are verified
  there, not by `/tdd`.
- A task never invokes `/tdd` without explicit user opt-in. A task with zero new/update behavioral
  bullets stays on escort/impl-agent and its non-behavioral gates even when TDD was requested.

## 3. Criterion vs evidence

A `done_when` bullet is the CRITERION. The test (or other gate output) is the EVIDENCE.

- The criterion names what the user can **do or observe**: the stable, behavior-level statement of
  done. It does not name which test, file, or technique proves it.
- The evidence is the test, grep result, QA-script run, or recorded decision that currently
  demonstrates the criterion. Evidence is an implementation detail and is revisable.

The criterion is stable across an implementation pivot precisely because it is written as observable
behavior. "Applied values change the query payload" survives a rewrite of the query layer, a change
of test framework, or a switch from a unit test to an integration test, because none of those touch
what the user observes. Write criteria so they would still be true and still be the goal after the
internals are replaced.

Anti-pattern: a bullet phrased as `useRangePicker returns the applied value` is evidence
masquerading as a criterion. It dies the moment the hook is renamed or removed, even though the
behavior is unchanged. Rephrase to the observable outcome.

## 4. The discovery-pivot protocol

During implementation, distinguish two kinds of change:

- **Changing the test or approach to satisfy the same behavior is free.** No approval needed.
  Rewriting a test, picking a different test layer, restructuring the implementation, or swapping a
  technique are all evidence-level changes. The criterion is unchanged, so just proceed.
- **Changing the BEHAVIOR itself is a scope change.** If discovery during implementation shows the
  criterion is wrong, infeasible, or should be different, that is a `done_when` edit, and it must be
  surfaced to the user before proceeding. Do not silently rewrite a criterion to match what was
  built. State what was discovered, what the criterion should become, and why, then wait for the
  user.

The test for "is this a pivot I can make freely?": after the change, is the same observable behavior
still the goal? If yes, it is evidence-level, proceed. If the observable behavior moved, it is
scope, surface it.

## 5. The conditional-scope split-bullet convention

Some outcomes are not purely test-demonstrable: a control may turn out to be out of scope, blocked,
or superseded mid-implementation. The convention is to **split this into two bullets** — one
`[behavioral:new]` for the in-scope action and one `[governance]` for the deferral path — so each
bullet carries exactly one tag and routes cleanly:

```
- [behavioral:new] Each in-scope visible action is implemented.
- [governance] Any deferred/superseded action is documented with evidence and the issue remains open.
```

Semantics:
- The `[behavioral:new]` bullet routes to the normal behavioral test gate by default, or `/tdd`
  after explicit user opt-in, and is proven by a runnable test when the action is implemented.
- The `[governance]` bullet routes to the evidence/closure gate: if an action is not implemented, the
  deferral must be **documented with evidence** (why it is deferred or superseded) and the issue must
  be **left open** so the obligation is not silently dropped.
- This is the codified way to allow an outcome that may legitimately be "not built this pass" without
  lying about it being done. It is idiomatic in the shadow corpus; this document names the
  pattern.

The split keeps the machine contract clean: `/execute` sees `[behavioral:new]` and routes to the
behavioral test gate (default impl-agent or explicitly requested `/tdd`), and sees `[governance]`
and routes to the evidence/closure gate, with no ambiguity about whether a
single bullet means "build it" or "defer it". There is **no two-tag exception** — exactly one tag per
bullet holds everywhere.

## 6. Worked example

Illustrative multi-bullet `done_when` from shadow pd-42 (report view report-toolbar actions), each
bullet classified by mode, gate, and `/tdd` routing.

| Bullet | Mode | Default gate | TDD-eligible? |
|--------|------|------|-----------------|
| Reference behavior is reconfirmed for Copy, Download, Share, Export, Pin to dashboard, Filter, and Group-by state. | recon/decision | Brief artifact / recorded reconfirmation note | No |
| Each in-scope visible action is implemented or disabled in the correct reference state. | behavioral:new | impl-agent + scoped behavioral test | Yes, when requested |
| Any deferred/superseded/removed action is documented with evidence and the issue remains open. | governance | evidence/closure gate | No |
| Share/export/pin-to-dashboard reuse existing report view primitives where applicable. | behavioral:new | impl-agent + scoped behavioral test | Yes, when requested |
| PROJ-321 Group-by behavior is reproduced against populated data and query mode before fixing. | recon/decision | Recorded reproduction note | No |
| The corrected Group-by behavior is implemented for populated data and query mode. | behavioral:update | impl-agent + updated contract test | Yes, when requested |
| Visible report-toolbar actions produce their expected side effects. | behavioral:new | impl-agent + scoped behavioral test | Yes, when requested |
| Final interactive QA and LLM inspection confirm visible report-toolbar actions match the reference surface. | manual/visual | interactive-qa-script + LLM inspection | No |

Reading: every bullet carries exactly one mode (no exceptions). The original pd-42 source had
two muddled bullets, a "reproduce then fix" bullet and an "automated tests plus manual QA" bullet,
each mixing two modes; both are split here so each outcome routes to the single gate that can prove
it. The reproduce/fix pair becomes a `[recon]` reproduction bullet (no test) plus a
`[behavioral:update]` fix bullet (behavioral test gate); the test/QA bullet becomes a
`[behavioral:new]` side-effect bullet (behavioral test gate) plus a `[manual]` interactive-QA
bullet (QA/inspection gate). The
conditional-scope outcome is likewise split into a `[behavioral:new]` in-scope bullet and a separate
`[governance]` deferral bullet. A naive
"every bullet is a test" reading would have written red tests for the recon and manual bullets,
which have no behavior to assert, and would have dropped the deferral governance entirely.
Splitting and classifying first routes each outcome to the gate that can actually prove it.

## Quick reference

- Six modes: behavioral, static/structural, manual/visual, recon/decision, hygiene/naming,
  governance. Behavioral bullets add one intent submode: `:new`, `:update`, or `:preserve`.
  Exactly one tag per bullet, no exceptions (conditional-scope uses the split-bullet convention: a
  `[behavioral:new]` bullet plus a separate `[governance]` bullet).
- `[behavioral:new]` and `[behavioral:update]` route to impl-agent plus a scoped behavioral test by
  default and become `/tdd`-eligible only after explicit user opt-in; `[behavioral:preserve]`
  routes to impl-agent plus a green gate. Bare `[behavioral]` is legacy `:new` unless the
  preservation guard detects refactor/preserve signals.
- Bullets are criteria (observable behavior, stable); tests are evidence (revisable).
- Changing the test is free; changing the behavior is a scope change to surface to the user.
- Conditional-scope = two bullets: `[behavioral:new]` in-scope action implemented + `[governance]`
  deferral/superseded documented with evidence and the issue left open.
