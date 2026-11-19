<p align="center">
  <img src="assets/logo.png" width="100" alt="Bloon logo">
</p>

# Bloon

Cross-project task management for humans and AIs. Manage a handful or a hundred personal and professional projects from the command line.

## Why Bloon?

**AI sessions start fresh.** Each new Claude/Codex session has no memory of what tasks exist, what's blocked, or what was completed yesterday.

**Keep public tickets focused on what your team needs to see.** Linear and GitHub aren't designed to hold the volume of background research necessary to guide agents through a large task. Bloon shadows your official issues so you can add comments and attach files privately, off the public timeline. Enrich the shadow as your conversations progress; only conclusions need to land upstream.

**Multiple projects, no single view.** When juggling 3-10 projects, there's no unified way to see "what's the most important thing across everything?"

**Completion context vanishes.** Checking off a markdown checkbox doesn't capture when, why, or what commit shipped the fix.

**Dependencies live in your head.** Flat lists can't express "deploy script blocks CI setup" or "these three tasks are duplicates."

Bloon fixes these by providing a lightweight SQLite database with CLI access, designed for both human and AI operation.

## How is Bloon different from Beads?

[Beads](https://github.com/gastownhall/beads) (`bd`) is the best-known agent-first tracker, and a good one. Both give agents a dependency-aware CLI with JSON output and a "what is ready" view. They differ in where the data lives.

- **One global store versus one store per workspace.** Bloon keeps every project in a single SQLite database, so "what matters most across everything" is one query. Beads keeps a database inside each repository and can aggregate several of them (`bd repo` hydration and routing). Choose Bloon if your work spans many unrelated repos; choose Beads if you want the tasks to travel with each repo's history.
- **Tasks stay out of your Git history.** Bloon's state is not committed to the repositories it tracks. Beads' current storage is an embedded [Dolt](https://github.com/dolthub/dolt) database, synced between machines with `bd dolt push` and `pull`.
- **Sync is optional and self-hosted.** Bloon works on one machine with no setup. For several machines, it can sync through a Valt server you run (see [Valt cloud sync](docs/cloud-sync.md)). Beads' concurrent-writer setups can need a `dolt sql-server`.
- **No daemon.** Bloon never starts a background process. Current Beads also runs in-process by default (its old daemon was removed in v0.59), so this is no longer a point of difference from default Beads.
- **Queue, sessions and shadows.** Bloon adds a work queue that survives context loss, session tracking, private comments and attachments on shadows of Linear or GitHub issues, and decomposition from "done when" criteria.
- **Where Beads is stronger.** Beads has a richer typed dependency graph (`discovered-from`, conditional and waiting edges), explicit ready-work reasoning, gates and formulas for multi-agent workflows, and a much larger community.

Other tools in this space include [Task Master](https://github.com/eyaltoledano/claude-task-master) and [Backlog.md](https://github.com/MrLesk/Backlog.md), which keep tasks as files in each repository, and hosted trackers such as Linear, GitHub Issues and Jira, which now expose agent interfaces of their own. These descriptions reflect each project's public documentation in November 2026 and may drift.

## Features

The basics you'd expect:

- **Priorities** - P0 critical through P3 low (accepts `p1`, `high`, `urgent`, etc.)
- **Due dates & deferrals** - Schedule and snooze tasks
- **Hierarchies** - Parent tasks with subtasks
- **Blocking** - Track dependencies between tasks
- **Attachments** - Store files with tasks (screenshots, receipts, docs)
- **References** - Link to Linear tickets, GitHub issues, URLs, markdown files
- **Search** - Find tasks by keyword or reference pattern

Features for AI-assisted workflows:

- **Session tracking** - Link conversations to tasks, detect interrupted sessions
- **Work alignment** - Focus tracking, time logging, status line integration
- **Git integration** - Auto-capture commit and branch when completing tasks
- **Comments & activity log** - Append-only history for context across sessions
- **Task relationships** - Link related, blocking, or duplicate tasks
- **JSON output** - Commands that report data accept `--json`; under `--json` failures are one `{"error": ...}` document on stderr (stdout stays empty) with a nonzero exit. These commands do not accept `--json`: <!-- no-json:start -->`archive`, `attachment dump`, `attachment export`, `attachment remove`, `attachment show`, `block`, `cloud backfill`, `cloud conflicts`, `cloud pull`, `cloud push`, `cloud setup`, `cloud status`, `daemon install`, `daemon logs`, `daemon start`, `daemon stop`, `delete`, `gc`, `link`, `project add`, `project delete`, `project detect-path`, `project migrate`, `project set-path`, `read`, `ref`, `reopen`, `serve`, `start-gather`, `unblock`, `unlink`, `view`<!-- no-json:end -->.
- **Shadow tickets** - Private notes layer for external issue trackers
- **Multi-machine sync** - Optional, via a self-hosted [Valt](https://github.com/banagale/valt) server: automatic offline-first sync of tasks, comments, refs, links and attachments during ordinary CLI use

```
                              +------------------+
                              |      Bloon       |
                              |   Task Manager   |
                              +--------+---------+
                                       |
          +----------------------------+----------------------------+
          |                            |                            |
+---------v---------+       +----------v----------+      +----------v----------+
|   Project: app    |       |  Project: backend   |      |  Project: infra     |
|   Prefix: ap-     |       |  Prefix: be-        |      |  Prefix: if-        |
+-------------------+       +---------------------+      +---------------------+
| ap-1 Add login    |       | be-1 API endpoints  |      | if-1 Setup CI       |
| ap-2 Fix nav bug  |       | be-2 Auth service   |      | if-2 Deploy script  |
+-------------------+       +---------------------+      +---------------------+
          ^                           ^                            ^
          |                           |                            |
   Claude Code              Claude Code / Codex              Claude Code
   Session A                    Session B                     Session C
```

## Task Lifecycle

Tasks evolve through phases: **Captured** (just a title) --> **Research** (exploring the problem) --> **Defined** (success criteria set) --> **Decomposed** (broken into subtasks) --> **In Progress** --> **Done**.

The core principle: bloon stores intent (`done_when`), AI generates execution (subtasks). A task's success criteria are the stable artifact. The subtasks to get there change based on current context, tools, and project state.

```bash
bloon add "Implement search"                          # Captured
bloon edit bl-1 --desc "FTS5 latency issues..."       # Research
bloon edit bl-1 --done-when "- Index covers tags..."  # Defined
bloon decompose bl-1 --execute                        # Decomposed
bloon list --phase defined                            # Query by phase
```

See [docs/task-lifecycle.md](docs/task-lifecycle.md) for the full philosophy.

## Setup

Requires **Python 3.13+** and [`uv`](https://docs.astral.sh/uv/).

```bash
# 1. Install the CLI
uv tool install --python 3.13 git+https://github.com/banagale/bloon
#    or, from a clone (editable, so `git pull` updates the CLI):
#    git clone https://github.com/banagale/bloon && cd bloon && uv tool install -e . --python 3.13

# 2. Optional: install the skills (enables /bloon, /start, /execute, /shadow in Claude Code + Codex).
#    The CLI works without them; `bloon doctor` just reports them as a warning.
bloon skills install

# 3. Initialize bloon in an existing project
cd ~/code/your-project && bloon init
```

`bloon init` shows the settings it detected and asks for confirmation. With no terminal on stdin (scripts, CI, AI agents) it stops with "Re-run with --yes" instead of guessing, so pass `bloon init --yes` there, or preview first with `bloon init --dry-run --json`.

Verify the install end-to-end with `bloon doctor` — it reports Python version, source dir, skills links, AI-tool detection, and project state in one pass.

Then open the project in Claude Code, Codex, or Cursor and run **`/start`**. That's it — `/start` picks up focus/queue, and if your project has an `AGENTS.md` without a Task Management section it'll offer to add one in your existing doc style.

If slash commands don't appear, run `bloon skills status` to verify the symlinks.

Optional: `bloon hooks install` adds session tracking, status line, and crash-recovery hooks for Claude Code.

Optional multi-machine task sync runs through [Valt](https://github.com/banagale/valt),
a sync server you host yourself. Install bloon with the Valt client alongside it:

```bash
uv tool install --python 3.13 git+https://github.com/banagale/bloon --with git+https://github.com/banagale/valt
```

After `bloon cloud setup` (your server URL and API key) and the safety-gated
initial `bloon cloud pull`, configured
clients pull periodically at command boundaries and push local task changes
after successful commands. See [Valt cloud sync](docs/cloud-sync.md) for offline
semantics, status, recovery commands, and the one-time `bloon cloud backfill`.

> **Editable installs:** run `uv tool install -e .` from your canonical checkout, not a disposable worktree. The install remembers the path it was run from.

### Citing tickets to people

When citing ticket IDs to a person in a message, report, or question, include a
few words about each ticket's topic, unless it was the subject of the immediately
preceding exchange. A bare list of IDs is never enough. Run
`bloon label pd-1 pd-2` to retrieve canonical IDs and titles together;
`--json` returns structured results. Shorten a title only when its meaning
remains clear.

### For AI agents setting up bloon

When a user asks to set up bloon in a repo:

1. Verify `bloon` is installed: `command -v bloon`. If missing, walk the user through Setup above.
2. Run `bloon doctor --json` to confirm the install is healthy end-to-end (Python version, source dir, skills links, umbrella, AI tools). The stable `checks[].name` keys (`python`, `worktree`, `claude_links`, `umbrella`, `agents_md`, ...) let you key off specific failures without parsing prose. Add `--strict` to treat warnings as failures before bootstrapping.
3. In the target repo, run `bloon init --dry-run --json` to preview, then `bloon init --yes`.
4. Tell the user to run `/start` in their AI editor (or run it yourself if you are that editor).

## Quick Start

```bash
bloon add "Implement login flow" --priority 1   # Project auto-detected from cwd
bloon ready                                     # See what's unblocked
bloon done <task-id> --note "Shipped in PR #42" # Captures git commit + branch
```

### Project detection

Commands that need a project (`add`, `list`, `ready`, `blocked`, `search`, `tree`, `status`, `sync`, `read latest`) look for `project-config.yaml` in the current directory and then in each parent directory, and use its `repo:` as the project. `bloon init` creates that file and registers the project, deriving the task prefix from the directory name; register with `bloon project add NAME --prefix XX` first if you want a specific prefix. Outside any project directory:

- `add` fails and asks for `-p/--project`.
- `read latest` fails; add `--global` or `-p NAME`.
- `list` and `ready` fall back to every project, so pass `-p NAME` when you want one.

`-p` always means the project. Priority is `--priority`, and `bloon add -p high "Title"` is rejected with a hint rather than creating a project called `high`.

### Priorities and dates

`--priority` accepts `0`-`3`, `p0`-`p3` (any case), and the words `urgent` (P0), `high` (P1), `medium` or `normal` (P2) and `low` (P3). A task added without one is P2. Anything else, including `4`, is rejected.

`--due` and `--defer` accept `YYYY-MM-DD`, `today`, `tomorrow` and relative offsets such as `+7d`. Other spellings (`1w`, `next monday`, `12/01/2026`) are rejected.

## Workflows

How bloon is actually used. The CLI commands shown are what the AI runs; what you type is the natural-language ask.

### Drive substantial work end-to-end

For multi-phase work, the pattern is: write a brief, create a bloon issue with done_when, attach the brief, then `/execute`. The `/shadow` skill automates exactly this sequence (brief -> shadow -> done_when): it calls `/tech-briefing` to author the brief, creates the shadow, attaches the brief as primary, and derives a verification-mode-tagged `done_when`. `/execute` then drives the shadow, using normal implementation and verification gates by default. Invoke `/tdd` directly or explicitly ask `/execute` to include TDD when the heavier red/green/refactor loop is worth the cost. The manual steps below remain valid; `/shadow` is the one-shot path.

```
You:  write a tech brief for adding rate limiting on /search to /tmp/
      then create a bloon issue from it and attach the brief
      also reference /var/log/api.log so the issue points at the failing requests
AI:   1. Writes /tmp/rate-limit-brief.md
      2. bloon add "Add rate limiting on /search" -p api --priority 1 \
           --done-when "<bullets pulled from the brief>"
      3. bloon attachment add bl-NNN /tmp/rate-limit-brief.md \
           --label "Tech brief: rate limiting design"
      4. bloon ref bl-NNN --add "file:/var/log/api.log|API access log"

You:  /execute bl-NNN
AI:   decomposes, dispatches subagents (research/design/impl/audit),
      runs a review pass (an external reviewer skill if you have one
      installed, otherwise a built-in self-review), merges to main.
```

Two flavors of the same pattern:

- **Brief-first** when you have enough up-front thinking that the brief drives the `done_when`.
- **Done_when-first** when you don't need a separate brief; just dictate the bullets and `/execute` drafts them via escort mode if absent.

### Smaller workflows

```
# Capture a follow-up mid-session
You:  add a bloon issue to follow up on the rate-limiting work
AI:   bloon add "Follow up on rate-limiting work" --priority 2

# Bookend a session
At session start: /start    # loads focus or queue, suggests a task if neither
At session end:   commit or file what is left, then `bloon status`  # (a /wrap skill is not bundled)

# Triage and pick the next task
You:  /triage                          # review and clean stale tasks
You:  /execute bl-NNN                  # drive a defined task to done
```

## Commands

### Task Management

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

### Querying

```bash
bloon ready                         # Unblocked tasks ready to work
bloon ready -p PROJECT              # Filter by project
bloon ready --tags urgent           # Filter by tags
bloon list                          # All open tasks
bloon list --status done            # Completed tasks (open, in_progress, done, archived, closed)
bloon list --sort priority          # Sort by priority, due, newest, title
bloon list --include-parents      # Also show parents (hidden by default when their children are listed)
bloon tree bl-1 --all              # Whole hierarchy including done children
bloon list --format csv             # Output as CSV (also: markdown, json)
bloon blocked                       # Tasks with blockers
bloon search "keyword"              # Search titles, descriptions, and comments
bloon search pd-123                 # Find an exact internal task ID (case-insensitive)
bloon search "--primary"            # Unknown option-looking queries are auto-treated as text
bloon search --ref "linear:TEAM-123" # Search by external reference pattern
bloon tree -p PROJECT               # Hierarchical view
bloon subtasks TASK_ID              # Direct subtasks
bloon phases TASK_ID                # Only Phase-prefixed subtasks
bloon status                        # Bird's-eye view: in progress, recent activity
bloon stats -p PROJECT              # Project health metrics
```

### Comments & Activity

```bash
bloon comment TASK_ID "message"     # Add comment
bloon comment TASK_ID --list        # View comments
bloon log TASK_ID                   # Activity history
bloon log TASK_ID --limit 10        # Last 10 events
bloon checkpoint TASK_ID "message"  # Log a progress checkpoint
bloon commits TASK_ID               # Commits recorded against the task
```

### Task Relationships

```bash
bloon link A blocks B               # A blocks B
bloon link A relates-to B           # Related tasks (relates_to also works)
bloon link A duplicates B           # A duplicates B
bloon link A spawned-from B         # A was split out of B (spawned_from also works)
bloon unlink A blocks B             # Remove link
```

### References

```bash
bloon ref TASK --add "url:https://...|Description"  # Add with description
bloon ref TASK --add linear:PROJ-123               # Add without description (types: linear, github, gh, url, pr, branch, commit, file, doc, markdown, md)
bloon ref TASK --add github:org/repo#42             # GitHub issue
bloon ref TASK --rm url:https://old-link.com        # Remove reference
bloon ref TASK                                      # List references
```

### Attachments

```bash
bloon attachment add TASK ./file.pdf        # Attach file to task
bloon attach TASK ./file.pdf                # Shorthand for attachment add
bloon attachment add TASK ./img.png --label "Screenshot"
bloon attachment add TASK FILE --primary     # Set as canonical primary (demotes any existing primary on the task)
                                        # Same as --label primary; --primary with any other --label is an error
bloon attachment list TASK              # List attachments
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
bloon gc --attachments                  # Clean orphaned attachments
bloon verify --attachments              # Check integrity
```

### Reading a Task

Human-facing and read-only: these never write to the database or sync.

```bash
bloon read TASK_ID                  # Render the task in the terminal
bloon read TASK_ID --markdown       # Whole task as one markdown document
bloon read TASK_ID --markdown --include-claim  # Also emit claiming machine/session/agent (omitted by default)
bloon view TASK_ID                  # Self-contained HTML page, opened in your browser
bloon view TASK_ID --link           # Print a clickable file: link to the page
bloon serve                         # Live local server (127.0.0.1) until Ctrl-C
```

Targets accept more than an ID: `latest`, `focus`, `parent` (or `umbrella`) and `root`. `latest` is the newest task in the detected project, so outside a project directory it needs `--global` or `-p NAME`.

HTML and SVG attachments are never rendered inline: they are download-only, and `attachment dump` skips them as "not inlined: unsafe markup".

### Work Queue and Suggestions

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

### Blocking

```bash
bloon block TASK_ID --by "reason"   # Block by external reason
bloon unblock TASK_ID --from "..."  # Remove one blocker (task ID or text)
bloon unblock TASK_ID --all         # Remove every blocker (bare unblock lists them)
```

### Projects

```bash
bloon project list                  # List projects
bloon project add NAME --prefix XX  # Register project (name: letters, digits, . _ -)
bloon project migrate               # Migrate task IDs after prefix change
bloon project set-path NAME PATH    # Set filesystem path (cwd detection needs project-config.yaml: run bloon init there)
bloon project detect-path NAME      # Auto-detect project path
```

### Work Alignment

Track focus and time across sessions. Detect interrupted sessions for crash recovery.

```bash
bloon init                      # Initialize work alignment for current project
bloon init --yes                # Skip confirmation prompts
bloon init --no-focus           # Don't auto-set focus
bloon init --status in_progress # Filter external issues by status
bloon focus TASK_ID             # Set current worktree's local database focus
bloon unfocus                   # Clear focus
bloon time TASK_ID              # Time across ended sessions; an open session is shown separately
bloon session start TASK_ID --session-id ID   # Begin tracking (the hooks do this automatically)
bloon session end ID                          # End it; only ended sessions count toward `bloon time`
bloon session list              # List all sessions
bloon session list TASK_ID      # Sessions for a task
bloon session check             # Check for interrupted sessions
bloon focus-history             # Focus transitions over time
bloon summary TASK_ID           # Session summary, written to /tmp/session-summary-*.md unless --output PATH (--attach also links it to the task)
bloon pulse TASK_ID             # Alignment check for a task
bloon drift                     # Has recent work drifted from the focused task?
bloon worktrees                 # Worktrees and the task each one is focused on
```

For deeper analysis, use the `/work-alignment` skill (trigger: "where are we at", "workflow roadmap"). It synthesizes bloon state, git history, and Contextify into an AI-powered workflow roadmap with recommended next steps.

### Skills

Install bloon's bundled skills (`/bloon`, `/start`, `/execute`, `/shadow`, `/tech-briefing`, `/tdd`, `/triage`, `/bloon-resume`, `/work-alignment`) so Claude Code, Codex, and Cursor can discover them:

```bash
bloon skills install            # Per-skill links into ~/.claude/skills/ + ~/.agents/skills umbrella
bloon skills install --codex-legacy   # Also create ~/.codex/skills (older Codex builds)
bloon skills install --claude-only    # Skip the ~/.agents umbrella
bloon skills install --force          # Replace existing non-symlink files (real dirs are never deleted)
bloon skills uninstall          # Remove bloon-owned symlinks (skips non-bloon symlinks and real dirs)
bloon skills uninstall --keep-umbrella   # Remove per-skill links but leave ~/.agents/skills in place
bloon skills status             # Show installed state, dangling links, umbrella status
bloon skills list               # List available skills with descriptions
```

The bundled skills and their roles:

| Skill | Role |
|-------|------|
| `/start` | Orient a session: load focus/queue, suggest the next task, force the task list. |
| `/bloon` | Natural-language access to the full bloon CLI (add, query, comment, attach, etc.). |
| `/bloon-resume` | Switch mid-session to a specific task and reload its context. |
| `/shadow` | Turn a problem (from the conversation or a tracker issue) into an enriched bloon shadow ready for `/execute`: authors the brief, attaches it, and derives a verification-mode-tagged `done_when`. |
| `/tech-briefing` | Author a bounded, code-grounded engineering brief (scoped inventory, implementation or diagnostic plan, tagged behavior list) to `/tmp/`; the authoring step `/shadow` calls. |
| `/tdd` | Run an explicitly requested multi-agent red/green/refactor loop at implementation time over the `[behavioral]` bullets. |
| `/execute` | Drive a bloon task from definition through completion via specialized agents and auto-`/shadow` for a tracker ref with no shadow; TDD is opt-in. |
| `/triage` | Review and clean stale tasks; rebalance priorities. |
| `/work-alignment` | Synthesize bloon state, git history, and Contextify into a workflow roadmap. |

The canonical install layout is:

```
~/.claude/skills/<name>  -> <bloon-source>/skills/<name>
~/.agents/skills         -> ~/.claude/skills          (Codex / Cursor)
```

Idempotent: re-run after `git pull` to pick up new skills.

### Hooks

Install Claude Code hooks for automatic session tracking:

```bash
bloon hooks install             # Install globally (~/.claude/settings.json)
bloon hooks install --project   # Install to current project only
bloon hooks install --with-watcher  # Also install the artifact watcher (macOS, opt-in)
bloon hooks status              # Check installation status
```

**Notes:**
- Hooks run from source (no files are copied)
- Installation is idempotent and safe to run multiple times
- Settings are backed up automatically before modification
- Use `--replace-statusline` to replace existing non-bloon statusLine configs
- `hooks install` never installs the artifact watcher unless you pass `--with-watcher` (see Artifact Watcher below)

Hooks provide:
- **SessionStart** - Start tracking, detect interrupted sessions, inject recovery context
- **SessionEnd** - End session (best effort, may not fire on context exhaustion)
- **PostToolUse** - Checkpoint on git commits for crash recovery
- **UserPromptSubmit** - Detect task IDs in conversation, trigger focus
- **Status line** - Display `[task-id] Title | 45% ctx | 12min | $0.08`

### Artifact Watcher

A launchd job (macOS) that attaches files written to `/tmp` to the matching task, by task ID in the filename or `task_id`/`session_id` front matter.

It is off by default: `bloon hooks install` does not install it. Opt in with:

```bash
bloon daemon install            # Write the LaunchAgent plist and load it (also: hooks install --with-watcher)
bloon daemon start | stop | status | logs
```

The job uses the fixed launchd label `com.bloon.artifact-watcher` and scans `/tmp` every few minutes. `daemon install` refuses to replace a watcher that is already loaded from a different plist (another HOME or install); pass `--force` to take it over.

### Diagnostics

Single-shot health check for a bloon install. Read-only; never modifies anything.

```bash
bloon doctor                    # Human-readable report grouped by section
bloon doctor --json             # Machine-readable; AI agents key off checks[].name
bloon doctor --quiet            # Errors only; suppress ok/warning lines
bloon doctor --strict           # Treat warnings as failures (exit 1 if any warning)
bloon audit -p PROJECT          # Task quality issues (missing done_when, stale, ...)
bloon logs --tail 20            # Recent bloon error log entries
```

Covers Python version, source dir, worktree-rooted installs, skills links, umbrella, AI-tool detection, database access, and (if cwd is inside a project) `project-config.yaml` / AGENTS.md / hooks state. Exit codes: 0 healthy, 1 on any failed check (or warning under `--strict`), 2 if doctor itself errors.

### Bulk Operations

```bash
bloon bulk-add -p PROJECT << 'EOF'
[{"title": "Task one", "priority": 1}, {"title": "Task two"}, {"title": "Task three", "tags": "docs"}]
EOF
bloon bootstrap --scan --dry-run    # Propose tasks from existing project docs
bloon bootstrap --file candidates.json --yes
```

`bulk-add` reads a JSON array from stdin. Each object needs `title`; the optional fields are `priority`, `due`, `defer`, `owner`, `tags` (an array or a comma-separated string), `parent`, `description` and `done_when`. Every row is validated first, and if any row is invalid nothing is created. `parent` may name an existing task or one created earlier in the same array.

`bootstrap --file` takes a JSON array too, for example `[{"title": "Add login", "priority": 1, "tags": ["auth"], "source": "notes.md"}]`. Only `title` is required (priority defaults to 2) and `source` is recorded in the description. A bare object or `{"candidates": [...]}` is rejected. Candidates that match an existing task title in the project are skipped and listed.

### Legacy Dropbox Recovery

`bloon merge-conflicts` reconciles Dropbox conflict copies of the database from the deprecated shared-file sync method. It previews by default; `--apply` writes. See [docs/conflict-reconciliation.md](docs/conflict-reconciliation.md).

## Priority Levels

| Priority | Meaning |
|----------|---------|
| P0 | Critical - drop everything |
| P1 | High - do this week |
| P2 | Medium - default |
| P3 | Low - when time permits |

## Configuration

### Global Config

Config file: `~/.config/bloon/config.yaml`

```yaml
defaults:
  project: myproject
  owner: yourname
  priority: 2

database:
  path: ~/.local/share/bloon/bloon.db
```

### Project Config

Per-project settings in `project-config.yaml` (created by `bloon init`):

```yaml
repo: myproject
description: My project description

task:
  autofocus: true  # Auto-set focus during bloon init (default: true)

  # Optional: closing subtasks that `bloon decompose --execute` appends after
  # the subtasks from done_when (the preview lists them). If this key is
  # omitted, the same key in your user config (~/.config/bloon/config.yaml)
  # applies to every such project; if that is unset too, two defaults are
  # added: "Review: code review with no remaining P0/P1 issues" and
  # "Documentation: check and update affected docs (ops guides, env vars, API
  # docs, architecture)".
  # Set `enabled: false` on an entry to skip it, or set `closing_subtasks: []`
  # to add none. An entry is skipped when a subtask whose title starts with the
  # same text before the colon already exists.
  decompose:
    closing_subtasks:
      - id: review
        title: "Review: code review with no remaining P0/P1 issues"
        enabled: true
      - id: documentation
        title: "Documentation: check and update affected docs"
        enabled: true
```

## AI Integration

Bloon is designed for AI-operated workflows. It auto-detects sessions from environment variables:

| Variable | Source |
|----------|--------|
| `CLAUDE_SESSION_ID` | Claude Code |
| `CODEX_SESSION_ID` | Codex |
| `GEMINI_SESSION_ID` | Gemini |

### Claude Code / Codex Integration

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

## External Issue Tracker Integration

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

To pull your assigned issues in and create shadows for them in one pass:

```bash
bloon sync -p product                 # Report assigned issues and their shadow status
bloon sync -p product --create        # Also create shadows for unshadowed issues
```

The shadow ticket maintains a `linear:PROJ-9008` reference, so you can always trace back to the original issue. Your private notes, comments, and activity log remain in Bloon only.

<p align="center">
  <img src="assets/hero.png" width="400" alt="Bloon crew">
</p>

## Development

```bash
git clone https://github.com/banagale/bloon.git
cd bloon
uv sync

# Enable pre-push hook (syntax check before pushing to main)
git config core.hooksPath .githooks

uv run bloon --help
uv run pytest
```

### Linting

```bash
uv run ruff check src/        # Check for issues
uv run ruff check --fix src/  # Auto-fix what's possible
```

## About

Built by the team behind [Contextify](https://contextify.sh), which remembers what your AI sessions did; bloon tracks what they still need to do.

## License

MIT
