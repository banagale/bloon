# Bloon Claude Code Hooks

These hook scripts integrate bloon session tracking with Claude Code's lifecycle events.

## Quick Setup

Have Bash, `jq` and `bloon` on the hook's PATH. The installer backs up
existing settings before updating them and points to the scripts in the
installed package or editable checkout.

```bash
bloon hooks install                 # Install globally to ~/.claude/settings.json
bloon hooks install --project       # Install to current project's .claude/settings.json
bloon hooks install --git           # Also install a git post-commit hook
bloon hooks status                  # Inspect the configured handlers
bloon hooks check                   # Diagnose missing paths and stale SessionStart scripts
```

Then set focus and start Claude Code:

```bash
bloon focus pd-1
```

Sessions are tracked automatically.

## Scripts

### bloon-statusline.sh

Custom status line showing the worktree's cached focus and the context usage
Claude Code supplies.

Example display `WB1 │ [pd-1] Task title │ 45%`.

Context threshold colors

- **Green** below 70%
- **Yellow** from 70% through 84%
- **Red** from 85% through 89%
- **Blinking red** from 90%

Rendering reads the worktree's focus cache without invoking the CLI. When the
event includes a session ID, the script attempts one atomic sidecar update in
`/tmp/claude-context/<session_id>.pct` with the supplied context percentage.

### bloon-session-start.sh

Runs on Claude Code's `startup` and `resume` events. It reads `session_id` and `cwd`
from JSON on stdin, with optional `transcript_path` and `model`. The hook calls
`bloon hook session-start --startup-context --json` once. The local database's
validated worktree focus determines the new session's task and work activity.
A missing or terminal focused task is not linked to the new session. Startup
leaves persisted focus unchanged; `bloon unfocus` and completion remove it.
Interruption suggestions are advisory and scoped to the same worktree.

Claude receives pointers in `additionalContext`, with a limit of 700 decoded
UTF-8 bytes. Use the commands in the message to retrieve details on demand.

| Pointer | Retrieval |
| --- | --- |
| Current session | `bloon session list --all --limit -1 --json` |
| Focus | `bloon read ID --markdown` for criteria, comments and eligible primary attachment text. If the ID is omitted, use `bloon read focus --markdown`. |
| Interruption | `bloon session check --task ID --json` or `bloon session check --json` when the task ID is absent. Match the full prior `session_id` when shown. Use session metadata and never open a transcript. |
| P0 or fresh-start P1 | `bloon list --global --status open --priority 0 --include-parents` or the priority `1` form. |
| Queue | `bloon queue list --global`. The next ready task may be a descendant outside the listed queue rows. |

Omission counts cover eligible rows whose IDs are absent. Identifiers longer than
48 bytes or unsuitable as shell arguments are kept in storage and omitted from
the message. Task excerpts and artifact discovery stay out of startup context.

For a validated response, the hook appends shell-quoted `BLOON_SESSION_ID` and,
when focused, `BLOON_CURRENT_TASK` to `CLAUDE_ENV_FILE` if provided. It calls
`bloon hooks check --json` with sync disabled to determine whether to show
a compatibility notice. An unconfirmed registration can mean a repeated
resume. Missing dependencies and invalid input or producer output yield an
unavailable-context message in a valid `SessionStart` envelope and exit zero.

Re-run `bloon hooks install` to remove retired handlers from the selected settings file.
Use `bloon checkpoint` for progress notes and `bloon attachment add` for files.

### bloon-session-end.sh

Runs at session end (best effort).

- Marks session as ended via `bloon session end`, passing the whole
  `session_id` (trailing newlines included) after `--`
- Exits zero without a call on a malformed event
- **Warning**: May not fire on context exhaustion

### bloon-precompact.sh

Records a checkpoint on the task linked to the event's session, even if the
worktree focus has moved. Sessions without a linked task are skipped.

The session start, session end and PreCompact handlers write only to the local
database. They skip automatic cloud sync and the check for a missing optional
cloud client, so a configured cloud cannot stop a session from being
registered, checkpointed or ended.

### bloon-git-post-commit.sh

Install with `bloon hooks install --git` to record the commit's abbreviated
hash and subject as a checkpoint on the task in the worktree's focus cache.
The installer writes `post-commit` to the hooks directory Git reports, so a
linked worktree uses the repository's shared hooks and a configured
`core.hooksPath` is respected.

## Commands

Set focus before starting Claude:
```bash
bloon focus pd-1      # Set current task
bloon unfocus           # Clear focus
```

View session data:
```bash
bloon session list pd-1 --all   # Active and ended sessions for a task
```

## Customization

### Project-Specific Settings

Use `bloon hooks install --project` to update `.claude/settings.json` in the
current project. A global install updates `~/.claude/settings.json`.
`bloon hooks check` and `bloon hooks status` inspect those two settings files.

## Troubleshooting

### Hooks not firing

1. Run `bloon hooks check` to inspect the configured script paths. A stale
   SessionStart handler has a compatibility marker that differs from
   `bloon hooks version --bundled`.
2. Re-run the installer at the affected scope if paths are missing or stale.
   Settings invoke the scripts through Bash.
3. Check the `/hooks` menu in Claude Code or run `claude --debug` to see hook execution.

### Session not linked to task

1. Ensure `bloon focus <task-id>` was run
2. Check `bloon status --json` for `current_focus`
3. Verify task exists: `bloon show <task-id>`
