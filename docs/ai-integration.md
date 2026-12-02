# AI integration

Bloon is designed for AI-operated workflows. It auto-detects sessions from environment variables:

| Variable | Source |
|----------|--------|
| `CLAUDE_SESSION_ID` | Claude Code |
| `CODEX_SESSION_ID` | Codex |
| `GEMINI_SESSION_ID` | Gemini |

## Claude Code / Codex Integration

For full integration, install bloon's skills and (optionally) the hooks:

```bash
bloon skills install            # Symlinks skills into ~/.claude/skills + ~/.agents/skills umbrella
bloon hooks install             # (Optional) session tracking, status line, focus detection
```

**Hooks provide:**
- Automatic session start/end tracking
- Interrupted session detection with recovery context
- Checkpoint logging on git commits
- Task ID detection in conversation (triggers focus)
- Status line showing task, context %, time, cost

**Skill enables prompts like:**
- "What should I work on?"
- "Add a task for fixing the login bug"
- "Mark that as done"
- "What's blocking me?"

## External issue trackers

Bloon can serve as a private notes layer for external issue trackers like Linear or GitHub Issues. This is useful when you need to track research, notes, or context that should not be visible in client-facing systems.

**Use case:** You are working on a client project tracked in Linear. You want to capture private research notes, questions for yourself, or investigation details that should not clutter the client-visible ticket.

```bash
# Create a shadow ticket linked to a Linear issue
# (the title is fetched with the linearis CLI; without it, pass --title)
bloon shadow PROJ-9008 --create -p product --title "Rate limit batch endpoint"

# Look up the existing shadow later (without --create this only searches)
bloon shadow PROJ-9008

# Add private notes that stay local
bloon comment pd-1 "Research: consider reference-capture approach"
bloon comment pd-1 "TODO: check if rate limiting applies to batch endpoint"

# Get combined context for AI handoff
bloon context pd-1 --json
```

The JSON object contains `task` with ordered refs, `comments`, and `external`
with the result or error for each Linear lookup. GitHub issue refs remain
pointers. `attachments` lists attached files in attachment order and includes
full hashes and local storage status. `primary_attachment` is null without a
designated primary. Otherwise it carries the selected `hash`, whether the
bytes are `available`, and decoded `text` when eligible for inlining.
`omissions` lists material left out, with a reason and a retrieval command
for each entry. When an entry has a `diagnostic` command, run it first and
run the retrieval command after recovery.

To pull your assigned issues in and create shadows for them in one pass:

```bash
bloon sync -p product                 # Report assigned issues and their shadow status
bloon sync -p product --create        # Also create shadows for unshadowed issues
```

The shadow ticket maintains a `linear:PROJ-9008` reference, so you can always trace back to the original issue. Your private notes, comments, and activity log remain in Bloon only.

<p align="center">
  <img src="assets/hero.png" width="400" alt="Bloon crew">
</p>

## Citing tickets to people

When citing ticket IDs to a person in a message, report, or question, include a
few words about each ticket's topic, unless it was the subject of the immediately
preceding exchange. A bare list of IDs is never enough. Run
`bloon label pd-1 pd-2` to retrieve canonical IDs and titles together;
`--json` returns structured results. Shorten a title only when its meaning
remains clear.


## For AI agents setting up bloon

When a user asks to set up bloon in a repo:

1. Verify `bloon` is installed: `command -v bloon`. If missing, walk the user through [Setup](../README.md#setup).
2. Run `bloon doctor --json` to confirm the install is healthy end-to-end (Python version, source dir, skills links, umbrella, AI tools). The stable `checks[].name` keys (`python`, `worktree`, `claude_links`, `umbrella`, `agents_md`, ...) let you key off specific failures without parsing prose. Add `--strict` to treat warnings as failures before bootstrapping.
3. In the target repo, run `bloon init --dry-run --json` to preview, then `bloon init --yes`.
4. Tell the user to run `/start` in their AI editor (or run it yourself if you are that editor).
