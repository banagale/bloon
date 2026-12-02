# Bloon - Cross-Project Task Management CLI

**File note:** `CLAUDE.md` is a symlink to this file (`AGENTS.md`). Always edit `AGENTS.md` directly.

This is the contributor and agent guide for the bloon repository. Maintainers may keep machine-specific instructions in a gitignored `CLAUDE.local.md` at the repo root. Claude Code loads it automatically; other agents should read it too when it exists.

## Project Overview

Bloon is a CLI-first cross-project task manager. It provides a unified view of tasks across multiple projects with support for due dates, dependencies, tags, and external references.

**Core philosophy:**
- Single global SQLite database (not per-repo like beads)
- CLI-first with JSON output for AI integration
- Tasks reference external docs, not replace them
- No daemon, no sync complexity

**The reading surface depends on "no daemon" and honors it.** `bloon read` and `bloon view` run and exit. `bloon serve` runs in the foreground until Ctrl-C. Nothing auto-starts in the background, nothing survives its invoking command, and there is no PID file, idle watchdog, or orphan reaping anywhere in the viewer. An earlier design proposed a detached auto-starting server and argued it "was not really a daemon"; two independent external reviews called that rationalization and they were right. If always-live task URLs are ever wanted, the intended path is launchd socket activation (the OS owns the socket and supervises the process), adopted as an explicit, documented amendment to this principle rather than smuggled in under a redefinition of the word.

**CLI design principle: Be flexible on syntax, strict on semantics.**

AI agents are the primary operators of bloon. The user expresses intent ("let's work on bl-73") and the AI invokes the appropriate commands. Users rarely run bloon directly.

This means:
- CLI should match what AIs naturally expect/hallucinate
- New features often come from AIs trying commands that don't exist yet
- Aliases and variations accommodate different AI "dialects"
- JSON output is first-class for AI parsing

The CLI accepts common variations:
- Priority: `1`, `p1`, `P1`, `high`, `urgent` all valid
- Commands: `projects` → `project list`, `tasks` → `list`

But it won't guess ambiguous intent (no auto-creating projects, no fuzzy matching that could misfire). Input normalization happens at the boundary; canonical forms are stored and displayed.

## Task Lifecycle

Tasks move through phases: **Captured** (just a title) --> **Research** (has context, no criteria) --> **Defined** (has done_when) --> **Decomposed** (subtasks created) --> **In Progress** --> **Done**. Decomposition is an optional fork where the parent becomes an organizer and children start their own lifecycle.

Bloon stores intent (done_when), AI generates execution (subtasks). Phase is inferred from state, not stored. Use `bloon list --phase captured` to find vague tasks, `--phase defined` for tasks ready to decompose.

See `docs/task-lifecycle.md` for the full philosophy.

## Project Auto-Detection

Most commands auto-detect the current project from `project-config.yaml` in the working directory (or ancestor dirs). This means running bloon from within a project directory scopes results automatically.

```bash
# From within ~/code/projects/myproject/ (has project-config.yaml with repo: myproject)
bloon add "Fix the bug"              # Creates task in myproject
bloon list                           # Shows myproject tasks only
bloon ready                          # Shows myproject ready tasks
bloon search "auth"                  # Searches myproject tasks

# Override with explicit project or --global
bloon add "Fix the bug" -p other     # Creates in 'other' project
bloon list --global                  # Shows all projects
bloon list -p other                  # Shows 'other' project tasks
```

Commands with cwd auto-detection: `add`, `list`, `ready`, `blocked`, `search`, `tree`, `status`, `sync`.

## Command Groups

Related commands are organized into noun-verb groups (following patterns from GitHub CLI, Docker, kubectl):

```bash
# Project management
bloon project add <name>              # Register a new project
bloon project list                    # List all projects
bloon project set-path <name> <path>  # Set filesystem path
bloon project detect-path <name>      # Auto-detect project path
bloon project detect-path <name> --set  # Detect and set automatically
bloon project rename <old> <new> --prefix <p> --reserve-alias
                                      # Same numbers, new prefix; old ids redirect and
                                      # the old prefix stays reserved (--no-reserve-alias
                                      # frees it; one is required when tasks exist)
bloon project reserve-alias <name>    # Apply a past --no-reserve-alias rename later

# Attachment management
bloon attachment add <task> <file>    # Attach file to task
bloon attachment add <task> <file> --primary  # Set as canonical primary
                                      # (demotes any existing primary on the task)
bloon attachment list <task>          # List attachments for task
bloon attachment list --all           # List all attachments
bloon attachment remove <task> <hash> # Unlink attachment from task
bloon attachment export <hash> <dest> # Export attachment to file
bloon attachment show <hash>          # Output attachment to stdout
bloon attachment dump <task>          # Assemble description + comments +
                                      # text attachments + manifest. CLI default
                                      # budget is 12288 (12KB); --budget N
                                      # overrides. /execute Step 2b-5b calls
                                      # `recommend-budget` first to pick a
                                      # dynamic budget (baseline 12KB or
                                      # elevated 32KB), then passes it here.
bloon attachment recommend-budget <task>  # Look-ahead helper. Returns
                                      # recommended /execute dump budget based
                                      # on attachment shape (primary label +
                                      # text-attachment count) and
                                      # project-config.yaml task.execute.
                                      # context_budget override. Text or
                                      # --json output.

# Session tracking (for Claude Code integration)
bloon session start [task] --session-id <id>  # Start tracking a session
bloon session end <session-id>                # End a session
bloon session update <session-id> --task <id> # Link session to task
bloon session list [task]                     # List sessions
bloon focus <task>                            # Set current task focus
bloon unfocus                                 # Clear task focus

# Task decomposition (coach-then-apply; docs/decompose.md)
bloon decompose <task>                        # Coaching packet: item IDs, brief, rules, schema
bloon decompose <task> --units @plan.json     # Validate an agent-written unit plan, preview
bloon decompose <task> --units @plan.json --execute   # Create units, blocks links, closers
bloon decompose <task> --refresh              # Packet with item ownership and changes
bloon decompose <task> --units @plan.json --refresh --execute  # Re-plan; --confirm to touch
                                              # in-progress or done subtasks
bloon decompose <task> --per-item --execute   # One subtask per done_when item
bloon decompose <task> --define '- A\n- B'    # Set done_when then decompose
bloon decompose <task> --json                 # Machine-readable output
bloon done <gate-unit> --operator             # Only the operator closes a gate unit

# Work queue (persists across context loss)
bloon queue add <task>               # Add task to end of queue
bloon queue add <task> --top         # Add at front of queue
bloon queue set <id1> <id2> <id3>    # Replace entire queue (atomic)
bloon queue list                     # Show queue in order
bloon queue next                     # Get next unblocked task
bloon queue remove <task>            # Remove from queue
bloon queue move <task> <position>   # Reorder within queue
bloon queue clear                    # Clear entire queue

# Task suggestions
bloon suggest                        # Top 5 candidates for current project
bloon suggest --global               # Across all projects
bloon suggest --limit 3 --json       # JSON output for AI parsing

# Task audit
bloon audit -p <project>             # Check for quality issues (missing done_when, stale, etc.)
bloon audit -p <project> --json      # JSON output for CI integration

# Hooks (Claude Code integration)
bloon hooks install                  # Configure hooks in settings.json
bloon hooks install --global         # Install to ~/.claude/ for all projects
bloon hooks status                   # Check installation status
bloon hooks list                     # List available hooks
bloon hooks check                    # Validate hook configuration

# Editing, history and revert (docs/edit-safety.md)
bloon edit <task> --add-tag a,b      # Add tags (--rm-tag removes; both repeatable)
bloon edit <task> --replace-tags a   # Overwrite all tags; a bare --tags is add-only
                                     # and refused if it would drop a tag
                                     # Every edit prints a before -> after diff
bloon history <task>                 # Field-level changes recorded on this machine
bloon revert <task> --field tags     # Restore the value before the latest change
                                     # (--event N for an older one)

# Diagnostics
bloon doctor                         # Health check: Python, source, skills, AI tools, project
bloon doctor --json                  # Machine-readable; stable checks[].name keys for AI agents
bloon doctor --strict                # Treat warnings as failures (exit 1 on any warning)

# Reading a task (human-facing; read-only)
bloon read <target>                  # Render task in the terminal (rich): comments,
                                     # done_when, and the primary attachment inline
bloon read <target> --markdown       # Emit the whole task as one markdown document
                                     # (paste an entire task into an agent session)
bloon view <target>                  # Render a self-contained HTML file and open it.
                                     # No server. Works offline. Default reading surface.
bloon view <target> --no-open        # Write the artifact, print the path, don't launch
bloon view <target> --link           # Print [bl-152](...) to paste into a reply
bloon serve                          # Foreground live server (Ctrl-C to stop), loopback only

# Task handoff (normal sync eligibility)
bloon context TASK_ID                # JSON with the primary brief and retrieval instructions
bloon context TASK_ID --markdown     # Eligible primary text before Comments
```

Focus is stored in the local database under the physical worktree root. Session start reads
that row; frequently run shell hooks read a derived cache under the user's state directory.

**Targets** for `read`/`view` accept more than an ID, because the common request is spoken
rather than typed ("open the one we just made", "open its umbrella"):

| Target | Resolves to |
|---|---|
| `bl-152` | that task (aliases resolved) |
| `latest` | most recently created task in the cwd-detected project (`--global` widens) |
| `focus` | the current focus task |
| `umbrella` / `parent` | the immediate parent |
| `root` | the topmost ancestor |

**Alias policy for the reading surfaces** (recorded deliberately, not left implicit): `open`,
`web`, `browse`, and `preview` all resolve to `view`; `cat` resolves to `read`. These are the
verbs an agent reaches for when a user says "open it" or "show me that issue", and per the
CLI design principle above the tool should match what AIs naturally expect rather than making
them guess the one true spelling. `serve` gets no alias: starting a server is an explicit act
and should be typed explicitly.

**Make task IDs clickable when you mention them.** A reply that says "bl-152 is blocked by
bl-149" gives the reader two IDs and a retyping job. `bloon view <id> --link` prints a
markdown link whose destination is guaranteed to resolve, so paste that instead:

```
$ bloon view bl-152 --link
[bl-152](file:///Users/you/.local/state/bloon/view/bl-152.html)
```

`--link` always writes the artifact and emits a `file:` URI, and that choice is the point of
it. `bloon serve` is foreground, so it stops when its terminal does, while a `--link` URL is
written into a reply for someone to click later: a served link is live but outlives nothing.
The file still opens tomorrow, and the page says how old it is. `--link --served` asks for
the live URL explicitly, and probes that server for *this task* before emitting it, because a
server running against a different database answers `/` and 404s the task. Terminals linkify a
`file:` URI; they do not linkify a bare path, which is why `--print-url` (still a path, for
shell composition) is the wrong thing to paste into prose.

A `file:` link is a snapshot. Clicked hours later out of a scrolled-back transcript it
shows the task as it was, not as it is, so past 15 minutes old the page opens with a
banner giving its age and the refresh command. It cannot regenerate itself: a `file:`
page has no way to run a command, and the page does not pretend otherwise. Clicking the
command copies it, which is the honest version of a refresh button. Links that stay
current are what `bloon serve` is for.

These commands are **read-only by construction**: every database connection is opened with
SQLite `mode=ro` plus `PRAGMA query_only=ON`. This is a correctness requirement, not a
scoping preference. The reading surface never mutates the database, so it never enqueues a
sync push and never races a write from another machine (see `docs/cloud-sync.md`).

`bloon view` writes its artifact to `~/.local/state/bloon/view/<task-id>.html` (mode `0600`
in a `0700` directory, `XDG_STATE_HOME` honored), not `/tmp`, because a page carries a whole
task brief. The filename is deterministic per task, so a path printed earlier still opens
that task. Artifacts are regenerable and carry no state of their own, so retention is blunt:
`bloon view --cleanup` drops anything older than 14 days and `--older-than 0` drops all of
them.

Task content is untrusted input: comments and attachments are agent-authored and may contain
text ingested from the web. All markdown renders with raw HTML escaped, links pass a
scheme allowlist, and attachments are classified by *safety* rather than by MIME guess, so
HTML and SVG attachments are always downloads and never render inline.

## Execution Skill (/execute)

For complex multi-phase work (3+ done_when items), use `/execute bl-XXX` to drive a task to completion through specialized agent delegation. The skill:

1. Plans work units with coach-then-apply (`bloon decompose`, then `--units @plan.json --execute`)
2. Routes each unit by its kind and spawns the appropriate agent (research, design, impl, audit); gate units wait for the operator
3. Uses the bloon task tree as the sole state machine (no state.json)
4. Recovers naturally from context exhaustion (task tree + artifacts in /tmp/ persist)

Use `/execute` after the definition gate (done_when is approved). For simple tasks, implement directly without the skill.

See `skills/execute/SKILL.md` for full documentation.

## Work Alignment

Run `bloon init` at the start of a work session to align with the current project. It auto-detects the project type and performs appropriate initialization:

- **New project**: Creates `project-config.yaml`, registers project in bloon, suggests task prefix
- **External PM** (Linear/GitHub): Syncs assigned issues, creates shadow tasks, detects stale shadows
- **Bloon-only**: Shows task statistics by priority, suggests focus task

By default, `bloon init` auto-sets focus to the highest priority in-progress task (or open if none in progress). Control this with:
- `--no-focus` flag to skip auto-focus
- `task.autofocus: false` in project-config.yaml to disable permanently for a project

### /work-alignment Skill

For deeper project state analysis, use the `/work-alignment` skill. This provides LLM-powered synthesis of multiple data sources into a workflow roadmap.

**Trigger phrases:**
- `/work-alignment`
- "where are we at"
- "help me get oriented"
- "workflow roadmap"

The skill gathers data from `bloon init --json`, git history, and optionally Contextify, then produces a synthesized report with:
- Project state summary
- Recent context and commit themes
- Current focus analysis
- Recommended next steps
- Context gaps

Use this when returning to a project after time away, feeling lost, or needing AI-synthesized recommendations beyond raw data.

## Claude Code Hooks

Bloon integrates with Claude Code via lifecycle hooks for session tracking.

```bash
# Install hooks in a project
bloon hooks install          # Install to current project's .claude/
bloon hooks install --global # Install to ~/.claude/ for all projects
bloon hooks install --force  # Overwrite existing hooks

# Check installation status
bloon hooks status           # Show what's installed
bloon hooks list             # List available hooks
```

**Key concept:** Context exhaustion (running out of context mid-task) is the primary failure mode. SessionEnd hooks may not fire during a crash. Use incremental checkpointing via PostToolUse hooks to persist progress.

## Quick Commands

```bash
# Development
uv run bloon --help           # Run via uv
uv run pytest                 # Run tests

# Installation (for local use)
uv tool install -e .          # Editable install, no cloud sync
```

## Git Hooks

The repo uses `.githooks/` (configured via `core.hooksPath`):

- **pre-push**: Runs syntax and lint checks before pushing to main
- **post-merge**: Maintainer convenience that reinstalls an editable tool install after pulls on `main`; see the script header

## Architecture

```
~/.local/share/bloon/
└── bloon.db                  # Global SQLite database

~/.config/bloon/
└── config.yaml               # Project registry and settings
```

**Design spec:** See `docs/design-spec.md` for full specification.

## Multi-Machine Sync

**Valt is the recommended sync method.** Each machine keeps its own local database and syncs task rows, comments, refs, links, aliases and attachments through a Valt server at command boundaries. There is no shared database file and no single-writer constraint. Two machines can both write; the server keeps identity by UUID, logs server-wins conflicts, hands out disjoint friendly-id ranges, and propagates deletes as tombstones.

Set it up once per machine:

```bash
uv tool install -e . --with-editable /path/to/valt --python 3.13 --force   # or --with git+https://github.com/banagale/valt
bloon cloud setup                        # configure server URL and API key
bloon cloud pull                         # explicit initial reconciliation
bloon cloud backfill                     # once per machine: upload existing content
bloon cloud status                       # confirm auto-sync is enabled
```

The initial `bloon cloud pull` is a safety gate: it adopts existing remote rows before the client is allowed to push. After that, eligible commands pull recent changes before running and push pending changes after succeeding. `bloon read`, `bloon view`, and `bloon serve` stay read-only and never sync. Set `BLOON_AUTO_SYNC=0` to pause automatic sync.

See `docs/cloud-sync.md` for the full behavior: offline retry with backoff, paced manual push for large backlogs, content sync and backfill, and the `bloon cloud status` fields. A new table must be classified as synced or machine-local in `src/bloon/sync_registry.py`; a test enforces it.

**Dropbox shared-DB sync is deprecated (legacy recovery only).** The older method pointed every machine's `database.path` at `~/Dropbox/bloon/bloon.db` and relied on strict single-writer discipline, because SQLite plus Dropbox cannot merge concurrent writes and produced `bloon (*conflicted copy*).db` files. Do not set up new machines this way. If you inherit a Dropbox-synced setup with conflict copies, `docs/conflict-reconciliation.md` explains how to reconcile them before migrating to Valt.

## Code Style

- Python 3.13+
- Type hints everywhere
- Black formatting, ruff linting
- Click for CLI framework
- SQLite via sqlite3 stdlib (no ORM)

## Testing

```bash
uv run pytest                 # All tests
uv run pytest -x              # Stop on first failure
uv run pytest -k "test_add"   # Run specific tests
```

### Fixture and Content Hygiene (REQUIRED)

Committed tests, fixtures, examples, docs, comments, snapshots, and sample output must use abstract placeholder data only. Do not embed real organization names, product names, project names, repository owners, tracker team keys, issue IDs, task IDs from live work, personal names, email addresses, account IDs, URLs, branch names, paths, or internal tool names.

Use neutral placeholders that describe the role of the value: `product`, `orchestrator`, `example`, `project`, `TEAM-123`, `pd-1`, `user@example.test`, `example/repo`, `/tmp/example`, and similar synthetic values. If a fixture needs multiple projects or people, name them by role or ordinal, not by a real-world brand or person.

Before committing, scan changed text files for accidental real branding or personal data. If the exact value came from a live task, repo, customer, employee, local machine, browser history, or private workflow, replace it with an abstract fixture value.

### Test Isolation (REQUIRED)

**All tests MUST use an isolated temporary database.** Tests that don't isolate will pollute the user's real database with test data.

```python
def test_example():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Your test code here...
        result = runner.invoke(main, ["add", "Test task", "-p", "product", "--prefix", "pd"])
        assert result.exit_code == 0
```

**Key requirements:**
1. Create a temp directory with `tempfile.TemporaryDirectory()`
2. Set `BLOON_DB_PATH` in `runner.env` to point to a temp DB
3. Use `-p <project>` to specify project (it's a flag, not positional)
4. Use `--prefix` when creating tasks in a new project (avoids interactive prompt)
5. Use `_extract_task_id(result.output)` to parse task IDs (handles "Registered project" messages)
6. Use `--global` on `list`, `ready`, `blocked`, `search` when testing cross-project (cwd auto-detects "bloon" project)

## Commit Guidelines

- Conventional commits: `feat:`, `fix:`, `docs:`, `refactor:`, `test:`
- Keep commits atomic
- No AI attribution in commits

## Working Files

Do not commit scratch material (research notes, prompts, audits, analyses). `docs/` is for permanent user and design documentation only. The artifact watcher, which attaches `/tmp` files to tasks, is described under "Artifact Collection" in `docs/design-spec.md`.

## Contributing

Open a pull request against `main`. Keep commits atomic with conventional prefixes, run `uv run pytest` and `uv run ruff check src tests` before pushing, and follow the content hygiene rule above for anything you commit.
