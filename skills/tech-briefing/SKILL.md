---
name: tech-briefing
description: "Author a bounded, code-grounded engineering brief to /tmp/<slug>-briefing.md for a problem apparent from conversation or a tracker issue. Produces a scoped file inventory, an implementation or diagnostic plan, and one verification-mode-tagged behavior list ready to become a bloon done_when. Use when user says /tech-briefing, write a technical brief, brief this, deep-dive this problem, scope this engineering work, or when /shadow needs a brief."
---

# Tech Briefing Skill

Author the minimum sufficient engineering brief for the problem the operator actually presented. The brief is the canonical reasoning artifact a bloon shadow attaches `--primary`; its single `## Behavior list` is the source for the shadow's `done_when`.

This skill is standalone: invoke it directly, or `/shadow` invokes it as its authoring step. It does not create a bloon shadow, write implementation code, run implementation tests, or mutate an external tracker. It writes one artifact and returns its path plus the artifact's tagged behavior bullets.

## Trigger phrases

- "/tech-briefing" or "/tech-briefing PROJ-XXXX"
- "write a technical brief"
- "brief this" / "brief this problem"
- "deep-dive this problem"
- "scope this engineering work"
- Invoked by `/shadow` as its authoring step

## Scope contract

Start by writing one sentence that identifies who benefits, what they do or see, and how they notice the result. Record the operator's explicit outcome and constraints, then argue against doing or broadening the work. A tracker item, reviewer suggestion, neighboring defect, or plausible future need is evidence to assess, not authorization to add scope.

Match the breadth the operator requested before choosing an implementation slice. For an explicitly broad outcome or parent issue, explain the component slices and their dependency order. Identify which are ready for implementation and which need further investigation or child briefs. Do not silently substitute the easiest first step for the requested outcome.

Every proposed change and every behavior-list criterion must trace to at least one of:

- the user story or requested outcome;
- an explicit constraint; or
- a prerequisite demonstrated by inspected code, a direct contract, or a reproduced failure.

Keep that traceability visible in the prose. Put adjacent ideas in a short out-of-scope statement when mentioning them prevents ambiguity; otherwise omit them. Do not convert speculative risks, cleanup opportunities, or reviewer preferences into implementation work.

Read the relevant code before making code claims. Cite repository-relative paths and line numbers for root-cause, contract, and caller claims. Distinguish observed facts, supported inferences, and unknowns.

When the operator is unavailable, use best judgment to choose a supported direction within the requested outcome and continue the brief. Record the choice, rationale, material assumptions, and relevant alternatives not yet pursued; say what would warrant revisiting it. An unanswered preference alone should not block the brief. Honor decisions the operator explicitly reserved, and preserve unresolved factual questions as bounded investigation rather than inventing answers.

## Preconditions

Before authoring, verify:

1. There is a problem to brief, from a referenced tracker issue or the current conversation.
2. The relevant codebase is reachable.
3. A short kebab-case slug can be derived from the issue ID or problem.

If an external tracker is referenced, read it without modifying it. Working notes belong in the brief or eventual bloon shadow unless the current user explicitly requests a tracker write.

## Investigation depth

Use the main author for routine work. Inspect code, contracts, callers, tests, and configuration inline when that is sufficient. Delegate read-only recon only when independent investigation can materially change the brief or when parallel isolation is useful. Do not create a seat merely to format an inventory or prose.

Trace consequential behavior from its entry point through the helpers to the state change or visible result. Verify any transaction ownership, identity resolution, cache or reload boundary, and installed execution path the proposal relies on. Cite the decisive implementation rather than inferring behavior from names or interfaces.

For behavior involving lifecycle, multiple data sources, or persisted state, use a compact scenario table or list in the Problem Statement. Cover meaningful starting states, transitions, expected results, and fallback or refusal, including loss of a previously valid condition when relevant. Check the plan and behavior list against these scenarios without inventing unrelated edge cases or prescribing test mechanics.

Use conversation-history search when prior work or decisions plausibly affect the requested slice. Delegate to the existing history-research agent only when the search benefits from breadth or isolation; otherwise perform the focused history check directly. If history cannot affect the answer, skip it. Record material findings or decision constraints in `Related Documents`; do not add a ceremonial "no results" entry.

When the root cause or solution is not established, produce an honest diagnostic brief. Bound each unknown, explain why it matters to the requested outcome, name the cheapest observation that would settle it, and stop the plan at the resulting decision point. Do not invent a root cause or complete design to fill a template.

## Output

Write one file: `/tmp/<slug>-briefing.md`. Use these sections in order:

Record the inspected repository revision and any relevant dirty-tree or deployed-state difference alongside the evidence. When reusing a brief after material changes to its cited code or assumptions, recheck the affected claims before carrying the plan forward.

1. **Executive Summary** - two to four sentences covering the user-visible problem, the bounded implementation direction or diagnostic objective, expected blast radius, and what the next reader can proceed with: implementation, a named investigation, or child briefs.
2. **Problem Statement** - the user story, observable problem, explicit constraints, and evidence. State a root cause only when established; otherwise state bounded unknowns and the observations needed to resolve them.
3. **Proposed Slice** - the minimum changes justified by the requested breadth, or the bounded diagnostic steps and decision point. Include a counter-argument, any material judgment calls and alternatives not yet pursued, and adjacent work that must be explicitly excluded.
4. **File Inventory** - expected changed/created files and only the direct contracts, callers, configuration, and verification seams needed for this slice.
5. **Implementation Plan** - ordered, file-specific implementation steps, or ordered recon steps followed by the decision the evidence enables. For parent work, identify child boundaries and dependencies without duplicating the canonical behavior list. This section is the input to `bloon decompose`'s coaching packet, which points the planning agent at it by heading: keep the heading `## Implementation Plan` (or `## Diagnostic Plan`), and write each step so it maps to one work unit (one concern, one session's deliverable) with its files, its dependencies on earlier steps, any decision the operator must make first, and how it is proven.
6. **Dependencies / Risks** - real coupling, sequencing constraints, blast radius, meaningful uncertainty, and blocking dependencies. Do not pad with generic risks.
7. **Related Documents** - only prior briefs, issues, decisions, and history findings that materially constrain or explain the slice.
8. **Behavior list** - the sole canonical hand-off block described below.

## File Inventory

Include:

- every file expected to be modified or created;
- direct contracts, types, schemas, or configuration governing those changes;
- direct callers or dependencies whose behavior constrains the slice; and
- existing or expected verification surfaces needed to prove the criteria.

Do not list every file read during exploration, broad neighboring directories, transitive consumers, or speculative future touchpoints. A file belongs only when its role in changing, constraining, calling, or verifying the selected slice can be stated directly.

Format each entry as:

```text
- `<repo-relative/path>` - <why this file changes or directly constrains/calls/verifies the slice>
```

## Behavior list (canonical hand-off)

End the artifact with exactly one `## Behavior list`. Its bullets are the criteria handed to `/shadow` and `/execute`; do not duplicate them in a second `done_when` subsection or fenced block. Return these same bullets verbatim to the caller as the paste-ready `done_when` text.

Use [`../shadow/references/verification-modes.md`](../shadow/references/verification-modes.md) as the source of truth for tag syntax, criterion-versus-evidence semantics, behavioral intent submodes, conditional-scope splitting, and downstream routing. Do not restate its taxonomy here.

Each bullet must:

- contain one observable outcome or closure obligation and exactly one canonical verification tag;
- be stable across an implementation pivot rather than naming a particular test or technique;
- trace to the user story, an explicit constraint, or a demonstrated prerequisite; and
- preserve uncertainty as a bounded `[recon]` criterion when discovery is the actual deliverable.

The list must cover the requested outcome and implementation-critical preservation, structural, manual, hygiene, recon, or governance obligations. It must not absorb adjacent reviewer ideas or hypothetical improvements.

## Tests are referenced, not specified here

Name the direct verification seams and applicable project gates, but do not prescribe test mechanics, framework choice, or red/green/refactor procedure. Test authoring happens through `/execute`'s normal implementation path or `/tdd` only when the user explicitly requests TDD. Preserve existing coverage and state meaningful regression risk without manufacturing new test scope.

## Algorithm

1. **Resolve the subject.** Read the request or referenced issue read-only. Write the user story, requested breadth, outcome, constraints, and counter-argument before exploring solutions.
2. **Inspect the direct slice.** Record the evidence baseline and trace the consequential paths through their effects. Follow only the contracts, callers, and verification seams needed to establish behavior, root cause, and blast radius. Cite the decisive code.
3. **Resolve material unknowns.** Use focused recon and, when prior decisions can affect the result, focused history. Apply the best-judgment guidance when the operator is unavailable. Delegate only when doing so materially improves breadth, isolation, or latency.
4. **Choose the honest brief type.** If evidence establishes a bounded solution, propose it. Otherwise write bounded diagnostic steps and a decision point.
5. **Draft and scope-check.** Write the eight sections and check relevant scenarios and transitions. For each proposed change, inventory entry, and criterion, identify its trace to the story, constraint, or demonstrated prerequisite; remove anything that lacks one.
6. **Return.** Print the artifact path, its single behavior-list block verbatim as paste-ready `done_when` text, and a concise summary of readiness, selected scope, file count, material judgment calls or unknowns, blocking dependencies, and any history finding that changed the result.

## Output budget

Do not dump the full brief inline. Return only the path, the behavior-list bullets, and a short summary sufficient for the operator to judge scope and uncertainty.
