# Model and subagent policy (ready skill family)

Canonical model-routing policy for delegated seats in the `/ready`, `/tech-briefing`, `/tdd`,
and `/execute` skills. Dated 2026-12-11.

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
| History sweep | a dedicated conversation-history research agent (its own model, plugin-managed) |

## Configured design seat

Resolve design with `bloon execute-settings --json`. A `design` setting with source `project` or
`user` takes precedence over the writer guidance above, the main-author default and the split caveat
below. Use the selected `model` alias, even when it matches the default, or the selected `workflow`,
even when it runs as a native subagent on a costly model. If the runtime cannot provide the
selection, pause that design route and report the setting and its source. Never substitute another
model or inline design.

For `/tech-briefing` the configured seat or workflow writes the whole brief, its done_when and the
proposed work units. For `/execute` it writes the design specification. It must not implement,
change the repository, mutate the tracker, approve its own work, or invoke `/ready`,
`/tech-briefing` or `/execute`. The orchestrator hands over the inputs, spot-checks claims, sends
factual errors back to the seat and persists what it returns without rewriting it. With source
`default`, `/tech-briefing` designs and writes inline and `/execute` uses its bundled design agent
with `opus`.

## Per-skill assignment (skills 1-4)

| Skill | opus seats (writers) | cheaper seats (readers/verifiers) |
|---|---|---|
| `/tech-briefing` | none by default; the main author designs and writes the brief. A configured design setting makes that seat or workflow the brief's author, and the main session only orchestrates | optional codebase recon; optional history research when prior decisions can materially affect the result |
| `/tdd` | red agent (writes tests), green agent (writes impl), refactor agent (edits code) | red verifier, reviewer, risk-review (sonnet) |
| `/ready` | orchestrator (main thread); delegates the brief to `/tech-briefing` and never rewrites it | recon reads; no separate writer or design seat of its own |
| `/execute` | impl-agent per the `implementation` setting and design-agent per the `design` setting (both default `opus`); routes behavioral work to `/tdd` only on explicit user opt-in | research-agent, audit-agent (sonnet, pre-existing) |

Skills that delegate use this file as their shared routing rationale. A skill may impose stronger
write-isolation requirements for correctness, but it must not turn this table into fixed ceremony.

## The split caveat (from agent-behavior.md)

Only split work into a NATIVE subagent when the work is genuinely parallel or needs main-context
isolation AND it routes to a cheaper model. Native subagents re-inject the full system prompt and
all MCP tool schemas on every turn, which routinely multiplies token cost roughly 10x. Do not
spawn a subagent merely to "organize" work that the main agent could do inline. The wins in this
family come from (a) parallel read fan-out on cheaper models and (b) `/tdd`'s write-scope
isolation (a correctness need, not a cost one). Simulated subagents (slash-command skills run in
the main agent) are unaffected by this caveat. A [configured design seat](#configured-design-seat)
is exempt.
