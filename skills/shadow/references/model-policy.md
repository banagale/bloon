# Model and subagent policy (shadow skill family)

Canonical model-routing policy for delegated seats in the `/shadow`, `/tech-briefing`, `/tdd`,
and `/execute` skills. Dated 2026-08-08.

## Policy

The main author handles work by default. Create a subagent seat only when parallelism, context
isolation, or independent review can materially affect the result. When a skill does delegate, use
the following routing policy; it is not a requirement to create each listed kind of seat.

Any delegated seat that writes code or product artifacts uses **opus**. Delegated seats that only
read, verify, classify, or recon use a cheaper model (sonnet, or haiku for the most mechanical
work).

| Work the seat does | Model |
|---|---|
| Writes code, tests, or a product artifact (impl, red tests, green code, refactor edits, brief synthesis) | **opus** |
| Reads / verifies / classifies / recon (codebase search, test-run verification, review, risk scan, inventory formatting) | sonnet (haiku for the most mechanical) |
| History sweep | the existing `query:contextify-researcher` agent (its own model, plugin-managed) |

## Per-skill assignment (skills 1-4)

| Skill | opus seats (writers) | cheaper seats (readers/verifiers) |
|---|---|---|
| `/tech-briefing` | none required; the main author writes the brief | optional codebase recon; optional history research when prior decisions can materially affect the result |
| `/tdd` | red agent (writes tests), green agent (writes impl), refactor agent (edits code) | red verifier, reviewer, risk-review (sonnet) |
| `/shadow` | orchestrator (main thread); delegates writing to `/tech-briefing` | recon reads; no separate writer seat of its own |
| `/execute` | impl-agent, design-agent (opus, pre-existing); routes behavioral work to `/tdd` only on explicit user opt-in | research-agent, audit-agent (sonnet, pre-existing) |

Skills that delegate use this file as their shared routing rationale. A skill may impose stronger
write-isolation requirements for correctness, but it must not turn this table into fixed ceremony.

## The split caveat (from agent-behavior.md)

Only split work into a NATIVE subagent when the work is genuinely parallel or needs main-context
isolation AND it routes to a cheaper model. Native subagents re-inject the full system prompt and
all MCP tool schemas on every turn, which routinely multiplies token cost roughly 10x. Do not
spawn a subagent merely to "organize" work that the main agent could do inline. The wins in this
family come from (a) parallel read fan-out on cheaper models and (b) `/tdd`'s write-scope
isolation (a correctness need, not a cost one). Simulated subagents (slash-command skills run in
the main agent) are unaffected by this caveat.
