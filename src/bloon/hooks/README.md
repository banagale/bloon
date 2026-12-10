# Bloon Claude Code Hooks

These hook scripts integrate bloon session tracking with Claude Code's lifecycle events.

## Quick Setup

Use the CLI installer. It writes the hook configuration into your `settings.json` and points it at the bloon-installed scripts (no copying, always up-to-date).

```bash
bloon hooks install                 # Install globally to ~/.claude/settings.json
bloon hooks install --project       # Install to current project's .claude/settings.json
bloon hooks install --git           # Also install a git post-commit hook
bloon hooks status                  # Verify installation
```

Then set focus and start Claude Code:

```bash
bloon focus bl-123
```

Sessions are tracked automatically.

> The scripts in this directory are the canonical copies that `bloon hooks install` points `settings.json` at. They ship inside the installed `bloon` package and run directly from there (no copying).

## How It Works

### Session Lifecycle

```
┌─────────────────────────────────────────────────────────────────┐
│  Claude Code starts                                             │
│       │                                                         │
│       ▼                                                         │
│  SessionStart hook fires                                        │
│       │                                                         │
│       ▼                                                         │
│  bloon-session-start.sh                                         │
│    - Reads worktree focus from bloon's local database           │
│    - Creates session record in bloon                            │
│    - Links session to task if focused                           │
│       │                                                         │
│       ▼                                                         │
│  ┌─────────────────────────────────────────────────────────┐    │
│  │  Work happens...                                        │    │
│  │    - PostToolUse hooks checkpoint after commits         │    │
│  │    - Progress tracked incrementally                     │    │
│  └─────────────────────────────────────────────────────────┘    │
│       │                                                         │
│       ▼                                                         │
│  SessionEnd hook fires (if clean exit)                          │
│       │                                                         │
│       ▼                                                         │
│  bloon-session-end.sh                                           │
│    - Marks session as ended                                     │
└─────────────────────────────────────────────────────────────────┘
```

### Why Incremental Checkpoints Matter

**Context exhaustion is the primary failure mode.** When Claude runs out of context:
- The session crashes immediately
- SessionEnd hook NEVER fires
- All progress tracking must already be persisted

The `bloon-checkpoint.sh` hook solves this by:
- Running after each Bash command
- Detecting git commits and bloon commands
- Recording progress as task comments

## Scripts

### bloon-statusline.sh

Custom status line showing current task and context usage.

Display format: `[bl-75] Task title | 45% | 32min | $0.15`

Context threshold colors:
- **Green** (<70%): Normal operation
- **Yellow** (70-85%): Consider checkpointing more frequently
- **Red** (85-90%): Warning - context getting full
- **Blinking Red** (>90%): Prepare for graceful handoff

Also updates session metrics in bloon database.

### bloon-session-start.sh

Runs on Claude Code's `startup` and `resume` events. It reads `session_id` and `cwd`
from JSON on stdin, with optional `transcript_path` and `model`. The hook calls
`bloon hook session-start --startup-context --json` once. The local database's
validated worktree focus determines the new session's task and work activity.
Interruptions are advisory and scoped to the same worktree.

Claude receives pointers in `additionalContext`, with a limit of 700 decoded
UTF-8 bytes. Use the commands in the message to retrieve details on demand.

| Pointer | Retrieval |
| --- | --- |
| Current session | `bloon session list --all --json` |
| Focus | `bloon read ID --markdown` for criteria, comments and eligible primary attachment text. If the ID is omitted, use `bloon read focus --markdown`. |
| Interruption | `bloon session check --task ID --json` or `bloon session check --json` when the task ID is absent. Match the full prior `session_id` when shown. Use session metadata and never open a transcript. |
| P0 or fresh-start P1 | `bloon list --global --status open --priority 0 --include-parents` or the priority `1` form. |
| Queue | `bloon queue list --global`. The next ready task may be a descendant outside the listed queue rows. |

Omission counts cover eligible rows whose IDs are absent. Identifiers longer than
48 bytes or unsuitable as shell arguments are kept in storage and omitted from
the message. Task excerpts and artifact discovery stay out of startup context.
The artifact watcher is a separate opt-in integration.

For a validated response, the hook appends shell-quoted `BLOON_SESSION_ID` and,
when focused, `BLOON_CURRENT_TASK` to `CLAUDE_ENV_FILE` if provided. It also
updates alignment on a best-effort basis. An unconfirmed registration can mean
a repeated resume. Missing dependencies and invalid input or producer output
yield an unavailable-context message in a valid `SessionStart` envelope and
exit zero. If an installed hook is stale, use `bloon hooks check`.

There is no UserPromptSubmit hook. Mentioning a task ID in a prompt does not set focus;
`bloon hooks install` removes the retired `bloon-prompt-detect.sh` handler if present.

### bloon-session-end.sh

Runs at session end (best effort).

- Marks session as ended via `bloon session end`
- **Warning**: May not fire on context exhaustion

### bloon-checkpoint.sh

Runs after Bash commands (PostToolUse).

- Detects checkpoint-worthy actions:
  - Git commits
  - `bloon done` (task completion)
  - `bloon archive`, `bloon block`, etc.
- Records as task comment

## Commands

Set focus before starting Claude:
```bash
bloon focus bl-123      # Set current task
bloon unfocus           # Clear focus
```

View session data:
```bash
bloon session list bl-123   # Sessions for a task
```

## Customization

### Adding More Checkpoint Triggers

Edit `bloon-checkpoint.sh` to detect additional patterns:

```bash
# Example: checkpoint after running tests
if echo "$COMMAND" | grep -qE '^(npm test|pytest|cargo test)'; then
    CHECKPOINT_NOTE="Tests run"
fi
```

### Project-Specific Settings

Put hooks in `.claude/settings.local.json` for per-project settings that aren't committed to git.

## Troubleshooting

### Hooks not firing

1. Check `/hooks` menu in Claude Code
2. Run `claude --debug` to see hook execution
3. Verify scripts are executable: `chmod +x .claude/hooks/*.sh`

### Session not linked to task

1. Ensure `bloon focus <task-id>` was run
2. Check `bloon status --json` for `current_focus`
3. Verify task exists: `bloon show <task-id>`
