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

Install the [bundled skills](commands.md#skills) with `bloon skills install`.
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

When citing ticket IDs to a person in a message, report, or question, include a
few words about each ticket's topic, unless it was the subject of the immediately
preceding exchange. A bare list of IDs is never enough. Run
`bloon label pd-1 pd-2` to retrieve canonical IDs and titles together;
`--json` returns structured results. Shorten a title only when its meaning
remains clear. Use `bloon view pd-1 --link` to generate a clickable task
snapshot and include the topic next to the link.

## For AI agents setting up bloon

When a user asks to set up bloon in a repo:

1. Check for the CLI with `command -v bloon`. To install it, use Python 3.13
   or newer and run `uv tool install bloon`.
2. Run `bloon doctor --json` to confirm the install is healthy end-to-end (Python version, source dir, skills links, umbrella, AI tools). The stable `checks[].name` keys (`python`, `worktree`, `claude_links`, `umbrella`, `agents_md`, ...) let you key off specific failures without parsing prose. Add `--strict` to treat warnings as failures before bootstrapping.
3. Check the project type and follow [authorized initialization](work-alignment-guide.md#project-types).
   Use `bloon init --dry-run --json` to preview setup without writes or
   network requests. For an external project, the assigned-issue preview
   is a separate tracker read.
4. Tell the user to run `/start` in their AI editor (or run it yourself if you are that editor).
