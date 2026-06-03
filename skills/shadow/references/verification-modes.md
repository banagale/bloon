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
- Exactly one tag per bullet. If a bullet seems to need two, it is two outcomes; split it. The one
  documented exception is the conditional-scope pattern (Section 5), where a single bullet carries
  a behavioral outcome plus a governed deferral fallback.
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

## 5. The conditional-scope escape-hatch bullet

Some outcomes are not purely test-demonstrable: a control may turn out to be out of scope, blocked,
or superseded mid-implementation. The idiomatic mechanism is the conditional-scope bullet, which
pairs a behavioral outcome with a governed deferral fallback:

```
- [behavioral] Each visible action is implemented, OR documented as deferred/superseded with
  evidence and the issue left open.
```

Semantics:
- The primary clause is behavioral and routes to `/tdd` when the action is implemented.
- The fallback clause is a governance obligation: if the action is not implemented, the deferral
  must be **documented with evidence** (why it is deferred or superseded) and the issue must be
  **left open** so the obligation is not silently dropped.
- This is the codified way to close a bullet whose outcome may legitimately be "not built this
  pass" without lying about it being done. It is already idiomatic in the shadow corpus; this
  document names the pattern rather than inventing it.

A conditional-scope bullet is the one sanctioned case of a single bullet carrying two modes
(behavioral + governance). Both gates apply: the test gate for the implemented path, the
evidence/closure gate for the deferred path.

## 6. Worked example

Real multi-bullet `done_when` from shadow px-1683 (report view report-toolbar actions), each
bullet classified by mode, gate, and `/tdd` routing.

| Bullet | Mode | Gate | Routes to /tdd? |
|--------|------|------|-----------------|
| Reference behavior is reconfirmed for Copy, Download, Share, Export, Pin to dashboard, Filter, and Group-by state. | recon/decision | Brief artifact / recorded reconfirmation note | No |
| Each visible action is implemented, disabled in the correct reference state, or removed. | behavioral + conditional-scope | `/tdd` for the implemented/disabled-state path; evidence/closure gate for the deferred path | Yes (behavioral clause) |
| Share/export/pin-to-dashboard reuse existing report view primitives where applicable. | behavioral | `/tdd` red/green over the wired actions | Yes |
| PROJ-321 Group-by behavior is reproduced against populated data and query mode before fixing. | recon/decision, then behavioral | Recorded reproduction first (recon), then `/tdd` once the behavior is being fixed | The recon clause: No. The subsequent fix: Yes. |
| Automated tests, manual LLM inspection, and final interactive QA cover all visible result toolbar actions. | behavioral + manual/visual | `/tdd` for automated coverage; interactive-qa-script + LLM inspection for the manual coverage | Yes (automated clause); manual clause routes to the QA/inspection gate |

Reading: of five bullets, the behavioral content of three routes to `/tdd`; one is pure recon; one
is recon-then-behavioral; two carry an additional non-test gate (conditional-scope governance,
manual/visual inspection). A naive "every bullet is a test" reading would have written red tests for
the recon and manual bullets, which have no behavior to assert, and would have dropped the deferral
governance entirely. Classifying first routes each clause to the gate that can actually prove it.

## Quick reference

- Six modes: behavioral, static/structural, manual/visual, recon/decision, hygiene/naming,
  governance. Exactly one per bullet (conditional-scope is the documented exception).
- Only `[behavioral]` bullets route to `/tdd`. `/execute` triggers `/tdd` on >=1 behavioral bullet.
- Bullets are criteria (observable behavior, stable); tests are evidence (revisable).
- Changing the test is free; changing the behavior is a scope change to surface to the user.
- Conditional-scope bullet = implement OR document deferral/superseded with evidence and leave the
  issue open.
