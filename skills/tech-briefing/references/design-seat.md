# Design seat for an engineering brief

Use this procedure when [Tech Briefing](../SKILL.md#route-the-design) resolves a `design` setting from the project or user configuration. That setting takes precedence over the writer guidance and split caveat in the [shared model policy](../../ready/references/model-policy.md#configured-design-seat). The seat writes the complete brief. The main session orchestrates and never rewrites it.

## Select the seat

- `model: <alias>` requests one fresh design seat with that alias.
- `workflow: <skill or document>` replaces the seat with that skill or document under the same inputs, limits and return obligations. Resolve a skill name through the runtime. Resolve a project-sourced relative document from the project root. A user-sourced workflow must name a runtime skill or an absolute or home-relative (`~/`) document. Refuse a user-sourced relative path and report it.

If the runtime cannot provide the selected model or workflow, pause the design and report the setting and its source. Do not substitute inline design or another seat. See [execution workflow settings](../../../docs/configuration.md#execution-workflows).

## Hand off the inputs

Give the seat or workflow:

1. The resolved subject, requested outcome, breadth, constraints, any reason to avoid or limit the work, and the operator's recorded decisions.
2. The owning checkout, the task ID or tracker ref to read, and pointers to the relevant code and docs. Do not pre-design.
3. The paths of [Tech Briefing](../SKILL.md), the [verification modes](../../ready/references/verification-modes.md) and the [plan schema](../../../docs/decompose.md#plan-schema).
4. For a revision or correction, the current brief and what changed or what to correct.

Require three files in the seat's output folder:

- `brief.md`: the complete brief as [Tech Briefing](../SKILL.md#write-the-brief) specifies, with the current code cited by `path:line`, the design, the literal plan heading, decisions for the operator with a recommendation each, risks and the final tagged `## Behavior list`.
- `done_when.md`: the behavior-list bullets verbatim.
- `plan.json`: the proposed work units in the plan schema, with `items` as 1-based behavior-list numbers and `basis.items_hash` left for the caller. A small, step-shaped task may omit it and say why.

The output folder sits under `/tmp/<slug>/`.

## Limit its authority

The seat or workflow may read the checkout and the supplied inputs and write only its output folder. It must not write implementation code, change the repository, mutate the tracker or Bloon, approve its own brief, or invoke Ready, Tech Briefing or Execute. Any review Ready requires stays with the resolved review workflow.

## Check and return

Spot-check a few consequential paths, lines, callers and premises against the owning checkout. Send each factual error back to the seat to correct in a fresh run that lists it. Never edit the brief yourself.

Copy the files unchanged to `/tmp/<slug>-briefing.md`, `/tmp/<slug>-done-when.md` and `/tmp/<slug>-plan.json`. Surface the brief's operator decisions in the return.
