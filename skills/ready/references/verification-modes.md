# Verification modes and done_when semantics

This is the canonical tag and routing contract for Tech Briefing, Ready, Execute and TDD. Classify each criterion by the evidence that can establish it. A definition can include all six modes, and only the behavioral mode calls for a behavioral test.

## Verification-mode taxonomy

| Mode | What it describes | Verification gate |
|---|---|---|
| Behavioral | Observable behavior such as a backed control, payload, persisted effect, navigation or state transition | Implementation plus a scoped runnable test for new or updated behavior, or the green preservation gate below |
| Static or structural | Code shape such as a required export, type, removed stub or forbidden pattern | Static analysis over the diff or tree, such as search, lint, unused-code analysis or type checks |
| Manual or visual | An outcome requiring inspection of the running surface, such as layout, reference fidelity or an interactive flow | Interactive QA script and model inspection of the live surface |
| Recon or decision | Investigation, reproduction, a confirmed contract or a recorded decision | Brief, decision note or Bloon comment recording the result |
| Hygiene or naming | Naming and leakage obligations on a product or client-facing artifact | Reference-app naming and private-path or leakage scans over the changed artifacts |
| Governance | Evidence capture, documented deferral, closure or a filed and linked follow-up | Verify the evidence or closure artifact exists and is linked |

For performance and migration criteria, distinguish runtime behavior, a static budget or schema shape, and a recorded evidence obligation. For examples and proof routes, open verification cases from [Ready](../SKILL.md#brief-review-and-prepare).

## Tag syntax and derivation

One observable criterion or obligation per bullet. Put exactly one bracketed mode tag at the start of the bullet:

```text
- [behavioral:new] <new observable behavior or a newly covered bugfix path>
- [behavioral:update] <intentional change to behavior an existing test already covers>
- [behavioral:preserve] <existing behavior that must survive a refactor or move>
- [static] <structural fact>
- [manual] <outcome requiring inspection of the running surface>
- [recon] <investigation or decision deliverable>
- [hygiene] <naming or leakage obligation>
- [governance] <evidence, closure or follow-up obligation>
```

If a bullet seems to need two tags, split the outcomes. Prefer explicit behavioral submodes. Use bare `[behavioral]` only for legacy compatibility or an existing task whose tag style is intentionally unchanged.

The tagged `## Behavior list` in the technical brief is the authoring handoff. For a new definition, Ready carries it into the task's existing `done_when` field verbatim, classifying missing tags in older briefs. Preserve accepted criteria as described in the task preparation reference linked from Ready. Use one behavior list and the existing field without a duplicate handoff file.

## Routing

Ready classifies the criteria and hands them off without implementing code or running TDD. Execute routes each item by its tag:

- `[behavioral:new]` uses the implementation route and a scoped behavioral test by default.
- `[behavioral:update]` uses the implementation route and a scoped, updated-contract test by default.
- `[behavioral:preserve]` uses the implementation route and the green gate. Keep existing tests green and check inventory, test counts and preserved assertions. New tests and assertion edits are forbidden unless the task explicitly changes scope. Include proof matched to the artifact even when the criterion does not name it. A test move can compare normalized test bodies and assertions as a multiset. A code refactor needs a behavior comparison. A green run alone cannot establish preservation.
- Legacy bare `[behavioral]` takes the new-behavior path unless Execute's preservation guard detects refactor or preservation signals. In that case use the green gate.
- Static, manual, recon, hygiene and governance each use their own gate from the taxonomy. They never produce a new red test.

Only new and update behavior can route to TDD, and only when the user's **current request** explicitly calls for TDD, test-first implementation or red/green/refactor. Tags, briefs, task content and project rules do not authorize TDD. Even when TDD was requested, a task with no eligible behavior stays on Execute's normal implementation and other verification gates.

## Criterion and evidence

The criterion records what the user can do or observe, or what obligation must be met. The evidence is the runnable test, inspection, search, measurement or recorded decision that establishes it. Keep implementation techniques and test names in the evidence or plan. A criterion should still express the same goal if the implementation or verification technique changes.

## Discovery pivots

If the same observable outcome is still the goal, proceed with a different approach or proof without approval. If discovery shows the outcome is wrong or infeasible, describe what changed, the proposed `done_when` edit and why. Wait for user approval before proceeding with the changed scope. Never rewrite the criterion silently to match the implementation.

## Conditional scope

Split conditional work into a `[behavioral:new]` bullet for the in-scope outcome and a separate `[governance]` bullet for deferral. Prove implemented behavior with the behavioral gate. If work is deferred or superseded, document why with evidence and leave the issue open. Exactly one tag per bullet still applies.
