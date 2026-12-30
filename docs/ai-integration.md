# AI integration

Bloon is designed for AI-operated workflows. It auto-detects sessions from environment variables:

| Variable | Source |
|----------|--------|
| `CLAUDE_SESSION_ID` | Claude Code |
| `CODEX_SESSION_ID`, `CODEX_THREAD_ID` | Codex |
| `GEMINI_SESSION_ID` | Gemini |
| `CURSOR_SESSION_ID` | Cursor |
| `COPILOT_SESSION_ID` | Copilot |
| `BLOON_SESSION_ID` | Claude Code SessionStart hook |

Task creation can record the detected session ID and source. In Claude
Code, `CLAUDE_SESSION_ID` also supplies creation provenance.

## Agent setup and capture

To set up Bloon with a user, follow the [agent setup guide](agent-setup.md).
Install [bundled skills](commands.md#skills) with `bloon skills install`.
For optional Claude Code session tracking, interrupted-session recovery,
compaction and commit checkpoints, and a status line, follow [Hooks](commands.md#hooks).
For automation, use the [JSON result and error contract](commands.md#json-results-and-errors).

Capture follow-up work as a task, add source references or attachments, and
use [the external PM setup](external-pm-integration.md#quick-start) for
tracker lookup and authorized shadow creation. For example:

```bash
bloon add "Check batch validation" -p product
bloon comment pd-1 "The empty batch case needs a regression test"
bloon context pd-1 --json
```

## Task handoff

The JSON object contains `task` with ordered refs, `comments`, and `external`
with the result or error for each Linear lookup. GitHub issue refs remain
pointers. `attachments` lists attached files in attachment order and includes
full hashes and local storage status. `primary_attachment` is null without a
designated primary. Otherwise it carries the selected `hash`, whether the
bytes are `available`, and decoded `text` when eligible for inlining.
`omissions` lists material left out, with a reason and a retrieval command
for each entry. When an entry has a `diagnostic` command, run it first and
run the retrieval command after recovery.

## Citing tickets to people

For external tracker content, [keep Bloon invisible](tracker-shadows.md).
Omit Bloon references and task IDs unless the operator explicitly requests
their inclusion. This applies to drafts and metadata too.

**Assume the operator remembers no task IDs.** Even if you discussed a
task in the previous message, describe the work in a few words each time
you refer to it. Say what changed, what is blocked or what needs a decision.
Remove every ID from the message and check that each task is still clear.

Include a linked ID in parentheses when it helps the operator open,
choose, approve or resume a task. Omit it when it adds no value.
Focus on current work and the next step. Mention older tasks only when
they explain a decision, dependency or remaining problem.

- Progress update — “Empty downloads now keep their headers. Scheduled exports are next.”
- Choice — “Should I fix scheduled exports (pd-2) or investigate duplicate rows (pd-3) first?”

Use `bloon label pd-2 pd-3` to look up titles together. If a title is
vague, read the task before summarizing it. Replace each example ID with
the clickable link from `bloon view ID --link` in actual messages.
Keep canonical IDs in commands, structured output and agent handoffs.

## For AI agents setting up bloon

When a user asks you to install or set up Bloon, follow
[Set up Bloon with your user](agent-setup.md).

To check an existing setup, run `bloon doctor --json`. The `checks[].name` keys
(`python`, `worktree`, `installed_skills`, `agents_md`, ...) are stable, so you
can look for a specific problem without parsing prose. Add `--strict` to treat
warnings as failures.
