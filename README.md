<p align="center">
  <img src="https://raw.githubusercontent.com/banagale/bloon/main/assets/logo.png" width="100" alt="Bloon logo">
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

[Beads](https://github.com/gastownhall/beads) (`bd`) is another CLI task tracker built for coding agents. Both offer dependencies and a "what is ready" view. They differ in where the data lives.

- **One global store.** Bloon keeps every project in a single SQLite database, so "what matters most across everything" is one query. Beads keeps a database inside each repository and can aggregate several of them.
- **Not in Git.** Bloon's state is never committed to the repositories it tracks, so there are no task-file merge conflicts and no task churn in your history. Beads stores its data with the repository and syncs it between machines through a Git remote.
- **Minimal in comparison.** Bloon is a Python CLI over one SQLite file: no Dolt, no database server, no workflow engine of gates and formulas.

Other tools in this space include [Task Master](https://github.com/eyaltoledano/claude-task-master) and [Backlog.md](https://github.com/MrLesk/Backlog.md), which keep tasks as files in each repository, and hosted trackers such as Linear, GitHub Issues and Jira, which now expose agent interfaces of their own. These descriptions reflect each project's public documentation in November 2026.

## The name and the crew

<p align="center">
  <img src="https://raw.githubusercontent.com/banagale/bloon/main/assets/hero.png" width="360" alt="First Mate Tally holding up the ledger, Captain Dunn cheering, and Rally the parrot beside a checkmark flag">
</p>

A bloon is a doubloon: the gold coin with a checkmark on the logo. Every finished task earns one for the chest.

The crew sails the Backlog Seas. **Captain Dunn** is weathered and impulsive, and cares about one question: is it done? **First Mate Tally** keeps the ledger, knows the ship's business better than the captain, and is the one who actually keeps it running. **Rally**, the scarlet macaw, lost an eye to a nasty merge conflict and squawks whenever something is blocked.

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
- **JSON output** - Script against structured results, ordinary errors and batch outcomes. See the [JSON contract](https://github.com/banagale/bloon/blob/main/docs/commands.md#json-results-and-errors).
- **Shadow tickets** - Private notes layer for external issue trackers
- **Multi-machine sync** - Optional, via a self-hosted [Valt](https://github.com/banagale/valt) server: automatic offline-first sync of tasks, comments, refs, links and attachments during ordinary CLI use

## Task Lifecycle

Tasks evolve through phases: **Captured** (just a title) --> **Research** (exploring the problem) --> **Defined** (success criteria set) --> **Decomposed** (broken into subtasks) --> **In Progress** --> **Done**.

The core principle: bloon stores intent (`done_when`), AI generates execution (subtasks). A task's success criteria are the stable artifact. The subtasks to get there change based on current context, tools, and project state.

```bash
bloon add "Implement search"                          # Captured
bloon edit pd-1 --desc "FTS5 latency issues..."       # Research
bloon edit pd-1 --done-when "- Index covers tags..."  # Defined
bloon decompose pd-1                                  # Coaching packet for a unit plan
bloon decompose pd-1 --units @plan.json --execute     # Decomposed
bloon list --phase defined                            # Query by phase
```

See [docs/task-lifecycle.md](https://github.com/banagale/bloon/blob/main/docs/task-lifecycle.md) for the full philosophy.

## Setup

Requires **Python 3.13+** and [`uv`](https://docs.astral.sh/uv/).

```bash
# 1. Install the CLI (or: pipx install bloon)
uv tool install bloon
#    or, from a clone (editable, so `git pull` updates the CLI):
#    git clone https://github.com/banagale/bloon && cd bloon && uv tool install -e . --python 3.13

# 2. Optional: install the skills (enables /bloon, /start, /execute, /ready in Claude Code + Codex).
#    The CLI works without them; `bloon doctor` just reports them as a warning.
bloon skills install

# 3. Initialize bloon in an existing project
cd ~/code/your-project && bloon init
```

Before initializing, check the [project setup workflow](https://github.com/banagale/bloon/blob/main/docs/work-alignment-guide.md#project-types).
`bloon init --dry-run --json` previews setup without changing anything. For an
external PM project, initialization creates local shadows only after the
consent prompt or `--yes`.

Verify the install end-to-end with `bloon doctor` — it reports Python version, source dir, skills links, AI-tool detection, and project state in one pass.

Then open the project in Claude Code, Codex, or Cursor and run **`/start`**. That's it — `/start` picks up focus/queue, and if your project has an `AGENTS.md` without a Task Management section it'll offer to add one in your existing doc style.

If slash commands don't appear, run `bloon skills status` to verify the symlinks.

Optional. Run `bloon hooks install` for Claude Code session tracking,
recovery pointers, compaction checkpoints and a cached-focus status line.
Run `bloon hooks check` to verify the configured paths and compatibility.

Optional multi-machine task sync runs through [Valt](https://github.com/banagale/valt),
a sync server you host yourself. Install bloon with the Valt client alongside it:

```bash
uv tool install bloon --with valt
```

After `bloon cloud setup` (your server URL and API key) and the safety-gated
initial `bloon cloud pull`, configured
clients pull periodically at command boundaries and push local task changes
after successful commands. See [Valt cloud sync](https://github.com/banagale/bloon/blob/main/docs/cloud-sync.md) for offline
semantics, status, recovery commands, and the one-time `bloon cloud backfill`.

To upgrade later, run `uv tool upgrade bloon`; a cloud-sync install keeps its Valt client.

> **Editable installs:** run `uv tool install -e .` from your canonical checkout, not a disposable worktree. The install remembers the path it was run from.

## Quick Start

```bash
bloon add "Implement login flow" --priority 1   # Project auto-detected from cwd
bloon ready                                     # See what's unblocked
bloon done <task-id> --note "Shipped in PR #42" # Captures git commit + branch
```

### Project detection

Commands that need a project (`add`, `list`, `ready`, `blocked`, `search`, `tree`, `status`, `sync`, `read latest`) look for `project-config.yaml` in the current directory and then in each parent directory, and use `task.project` if set, otherwise `repo`. `bloon init` creates that file and registers the project, deriving the task prefix from the directory name; register with `bloon project add NAME --prefix XX` first if you want a specific prefix. Outside any project directory:

- `add` fails and asks for `-p/--project`.
- `read latest` fails; add `--global` or `-p NAME`.
- `list` and `ready` fall back to every project, so pass `-p NAME` when you want one.

`-p` always means the project. Priority is `--priority`, and `bloon add -p high "Title"` is rejected with a hint rather than creating a project called `high`.

### Priorities and dates

`--priority` accepts `0`-`3`, `p0`-`p3` (any case), and the words `urgent` (P0), `high` (P1), `medium` or `normal` (P2) and `low` (P3). A task added without one is P2. Anything else, including `4`, is rejected.

`--due` and `--defer` accept `YYYY-MM-DD`, `today`, `tomorrow` and relative offsets such as `+7d`. Other spellings (`1w`, `next monday`, `12/01/2026`) are rejected.

## Documentation

Find command examples, task workflows, configuration, recovery and development in the [documentation index](https://github.com/banagale/bloon/blob/main/docs/README.md).

## About

Built by the team behind [Contextify](https://contextify.sh), which remembers what your AI sessions did; bloon tracks what they still need to do.

## License

MIT
