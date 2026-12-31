# Command reference

Every Bloon command group, with examples. Run `bloon --help` or `bloon <command> --help` for the authoritative option list.

## Project selection

Run a command inside its project directory or a subdirectory to use the
nearest `project-config.yaml`. For commands with project detection, `task.project`
overrides the config's `repo` value. Pass `-p PROJECT` or `--project PROJECT`
to select an explicit project. Read queries such as `list`, `ready`, `blocked`
and `search` accept `--global` to query all projects. Check the command's
`--help` for the flags it supports.

Bloon accepts common spellings such as `tasks` for `list`, and priority
inputs such as `1`, `p1`, `P1`, `high` and `urgent`. It normalizes these at
the CLI boundary. If the intent is ambiguous, give a specific project or
task ID. Bloon requires an explicit prefix or an interactive choice when
registering a new project through task creation.

## Task Management

```bash
bloon add "Title"                   # Create task (project from cwd)
bloon add -p PROJECT "Title"        # Create task in a named project (-p is the project; use --priority for priority)
bloon show TASK_ID                  # View task details
bloon edit TASK_ID --priority 0     # Update task (prints a before -> after diff)
bloon edit TASK_ID --add-tag a,b    # Add tags (--rm-tag removes)
bloon edit TASK_ID --replace-tags a # Overwrite all tags (bare --tags is add-only)
bloon edit TASK_ID --parent X       # Reparent a task
bloon history TASK_ID               # Field-level edit history (this machine)
bloon revert TASK_ID --field tags   # Restore a field's previous value
bloon done TASK_ID                  # Complete task (no-op if already done)
bloon done TASK_ID --wontfix        # Close as not planned
bloon done TASK_ID --duplicate-of X # Close as duplicate (exclusive with --wontfix)
bloon reopen TASK_ID                # Reopen completed task
bloon archive TASK_ID               # Archive task
bloon delete TASK_ID                # Permanent deletion (refused if it has subtasks)
bloon delete TASK_ID --recursive    # Also delete all subtasks (--force only skips the prompt)
bloon move TASK_ID PROJECT          # Move to different project (or -p PROJECT)
```

If `done --duplicate-of` cannot record the requested relationship, that task
retains its previous status, comments, activity and focus. An identical
existing link can be reused. In a multi-task
completion, successful items are committed and failures identify the affected
tasks. See [JSON results and errors](#json-results-and-errors).

### Closing tasks

When completing authorized work, apply the same checks at every level.
Read the current task and its evidence. Use `bloon subtasks TASK --json`
to check children before closing a parent. Follow nested work as needed.
Verify that required work is complete, including any required review or
landing. An archived or cancelled child alone does not prove completion.

If all accepted criteria are verified, required subtasks are complete and
no decision or sign-off remains, close the task without another prompt.
Record the outcome and concrete evidence with `bloon done TASK --note
"Outcome and evidence" --json`. Verify the resulting status and note.

Ask the operator about unmet or unverified criteria, unapproved scope
reductions, outstanding sign-off or work that closure would abandon or
defer. Record any approved exceptions accurately. Keep working on other
authorized steps while a decision is pending.

- Ordinary completion takes no confirmation flag. `--confirm` belongs to
  plan refreshes. It is not an option for `bloon done`.
- Open children trigger a warning in text output, but the parent still
  closes. Neither JSON nor dry-run output provides that warning. Use
  `--force` only to silence it after the operator explicitly approves
  closing over the identified open children. Record their disposition.
- Only the operator runs `bloon done TASK --operator` for a gate. Leave
  the gate and dependent work open until the operator closes it.

## Querying

```bash
bloon ready                         # Unblocked tasks ready to work
bloon ready -p PROJECT              # Filter by project
bloon ready --tags urgent           # Filter by tags
bloon list                          # All open tasks
bloon list --status done            # Completed tasks (open, in_progress, done, archived, closed)
bloon list --sort priority          # Sort by priority, due, newest, title
bloon list --include-parents      # Also show parents (hidden by default when their children are listed)
bloon tree pd-1 --all              # Whole hierarchy including done children
bloon list --format csv             # Output as CSV (also: markdown, json)
bloon context TASK_ID               # Task handoff as JSON
bloon context TASK_ID --markdown    # Task handoff with the primary brief before comments
bloon blocked                       # Tasks with blockers
bloon search "keyword"              # Search titles, descriptions, and comments
bloon search pd-123                 # Find an exact internal task ID (case-insensitive)
bloon search "--primary"            # Unknown option-looking queries are auto-treated as text
bloon search --ref "linear:TEAM-123" # Search by external reference pattern
bloon tree -p PROJECT               # Hierarchical view
bloon subtasks TASK_ID              # Direct subtasks
bloon phases TASK_ID                # Only Phase-prefixed subtasks
bloon status                        # Bird's-eye view: in progress, recent activity
bloon label pd-1 pd-2               # Canonical IDs and titles for citations
bloon stats -p PROJECT              # Project health metrics
```

## Comments & Activity

```bash
bloon comment TASK_ID "message"     # Add comment
bloon comment TASK_ID --list        # View comments
bloon log TASK_ID                   # Activity history
bloon log TASK_ID --limit 10        # Last 10 events
bloon checkpoint TASK_ID "message"  # Log a progress checkpoint
bloon checkpoint TASK_ID "message" --session-id SESSION_ID
bloon checkpoint --session-id SESSION_ID --message "message"  # Use the session's linked task
bloon commits TASK_ID               # Commits recorded against the task
```

A checkpoint records one activity entry. It appears in the task log and summary,
and in recovery for the linked session when applicable. An explicit
`--session-id` overrides inherited session identity and must identify a
registered session. The `--message` form uses that session's task and skips
the checkpoint if the session has no task.

## Decompose

Coach-then-apply: bloon coaches the agent, the agent writes a work-unit plan, bloon validates
and applies it. Full reference: [decompose.md](decompose.md).

```bash
bloon decompose TASK_ID                         # Coaching packet (--json for agents)
bloon decompose TASK_ID --units @plan.json      # Validate the plan and preview
bloon decompose TASK_ID --units @plan.json --execute   # Create units, links, closers
bloon decompose TASK_ID --refresh               # Packet with item ownership and changes
bloon decompose TASK_ID --units @plan.json --refresh --execute [--confirm]
bloon decompose TASK_ID --per-item --execute    # One subtask per done_when item
bloon decompose TASK_ID --per-item --refresh    # Preview missing items and preserve all children
bloon decompose TASK_ID --define '- A\n- B'     # Set done_when, then decompose
bloon done TASK_ID --operator                   # Operator closes a gate unit
```

A one-unit plan suggests keeping one task with its `done_when` criteria. Applying it adds new
closing subtasks only when the project config supplies a valid closing list.

`add`, `edit` and `attachment add --primary` print a one-line decompose nudge when a task's
definition changes materially.

## Task Relationships

```bash
bloon link A blocks B               # A blocks B
bloon link A relates-to B           # Related tasks (relates_to also works)
bloon link A duplicates B           # A duplicates B
bloon link A spawned-from B         # A was split out of B (spawned_from also works)
bloon unlink A blocks B             # Remove link
```

## References

```bash
bloon ref TASK --add "url:https://example.test/brief|Description"  # Add with description
bloon ref TASK --add linear:TEAM-123               # Add without description (types: linear, github, gh, url, pr, branch, commit, file, doc, markdown, md)
bloon ref TASK --add github:example/repo#42             # GitHub issue
bloon ref TASK --rm url:https://example.test/old        # Remove reference
bloon ref TASK                                      # List references
```

## Attachments

See [attachment storage and recovery](design-spec.md#attachments) for
storage, complete backups and restore, missing bytes, orphan cleanup and
explicit legacy inline compression.

```bash
bloon attachment add TASK ./file.pdf        # Attach file to task
bloon attach TASK ./file.pdf                # Shorthand for attachment add
bloon attachment add TASK ./img.png --label "Screenshot"
bloon attachment add TASK ./notes.md --move  # Delete the source only after it is stored, verified and linked
bloon attachment add TASK FILE --primary     # Set as canonical primary (demotes any existing primary on the task)
                                        # Same as --label primary; --primary with any other --label is an error
bloon attachment list TASK              # List attachments
bloon attachment list --all         # List attachments across tasks
bloon attachment remove TASK a1b2c3     # Remove by hash prefix
bloon attachment export HASH ~/out      # Export to file (refuses to overwrite an existing file unless --force)
bloon attachment show HASH              # Output content to stdout (binary refused on a terminal; --force)
bloon attachment dump TASK              # Assemble description + done_when + comments +
                                        # text attachments + manifest for
                                        # /execute subagent context loading
bloon attachment dump TASK --budget 8192  # Override CLI default (12288/12KB)
bloon attachment recommend-budget TASK  # Look-ahead helper: returns the
                                        # budget /execute should pass to
                                        # `attachment dump` for this task.
                                        # Baseline 12KB, elevated to 32KB
                                        # when a --label primary attachment
                                        # or 2+ text attachments are present.
                                        # `project-config.yaml`'s
                                        # `task.execute.context_budget` wins.
bloon attachment recommend-budget TASK --json  # JSON: {budget, reason, signals}
bloon gc --attachments --dry-run        # Preview orphan cleanup
bloon gc --attachments                  # Clean orphaned attachments
bloon gc --attachments --json           # Report deleted attachments and failures
bloon verify --attachments              # Report missing external files
bloon attachment migrate-compress      # Compress eligible legacy inline blobs
```

To restore missing or corrupt stored content, attach the original bytes
again. Bloon verifies the stored bytes, inline or external, before reusing
them, and fails without linking if it cannot restore them. With `--move`,
Bloon keeps the source if storing or linking fails or if it detects a source
change, and refuses a source inside its managed `files/` storage. A source
path replaced during the move keeps the replacement. For a primary move,
Bloon rechecks the source's identity and hash after the database commits.
If that check fails, Bloon keeps the source, reports its location, and
restores the preceding primary if the affected links and primary selection
still match the move's commit.

`bloon gc --attachments` keeps content that is linked while it runs. GC
reports successful deletions and individual failures and exits nonzero if
any deletion fails. With `--json`, the report includes `deleted_count`,
`deleted`, `failed_count`, and `failed`. Dry runs report
`would_delete_count` and `would_delete` in place of deletion results. A
failed run sends the JSON report to stderr with an additional `error` field.

A hash prefix must select a single attachment. For directory export, Bloon
uses the linked filename if it is unambiguous. Pass `--task TASK` to choose
a task's filename or supply an explicit output filename. Add `--force` to
overwrite an existing file.

## Reading a Task

Human-facing and read-only: these never write to the database or sync.

```bash
bloon read TASK_ID                  # Render the task in the terminal
bloon read TASK_ID --markdown       # Whole task as one markdown document
bloon read TASK_ID --markdown --include-claim  # Also emit claiming machine/session/agent (omitted by default)
bloon view TASK_ID                  # Self-contained HTML page, opened in your browser
bloon view TASK_ID --link           # Print a clickable file: link to the page
bloon view TASK_ID --no-open        # Write the page without launching the browser
bloon serve                         # Live local server (127.0.0.1) until Ctrl-C
```

Targets accept more than an ID: `latest`, `focus`, `parent` (or `umbrella`) and `root`. `latest` is the newest task in the detected project, so outside a project directory it needs `--global` or `-p NAME`.

HTML and SVG attachments are never rendered inline: they are download-only, and `attachment dump` skips them as "not inlined: unsafe markup".

For a task handoff, `bloon context TASK_ID` includes task fields, comments, refs,
linked Linear results, and attachment metadata. Both formats include eligible
primary text up to 5 MiB. Markdown uses the same primary rendering as
`bloon read --markdown` and reports when attachments have no primary. To
designate a brief, pass its local file to `bloon attachment add TASK_ID FILE --primary`.

Follow the omissions in each response for the parent brief, subtasks and links,
or attachment content: `bloon attachment show HASH` prints text, and other files
are exported. Replace `DEST` in `bloon attachment export HASH DEST`
with an output filename. For a missing blob, run the diagnostic first and
export once the file is restored. Markdown points to `bloon context TASK_ID --json`
for fields it leaves out. Context can initialize the database and participate
in normal command-boundary sync.

## Work Queue and Suggestions

```bash
bloon queue add TASK_ID             # Append to the queue (--top for the front)
bloon queue set A B C               # Replace the whole queue in order
bloon queue list                    # Show the queue
bloon queue next                    # Next unblocked task
bloon queue move TASK_ID 1          # Reorder (--top, --bottom; positions as shown by queue list)
bloon queue remove TASK_ID          # Remove one task
bloon queue clear --yes             # Empty this project's queue (--global for all); without --yes it asks, and errors when there is no terminal
bloon suggest                       # Top candidates for this project (--global, --limit)
```

`queue next`, the `next` in `bloon status`, `suggest` and `ready` share one
eligibility rule: a task is open, has no unresolved blocker, is not deferred,
has no open or in-progress child and is not focused in another worktree. A
queued task that is not itself eligible contributes the first eligible task in
its subtree, at any depth. `suggest` lists those queue candidates in queue
order, then fills from the ready set by priority. `status` and `queue list`
show raw queue rows. In JSON, `status.queue.items` contains up to five
rows and `status.queue.next` is the eligible candidate or `null`.
`queue next --json` returns the candidate task directly, or
`{"next": null}` when the queue supplies none. Use `ready --all-worktrees`
to include otherwise eligible tasks focused elsewhere.

## Blocking

```bash
bloon block TASK_ID --by "reason"   # Block by external reason
bloon unblock TASK_ID --from "..."  # Remove one blocker (task ID or text)
bloon unblock TASK_ID --all         # Remove every blocker (bare unblock lists them)
```

## Projects

```bash
bloon project list                  # List projects
bloon project add NAME --prefix XX  # Register project (name: letters, digits, . _ -)
bloon project migrate               # Migrate task IDs after prefix change
bloon project rename OLD NEW --prefix XX --reserve-alias   # Change name and/or prefix; same numbers,
                                    # old ids redirect and the old prefix stays reserved.
                                    # --no-reserve-alias frees it instead; one of the two is
                                    # required when the project has tasks. --rewrite-text
                                    # rewrites old ids in descriptions, done_when, comments
bloon project reserve-alias NAME    # Apply a past --no-reserve-alias rename after the fact
bloon project set-path NAME PATH    # Set filesystem path (cwd detection needs project-config.yaml: run bloon init there)
bloon project detect-path NAME      # Auto-detect project path
bloon project detect-path NAME --set  # Record the detected path
```

## Focus and Sessions

Set the task each worktree is working on, record when sessions start and end, and find interrupted sessions to recover.

```bash
bloon init                      # Set up the current project: config, issue shadows or focus
bloon init --yes                # Skip confirmation prompts
bloon init --no-focus           # Don't auto-set focus
bloon init --dry-run --json     # Read-only preview: no writes, sync or tracker request
bloon init --status in_progress # Filter external issues by status
bloon focus TASK_ID             # Set current worktree's local database focus
bloon unfocus                   # Clear focus
bloon session start [TASK_ID] --session-id ID # Begin tracking, optionally with a non-terminal task
bloon session update ID --task TASK_ID        # Link an existing session to a task
bloon session end ID                          # End it
bloon session list              # List active sessions (--all also includes ended sessions)
bloon session list TASK_ID      # Active sessions for a task
bloon session check             # Interrupted sessions from this worktree (--global: every worktree)
bloon summary TASK_ID           # Session summary, written to /tmp/session-summary-*.md unless --output PATH (--attach also links it to the task)
bloon start-gather REPO_ROOT [--bloon] [--worktree] [--project NAME]  # One JSON snapshot (queue, focus, suggestions, P0s) for the /start skill
```

`start-gather` keeps an explicit `--project` that is registered, even when it
has no tasks and focus is in another project. Only a name that is not a
registered project can fall back to the focused task's project. Its `project`
object reports `requested`, `used` and `resolution` (`registered`, `focus`,
`unregistered`, or `unverified` when the project lookup fails). Every entry
in the project list must have a non-empty string name before gather can use
the focused task's project as a fallback.
Every query and helper runs in `REPO_ROOT`, so focus and work focused in
other worktrees are judged from that worktree. A failed query or an invalid
JSON response leaves that field `null` and adds an entry with `field` and
`message` to `errors`. Each response must be one JSON document of the
expected shape. A successful
empty list stays `[]`. The scoped lists are `queue` (raw rows), `suggestions`
(up to five eligible candidates), `recent_done` and `recent_created`.
`p0_alerts` is global. `focus` contains the worktree's `task_id` and
`task_json`, which can describe a different project. The status response
must include `current_focus` and `focus_task`, with explicit nulls allowed.
A failed or malformed focus lookup leaves both null and reports `focus` in
`errors`. A failed task detail lookup leaves `focus.task_json` null and
reports `focus_task`.
`--worktree` enables `BLOON_WORKTREE_CONTEXT_CMD` and
`BLOON_WORKTREE_STATUS_CMD`. The context helper must print one JSON object.
The status helper prints a plain-text summary. Each unset
helper leaves its field null. A command failure or invalid output leaves the
field null and adds it to `errors`. `continuation_docs` is a newline-separated
string of recent scratch paths or `null`. See [the gather field reference](../skills/start/references/gather-and-select.md).

Session times are stored as UTC with an offset. Older records without an
offset are read as this machine's local time, and session lists order both
kinds by that actual time. A session is eligible for
interruption recovery once it has been open for more than an hour. Repeating
registration in the same worktree keeps the original start, task link and
single `started` activity. Registration from another worktree is refused.
Tasks that are done, archived or closed are excluded from new session links
and recovery suggestions: `session start TASK_ID` and `session update --task`
refuse such a task, while an existing link to a task completed later is kept. Startup never clears persisted focus, even when it
names such a task. `bloon status` and `bloon session check` report
interruptions from the current worktree unless given `--global`. By default,
`session check` filters to the current focus when set. Use `--task TASK_ID`
to choose a task explicitly. `--global` widens the worktree scope and keeps
the task filter. Recovery suggestions never change focus. The
summary adds up the durations of ended sessions linked to the task.

See [project setup](project-setup.md) to initialize a project. For assigned issues, follow the
[external PM Quick Start](external-pm-integration.md#quick-start).

## Skills

Bloon ships skills that coding agents can load. They are optional, and you can
install all of them or only the ones you want:

```bash
bloon skills list               # What each skill does, and its folder in the package
bloon skills install --dry-run  # Show where they would go, without changing anything
bloon skills install bloon start bloon-resume   # Install these three
bloon skills install            # Install all of them
bloon skills install bloon --dir ~/.config/agent/skills   # Use another folder (repeatable)
bloon skills install bloon --dir .claude/skills --copy    # Copy files instead of linking
bloon skills status             # What is installed, and what is out of date
bloon skills uninstall triage   # Remove one skill, or all of bloon's with no name
```

**Where they go.** Without `--dir`, skills go in `~/.agents/skills`, which
Codex and other agents read, and also in `~/.claude/skills` if you have Claude
Code. If one folder is a link to the other, Bloon uses it once. Your agent's
documentation says which folder it reads; pass that one with `--dir`.

**What Bloon touches.** Each skill is one entry in the folder. Bloon creates,
updates and removes only its own entries. If you already have a skill with the
same name, Bloon leaves yours in place, installs the others and exits 1.
`--force` replaces a link that points somewhere else, or a Bloon copy you
edited. It never replaces your own files or folders.

**Links or copies.** A link points into the installed package, so a Bloon
upgrade updates the skill. Use `--copy` where links do not work, such as a
folder you commit, sync or mount in a container. After an upgrade, run the same
install command again to refresh the copies. In a copy, a link to a page outside
the skill opens that page on GitHub.

To place a skill by hand, copy the folder that `bloon skills list --json` gives
as its `path`.

The bundled skills and their roles:

| Skill | Role |
|-------|------|
| `/start` | Orient a session: select a task from the queue, focus, or suggestions, then load its context and primary brief and create the task list. |
| `/bloon` | Natural-language access to the full bloon CLI (add, query, comment, attach, etc.). |
| `/bloon-resume` | Switch mid-session to a specific task and load its context and primary brief. |
| `/ready` | Brief, define, and decompose a problem from the conversation, a tracker issue (`/ready PROJ-123`), or an existing bloon task (`/ready pd-12`). Append `and /execute` to continue into execution after verification. The `bloon ready` CLI command lists unblocked tasks. |
| `/tech-briefing` | Author a bounded, code-grounded engineering brief (scoped inventory, implementation or diagnostic plan, tagged behavior list) to `/tmp/`; the authoring step `/ready` calls. |
| `/execute` | Drive a bloon task from definition through completion via specialized agents and auto-`/ready` for a tracker ref with no shadow; test-first work is opt-in. |
| `/triage` | Review and clean stale tasks; rebalance priorities. |

```bash
bloon execute-settings          # Show resolved design, implementation, review and landing settings
bloon execute-settings --json   # Show settings with project, user or default sources
```

Run the command in the worktree for the task. It reads config files without
opening the database or running sync. In JSON, `review.closing_titles` may list
configured review titles that select a workflow for their matching closing
subtasks. See [execution workflows](configuration.md#execution-workflows).

## Hooks

Install Claude Code hooks for automatic session tracking:

```bash
bloon hooks install             # Install globally (~/.claude/settings.json)
bloon hooks install --project   # Install to current project only
bloon hooks install --git       # Also install the Git post-commit checkpoint
bloon hooks list                # List Claude Code lifecycle and status-line scripts
bloon hooks status              # Check installation status
bloon hooks check               # Diagnose configured hook paths and compatibility
bloon hooks version --bundled   # Print the bundled hook compatibility version
```

**Notes:**
- Settings point to the scripts in the installed package or editable checkout.
- Installation is idempotent and safe to run multiple times
- Settings are backed up automatically before modification
- Use `--replace-statusline` to replace existing non-bloon statusLine configs
- Global installation updates the global settings file. Use `--project` to update a project's settings.

Hooks provide:
- **SessionStart** - Start tracking and return up to 700 UTF-8 bytes of startup pointers, including eligible interrupted sessions from the same worktree
- **SessionEnd** - End session (best effort, may not fire on context exhaustion)
- **PreCompact** - Record one checkpoint on the session's linked task before context compaction, even if worktree focus has moved. A session without a linked task is skipped.
- **Status line** - Display `[task-id] Title | 45%` from the worktree's focus cache and the supplied context percentage, without running any Bloon command
- **Git post-commit** - With `--git`, record a checkpoint on the focused task using the commit hash and subject

Re-run `bloon hooks install` to reconcile Bloon handlers in the selected
settings file while preserving unrelated handlers. `bloon hooks check --json`
lists findings under `issues` and returns a `recommendation` when one is
available.

`bloon hooks check` and `bloon hooks status` inspect the commands in the project and
global `settings.json` files. They report script paths that are missing and SessionStart
handlers whose compatibility marker differs from the one bundled with the CLI.
SessionStart uses those checks for its startup notice. `bloon hooks version --bundled`
prints that marker. `bloon --version` prints the package version.
`bloon project list` reports installation from each project's own settings file.

Run `bloon checkpoint` to record progress and `bloon attachment add` to store a file on a task.

## Diagnostics

Use `bloon doctor` for a single health report. Run with `BLOON_AUTO_SYNC=0`
when you want the check to skip command-boundary sync.

```bash
bloon audit -p PROJECT --json       # Check task quality and stale work
bloon doctor                    # Human-readable report grouped by section
bloon doctor --json             # Machine-readable; AI agents key off checks[].name
bloon doctor --quiet            # Show warnings and failed checks
bloon doctor --strict           # Treat warnings as failures (exit 1 if any warning)
bloon audit -p PROJECT          # Task quality issues (missing done_when, stale, ...)
bloon logs --tail 20            # Recent bloon error log entries
```

Covers Python version, source dir, worktree-rooted installs, installed skills, AI-tool detection, database access, and (if cwd is inside a project) `project-config.yaml` / AGENTS.md / hooks state. Exit codes: 0 healthy, 1 on any failed check (or warning under `--strict`), 2 if doctor itself errors.

## Bulk Operations

```bash
bloon bulk-add -p PROJECT << 'EOF'
[{"title": "Task one", "priority": 1}, {"title": "Task two"}, {"title": "Task three", "tags": "docs"}]
EOF
bloon bootstrap --scan --dry-run    # Propose tasks from existing project docs
bloon bootstrap --file candidates.json --yes
```

`bulk-add` reads a JSON array from stdin. Each object needs `title`; the optional fields are `priority`, `due`, `defer`, `owner`, `tags` (an array or a comma-separated string), `parent`, `description` and `done_when`. Every row is validated first, and if any row is invalid nothing is created. `parent` may name an existing task or one created earlier in the same array.

`bootstrap --file` takes a JSON array too, for example `[{"title": "Add login", "priority": 1, "tags": ["auth"], "source": "notes.md"}]`. Only `title` is required (priority defaults to 2) and `source` is recorded in the description. A bare object or `{"candidates": [...]}` is rejected. Candidates that match an existing task title in the project are skipped and listed.

## External PM and Cloud Sync

Use [External PM integration](external-pm-integration.md#command-reference)
for `bloon sync` and `bloon shadow`. Use [Valt cloud sync](cloud-sync.md)
for the `bloon cloud` group and [collision recovery](conflict-reconciliation.md#healing-collisions-bloon-cloud-reconcile)
for `bloon cloud reconcile`.

## Legacy Dropbox Recovery

`bloon merge-conflicts` reconciles Dropbox conflict copies of the database from the deprecated shared-file sync method. It previews by default; `--apply` writes. Follow [Recover legacy conflict copies](conflict-reconciliation.md#recover-legacy-conflict-copies) for preflight and backups.

## Priority Levels

| Priority | Meaning |
|----------|---------|
| P0 | Critical - drop everything |
| P1 | High - do this week |
| P2 | Medium - default |
| P3 | Low - when time permits |

## JSON results and errors

An empty scope under `stats --json` returns the regular stats object with zero
counts and completion rate. With `-p PROJECT`, the object includes the project
even if it has no tasks.

Ordinary command failures under `--json` produce a single object with an
`error` key on stderr, empty stdout and a nonzero exit. Usage errors exit 2.
`--json` counts only where the command parses it as its own option, including
after an alias or a group's `--`. As another option's value, or after the
command's own `--`, it is ordinary text. A real `--json` flag selects a
JSON usage error even when it follows an invalid option. Invocations with
invalid options skip automatic sync.
Errors from `sync`, `hooks install` and `init` can include context such as a
partial installation or query failure. Project registration follows the same
contract: `add` validates its parent, dates, references and done-when text
before registering a new project, refuses a prefix already in use, and omits
the registration notice under `--json`. `sync --create` never registers a
project and refuses an unregistered one with `project_not_registered`.

Batch item failures from `done A B --json` and `queue add A B --json` are
reported on stdout in one result with a `failed` list of task IDs and
errors. `done` includes `completed`, and `queue add` includes `added`.
Both exit nonzero if an item fails. `doctor --json` also emits its diagnostic
result on stdout when checks fail or `--strict` finds warnings.

If cloud is configured and the Valt package is missing, ordinary commands
using `--json` fail before running. Human-readable
commands warn and continue locally. Set `BLOON_SUPPRESS_CLOUD_WARN=1` to bypass
this check. The hook scripts' local calls (the SessionStart settings check,
PreCompact and SessionEnd, and the git post-commit checkpoint) set it together
with `BLOON_AUTO_SYNC=0`, so a missing client cannot drop them. Automatic
sync failures during a command remain available in `bloon cloud status`.

## Commands without --json

Use the command's help to check for `--json`. `start-gather` always produces
JSON on success. The following commands have no `--json` option. <!-- no-json:start -->`archive`, `attachment dump`, `attachment export`, `attachment remove`, `attachment show`, `block`, `cloud backfill`, `cloud conflicts`, `cloud pull`, `cloud push`, `cloud setup`, `cloud status`, `delete`, `link`, `project add`, `project delete`, `project detect-path`, `project migrate`, `project set-path`, `read`, `ref`, `reopen`, `serve`, `start-gather`, `unblock`, `unlink`, `view`<!-- no-json:end -->.
