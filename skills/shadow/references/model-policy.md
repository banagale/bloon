# Model and subagent policy (shadow skill family)

Canonical model-routing policy for the `/shadow`, `/tech-briefing`, `/tdd`, and `/execute`
skills. Dated 2026-06-03.

## Policy

Any subagent seat that WRITES code or product artifacts uses **opus**. Seats that only read,
verify, classify, or recon use a **cheaper model** (sonnet, or haiku for the most mechanical
work). Writing is where model quality pays off; reading and checking do not need the top tier.

| Work the seat does | Model |
|---|---|
| Writes code, tests, or a product artifact (impl, red tests, green code, refactor edits, brief synthesis) | **opus** |
| Reads / verifies / classifies / recon (codebase search, test-run verification, review, risk scan, inventory formatting) | sonnet (haiku for the most mechanical) |
| History sweep | the existing `query:contextify-researcher` agent (its own model, plugin-managed) |

## Per-skill assignment (skills 1-4)

| Skill | opus seats (writers) | cheaper seats (readers/verifiers) |
|---|---|---|
| `/tech-briefing` | synthesizer (writes the brief) | codebase recon (sonnet), inventory formatter (haiku); history sweep via `query:contextify-researcher` |
| `/tdd` | red agent (writes tests), green agent (writes impl), refactor agent (edits code) | red verifier, reviewer, risk-review (sonnet) |
| `/shadow` | orchestrator (main thread); delegates writing to `/tech-briefing` | recon reads; no separate writer seat of its own |
| `/execute` | impl-agent, design-agent (opus, pre-existing); routes behavioral work to `/tdd` only on explicit user opt-in | research-agent, audit-agent (sonnet, pre-existing) |

Each of those skills states its own model plan in its `SKILL.md`; this file is the shared
rationale they point to.

## The split caveat (from agent-behavior.md)

Only split work into a NATIVE subagent when the work is genuinely parallel or needs main-context
isolation AND it routes to a cheaper model. Native subagents re-inject the full system prompt and
all MCP tool schemas on every turn, which routinely multiplies token cost roughly 10x. Do not
spawn a subagent merely to "organize" work that the main agent could do inline. The wins in this
family come from (a) parallel read fan-out on cheaper models and (b) `/tdd`'s write-scope
isolation (a correctness need, not a cost one). Simulated subagents (slash-command skills run in
the main agent) are unaffected by this caveat.
