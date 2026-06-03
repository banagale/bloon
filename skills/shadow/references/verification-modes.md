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
reads those tags to decide routing, and `/tdd` consumes only the behavioral subset. This document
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
| **behavioral** | Observable behavior a user can trigger and observe: a control runs backed logic, a payload changes, a side effect persists, a route navigates, a state transition occurs. | `/tdd` red/green/refactor loop. A runnable test demonstrates the behavior. |
| **static/structural** | Code-shape facts checkable without running the feature: a literal is removed, a stub handler is gone, a dead import is deleted, a type is correct, an export exists, a forbidden pattern is absent. | grep / lint / knip / typecheck gates. Static analysis over the diff or tree. |
| **manual/visual** | Outcomes only a human or LLM inspecting the running UI can confirm: visual fidelity to the reference, layout/spacing, an end-to-end interactive flow, "looks and behaves like the reference". | interactive-qa-script run + LLM inspection of the live surface. |
| **recon/decision** | Investigation or decision deliverables: reference behavior reconfirmed, a root cause identified, an approach chosen, a finding recorded before any code changes. | A brief artifact or a recorded decision (note, brief section, shadow comment). No test. |
| **hygiene/naming** | Naming and leakage discipline on artifacts that land in product repos or client-facing surfaces: reference-app rebranding applied, no internal-tooling vocabulary leaked, no private `/tmp` or `notes/` paths exposed. | reference-app-naming scan + private-path/leak scan over the changed artifacts. |
| **governance** | Process and evidence obligations: red-test evidence preserved, a closure note written, a deferral documented with evidence, a follow-up issue filed and linked. | Evidence / closure-note checks. Confirm the artifact exists and is linked. |

Only **behavioral** bullets route to `/tdd`. The other five modes have their own gates and never
produce a red test.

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
exactly one mode using an inline prefix tag, then routes only the behavioral-tagged bullets to
`/tdd`.

### Bullet tag syntax (resolution A5)

One observable outcome per bullet. Each bullet carries exactly one bracketed mode tag as the first
token:

```
- [behavioral] <observable behavior the user can trigger and observe>
- [static] <code-shape fact checkable by grep/lint/knip/type>
- [manual] <outcome confirmable only by inspecting the running surface>
- [recon] <investigation or decision deliverable, no code>
- [hygiene] <naming/leak discipline on a client-facing artifact>
- [governance] <evidence/closure/follow-up obligation>
```

Example (from the brief's behavior-list format):

```
- [behavioral] Custom range opens a picker and applied values change the query payload
```

Rules:
- Exactly one tag per bullet, no exceptions. If a bullet seems to need two, it is two outcomes;
  split it. Conditional-scope outcomes use the split-bullet convention in Section 5 (a `[behavioral]`
  bullet plus a separate `[governance]` bullet), never a single dual-tag bullet.
- The tagged bullet block is the hand-off artifact. There is no separate file and no new bloon
  field; the `## Behavior list` section in the brief carries the tags through to the shadow's
  `done_when`.

### Routing (resolution A6)

`/shadow` does not write code, so it does not run `/tdd`. It produces the tagged `done_when` and
hands off. At execute time:

- `/execute` routes a task to `/tdd` when the task has **>=1 `[behavioral]` bullet**. `/tdd` writes
  runnable red tests for those bullets only (per D1: behavior PLAN at brief time, runnable red
  tests at execute time).
- Bullets in the other five modes route to their respective gates (Section 1) and are verified
  there, not by `/tdd`.
- A task with zero `[behavioral]` bullets does not invoke `/tdd`; it stays on escort/impl-agent and
  its non-behavioral gates.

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
`[behavioral]` for the in-scope action and one `[governance]` for the deferral path — so each bullet
carries exactly one tag and routes cleanly:

```
- [behavioral] Each in-scope visible action is implemented.
- [governance] Any deferred/superseded action is documented with evidence and the issue remains open.
```

Semantics:
- The `[behavioral]` bullet routes to `/tdd` and is proven by a runnable test when the action is
  implemented.
- The `[governance]` bullet routes to the evidence/closure gate: if an action is not implemented, the
  deferral must be **documented with evidence** (why it is deferred or superseded) and the issue must
  be **left open** so the obligation is not silently dropped.
- This is the codified way to allow an outcome that may legitimately be "not built this pass" without
  lying about it being done. It is idiomatic in the shadow corpus; this document names the
  pattern.

The split keeps the machine contract clean: `/execute` sees `[behavioral]` and routes to `/tdd`, and
sees `[governance]` and routes to the evidence/closure gate, with no ambiguity about whether a single
bullet means "build it" or "defer it". There is **no two-tag exception** — exactly one tag per bullet
holds everywhere.

## 6. Worked example

Real multi-bullet `done_when` from shadow px-1683 (report view report-toolbar actions), each
bullet classified by mode, gate, and `/tdd` routing.

| Bullet | Mode | Gate | Routes to /tdd? |
|--------|------|------|-----------------|
| Reference behavior is reconfirmed for Copy, Download, Share, Export, Pin to dashboard, Filter, and Group-by state. | recon/decision | Brief artifact / recorded reconfirmation note | No |
| Each in-scope visible action is implemented or disabled in the correct reference state. | behavioral | `/tdd` for the implemented/disabled-state path | Yes |
| Any deferred/superseded/removed action is documented with evidence and the issue remains open. | governance | evidence/closure gate | No |
| Share/export/pin-to-dashboard reuse existing report view primitives where applicable. | behavioral | `/tdd` red/green over the wired actions | Yes |
| PROJ-321 Group-by behavior is reproduced against populated data and query mode before fixing. | recon/decision | Recorded reproduction note | No |
| The corrected Group-by behavior is implemented for populated data and query mode. | behavioral | `/tdd` red/green over the fixed behavior | Yes |
| Visible report-toolbar actions produce their expected side effects. | behavioral | `/tdd` for automated coverage | Yes |
| Final interactive QA and LLM inspection confirm visible report-toolbar actions match the reference surface. | manual/visual | interactive-qa-script + LLM inspection | No |

Reading: every bullet carries exactly one mode (no exceptions). The original px-1683 source had
two muddled bullets, a "reproduce then fix" bullet and an "automated tests plus manual QA" bullet,
each mixing two modes; both are split here so each outcome routes to the single gate that can prove
it. The reproduce/fix pair becomes a `[recon]` reproduction bullet (no test) plus a `[behavioral]`
fix bullet (`/tdd`); the test/QA bullet becomes a `[behavioral]` side-effect bullet (`/tdd`) plus a
`[manual]` interactive-QA bullet (QA/inspection gate). The conditional-scope outcome is likewise
split into a `[behavioral]` in-scope bullet and a separate `[governance]` deferral bullet. A naive
"every bullet is a test" reading would have written red tests for the recon and manual bullets,
which have no behavior to assert, and would have dropped the deferral governance entirely.
Splitting and classifying first routes each outcome to the gate that can actually prove it.

## Quick reference

- Six modes: behavioral, static/structural, manual/visual, recon/decision, hygiene/naming,
  governance. Exactly one tag per bullet, no exceptions (conditional-scope uses the split-bullet
  convention: a `[behavioral]` bullet plus a separate `[governance]` bullet).
- Only `[behavioral]` bullets route to `/tdd`. `/execute` triggers `/tdd` on >=1 behavioral bullet.
- Bullets are criteria (observable behavior, stable); tests are evidence (revisable).
- Changing the test is free; changing the behavior is a scope change to surface to the user.
- Conditional-scope = two bullets: `[behavioral]` in-scope action implemented + `[governance]`
  deferral/superseded documented with evidence and the issue left open.
