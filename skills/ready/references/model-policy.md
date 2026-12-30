# Model and subagent policy (ready skill family)

Canonical model-routing policy for delegated seats in the `/ready`, `/tech-briefing` and
`/execute` skills. Dated 2026-12-11.

## Policy

The main author handles work by default. Create a subagent seat only when parallelism, context
isolation, or independent review can materially affect the result. Use this guidance when choosing
a route.

| Work the seat does | Routing guidance |
|---|---|
| Settles a design or synthesizes a brief | Strong model |
| Implements localized, settled work with reproducible checks | Cheaper model, such as sonnet |
| Implements unclear, cross-cutting or security work | Strong model, such as opus |
| Searches code, checks test results or classifies inputs | Cheaper model, such as sonnet or haiku for mechanical work |
| Reviews a substantive diff against the criteria | Fresh strong reviewer through the applicable review route |
| History sweep | a dedicated conversation-history research agent (its own model, plugin-managed) |

## Execution routing

Before dispatch, read the resolved [execution settings](../../../docs/configuration.md#execution-workflows)
with `bloon execute-settings --json`. For design and implementation, `model`
selects an alias for the bundled agent and `workflow` selects a skill or document.
`review.workflow` selects the review procedure, where any reviewer model choice
belongs. Execute uses the resolved implementation route for every dispatch,
including fixes and retries. Within Execute, apply [Claude availability fallback](../../execute/SKILL.md#claude-availability-fallback)
when a Claude seat is unavailable. If the resulting route cannot safely handle a unit, pause
for an explicit routing decision.

## Configured design seat

Resolve design with `bloon execute-settings --json`. A `design` setting with source `project` or
`user` takes precedence over the writer guidance above, the main-author default and the split caveat
below. Use the selected `model` alias, even when it matches the default, or the selected `workflow`,
even when it runs as a native subagent on a costly model. If the selection is unavailable,
only Execute may apply the Claude fallback above to a model seat. Tech Briefing and unavailable
named workflows pause and report the setting and its source. Keep design work delegated.

For `/tech-briefing` the configured seat or workflow writes the whole brief, its done_when and the
proposed work units. For `/execute` it writes the design specification. It must not implement,
change the repository, mutate the tracker, approve its own work, or invoke `/ready`,
`/tech-briefing` or `/execute`. The orchestrator hands over the inputs, spot-checks claims, sends
factual errors back to the seat and persists what it returns without rewriting it. With source
`default`, `/tech-briefing` designs and writes inline and `/execute` uses its bundled design agent
with `opus`.

## Per-skill assignment

| Skill | Brief, design and implementation | Research and verification |
|---|---|---|
| `/tech-briefing` | none by default; the main author designs and writes the brief. A configured design setting makes that seat or workflow the brief's author, and the main session only orchestrates | optional codebase recon; optional history research when prior decisions can materially affect the result |
| `/ready` | orchestrator (main thread); delegates the brief to `/tech-briefing` and never rewrites it | recon reads; no separate writer or design seat of its own |
| `/execute` | Implementation and design follow their resolved settings (both default to `opus`) | Configured review (defaults to built-in). Research and separate blind audit use their assigned sonnet seats |

Skills that delegate use this file as their shared routing rationale. A skill may impose stronger
write-isolation requirements for correctness, but it must not turn this table into fixed ceremony.

## The split caveat

For optional native delegation, split only when work is genuinely parallel or needs main-context
isolation and can use a cheaper model. Native subagents re-inject the system prompt and tool schemas
on each turn. Run routine orchestration inline. Slash-command skills run in the main agent.
Execute uses its required seats and workflows as resolved above. A [configured design seat](#configured-design-seat)
takes precedence over this caveat.
