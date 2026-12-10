# Scope and evidence for an engineering brief

## Keep the requested outcome intact

Trace each proposed change, inventory entry and criterion to the user story, an explicit constraint, or a prerequisite shown by code, a direct contract or a reproduced failure. Remove items that lack that trace. A tracker item, review suggestion, neighboring defect, speculative risk or future need may inform the brief but does not authorize additional work. Mention adjacent work only if a short exclusion prevents confusion.

For a broad or parent request, explain the component slices, dependencies and sequence before selecting an implementation slice. Identify which slices are actionable and which need investigation or child briefs. Do not substitute the easiest first step for the requested outcome.

Use inventory entries in this form:

```text
- `<repo-relative/path>` - <reason this file changes or directly constrains, calls or verifies the slice>
```

Include direct types, schemas and configuration where they govern the change. Omit the exploration trail, broad neighboring directories, transitive consumers and speculative touchpoints. In the plan keep child boundaries and dependencies without duplicating the behavior list.

## Investigate at the depth of the claim

Trace consequential behavior from the real entry point through helpers to the state change or visible outcome. Check transaction ownership, identity resolution, reload or cache boundaries, and installed entry points when the proposal depends on them. Record the repository revision and relevant differences in worktree or deployed state near the evidence. Cite the decisive implementation with repo-relative paths and lines. Recheck affected claims before reusing a brief when code or assumptions change.

For lifecycle, multiple data sources or persisted state, use a compact scenario list or table in the Problem Statement. Include relevant starting states, transitions, observable outcomes and fallbacks or refusals. Include loss of a previously valid condition when relevant. Check the plan and criteria against the scenarios. Avoid unrelated edge cases and prescriptive test mechanics. Identify direct verification seams, existing coverage and meaningful regression risk without manufacturing test scope.

Use the main author for routine code, contract, test and configuration reads. Delegate focused read-only recon only when independent investigation can materially affect the result or parallel isolation is useful. Do not create a seat just to format prose or an inventory. Follow the shared model policy linked from [Tech Briefing](../SKILL.md#inspect-the-slice).

If earlier decisions may change the slice, make a focused history search. Use a dedicated history-research agent where breadth or isolation improves the result. Record consequential findings in Related Documents. Skip the history pass when it cannot affect the brief.

## Handle uncertainty

Separate observations, supported inferences and unknowns. For an unresolved cause or approach, bound each unknown, say why it matters, name the cheapest decisive observation, and stop the diagnostic plan at the resulting decision point. Keep actual discovery as a tagged recon outcome. Do not invent a cause or design to fill the brief.

When the operator is unavailable, make a supported choice within the requested scope if possible. Record the rationale, assumptions, material alternatives and what would warrant revisiting it. An unanswered preference alone should not block the brief. Honor decisions explicitly reserved for the operator and preserve unresolved factual questions as bounded investigation.
