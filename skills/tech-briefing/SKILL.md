---
name: tech-briefing
description: 'Use for "write a technical brief" or "scope this engineering work". Write a code-grounded brief with a tagged behavior list.'
---

# Tech Briefing

Resolve the subject from the request or its exact tracker issue. Start with one sentence naming who benefits, what they do or see, and how they notice the result. Record the requested outcome, breadth, constraints and a reason to avoid or limit the work before considering a solution.

Use this skill for an implementation or diagnostic brief, either standalone or when [Ready](../ready/SKILL.md) needs a brief. Produce one brief. Do not create or edit a Bloon task, write implementation code, run implementation tests, or mutate the tracker. Read a referenced issue and relevant comments or state through read-only lookup. Explicitly requested tracker writes are separate from briefing.

## Inspect the slice

Verify the subject and codebase are available and derive a short kebab-case slug. Read the decisive code, contracts, callers, configuration and verification seams before making a claim. Record the inspected revision and material differences in the dirty tree or deployed state. Cite repo-relative paths and line numbers. Explain which claims are observed, inferred or still unknown.

With a configured design seat (below), the seat does this inspection and the caller only gathers the subject, constraints and pointers for it. Choose implementation steps only when the evidence supports a direction. If cause or approach is unresolved, bound the diagnostic work and stop the plan at the decision those observations enable. Read [scope and evidence](references/scope-and-evidence.md) for traceability, stateful scenarios, parent work, evidence gaps, or a focused code or history investigation. For materially useful delegation use the [shared model policy](../ready/references/model-policy.md).

## Route the design

A new brief needs design work, as does a revision that changes the direction, slice or plan. Editorial fixes and in-scope review fold-ins that keep the direction do not. Before drafting that design, run `bloon execute-settings --json` from the owning checkout, surface any warnings and read `design` and its `source`. This is the single design resolution point for standalone and Ready-driven briefs, whether or not review follows. If the settings cannot be read, report the failure and stop rather than assuming the default.

- With `source: default`, the main author designs and writes the brief inline.
- With `source: project` or `user`, the selected `model` or `workflow` writes the whole brief, implementation plan included, its done_when and the proposed work units, even when the alias matches the default. Follow the [design seat procedure](references/design-seat.md). If the selection is unavailable or refused, pause and report the setting and its source. Never fall back to inline design.

With a design seat, the main session only orchestrates. It hands over the inputs, spot-checks a few consequential claims and sends factual errors back to the seat. It never rewrites or re-synthesizes the brief.

## Write the brief

The author, inline or the design seat, writes `/tmp/<slug>-briefing.md` with these eight level-two sections in order:

1. **Executive Summary**. In two to four sentences describe the user-visible problem, the bounded direction or diagnostic objective, expected impact, and what can proceed.
2. **Problem Statement**. State the user story, observed behavior, constraints and evidence. For facts needed to resume or verify the work, prefer the issue itself, its attachments or versioned sources over temporary paths. Drafts and intermediate evidence can stay in /tmp. Give the established cause or the bounded unknowns and observations needed.
3. **Proposed Slice**. Match the requested breadth with the minimum justified changes or a bounded diagnosis. Include a counter-argument, material judgment calls, alternatives still open and exclusions needed to prevent ambiguity.
4. **File Inventory**. List every expected edit or creation and only the direct contracts, callers, configuration and verification seams. For each, give a repo-relative path and its role.
5. **Plan**. Use exactly one literal heading, `## Implementation Plan` or `## Diagnostic Plan`, so Bloon's coaching packet can point to it. Write ordered, file-specific, session-sized deliverables with their dependencies, any operator decision required first, and what proves them. For parent work identify child boundaries and order. For diagnosis, name the decision at the end.
6. **Dependencies / Risks**. State real coupling, order, impact, material uncertainty and blockers. Omit generic risks.
7. **Related Documents**. Include only materially relevant decisions, issues, briefs or history findings.
8. **Behavior list**. Finish with exactly one `## Behavior list` and one canonical tag per bullet. Leave the block in this section only.

Use the [canonical verification modes](../ready/references/verification-modes.md) to classify outcomes, separate evidence from criteria, split conditional scope and route proof. Each proposed change and criterion must follow from the user story, a constraint or a demonstrated prerequisite. Cover the requested outcome and the implementation-critical preservation, static, manual, recon, hygiene and governance obligations that apply. Use a bounded recon criterion when discovery is the deliverable. Name direct verification seams and project gates without prescribing test mechanics or a test framework. Test authoring belongs to Execute.

## Return the handoff

Check that the brief covers the requested scope, includes the literal plan and final behavior headings, and has one tag per outcome. Recheck affected evidence before reusing a brief after material source or assumption changes. Return the file path (and, from a design seat, its done_when and plan paths) and the exact behavior-list bullets verbatim, followed by a concise summary of readiness, scope, file count, the design route and its source, material choices or unknowns, blocking dependencies and any history finding that changed the result. Do not paste the full brief or duplicate the bullet block.
