# Design seat for an engineering brief

Use this procedure when [Tech Briefing](../SKILL.md#route-the-design) resolves a `design` setting from the project or user configuration. That setting takes precedence over the writer guidance and split caveat in the [shared model policy](../../ready/references/model-policy.md#configured-design-seat).

## Select the seat

- `model: <alias>` requests one fresh design seat with that alias.
- `workflow: <skill or document>` replaces the seat with that skill or document under the same inputs, limits and return obligations. Resolve a skill name through the runtime. Resolve a project-sourced relative document from the project root. A user-sourced workflow must name a runtime skill or an absolute or home-relative (`~/`) document. Refuse a user-sourced relative path and report it.

If the runtime cannot provide the selected model or workflow, pause the design and report the setting and its source. Do not substitute inline design or another seat. See [execution workflow settings](../../../docs/configuration.md#execution-workflows).

## Hand off the evidence

Give the seat or workflow:

1. The resolved subject, requested outcome, breadth, constraints and any reason to avoid or limit the work.
2. The owning checkout, the inspected revision and material differences in the dirty tree or deployed state.
3. The relevant source paths and the evidence gathered so far, marked observed, inferred or unknown.
4. For a revision, the current brief and what changed.

Require a proposed design or bounded diagnostic direction, material alternatives, risks, a file inventory and proposed acceptance criteria. If the seat or workflow is read-only, save its returned proposal at `/tmp/<slug>-design.md`. The proposal is working input. Never attach it or return it as a second brief.

## Limit its authority

The seat or workflow may read the checkout and the supplied evidence. It must not write implementation code, mutate the tracker or Bloon, write the canonical brief, approve its own design, or invoke Ready, Tech Briefing or Execute. Any review Ready requires stays with the resolved review workflow.

## Verify and synthesize

Treat the proposal as claims to check. Verify each consequential path, line, caller, contract and premise against the owning checkout at the inspected revision. Correct or drop a claim that fails and record what remains open as unknown. Commission a fresh seat only when verification invalidates the direction itself.

Write the canonical brief at `/tmp/<slug>-briefing.md` as [Tech Briefing](../SKILL.md#write-the-brief) specifies. Derive the behavior list from the verified direction and the user story. Proposed criteria are suggestions, not accepted bullets.
