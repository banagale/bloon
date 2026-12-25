<p align="center">
  <img src="https://raw.githubusercontent.com/banagale/bloon/main/assets/hero.png" width="100%" alt="The Bloon crew heads inland from their ship: First Mate Tally reads a treasure map with a green checkmark on it, Captain Dunn strides ahead toward a cave, and Rally the one-eyed scarlet macaw flies above them">
</p>

# Bloon

A command-line task manager for developers who work across repositories with coding agents: Claude Code, Codex, Gemini CLI, or any agent that can run shell commands.

*A bloon is a doubloon. Every finished task earns one for the chest.*

Close a coding session halfway through a bug fix. Tomorrow, open a new one and pick up the task with your investigation notes, attached files, and remaining work in one place.

Bloon keeps your projects in a local SQLite database. You can ask what's ready to work on across all of them, track what's blocking what, and link a task to a GitHub or Linear issue without posting your working notes to the tracker.

The CLI works on its own. Agent skills and multi-machine sync are optional.

## Set up with your coding agent

Paste this into Claude Code, Codex, Gemini CLI or the agent you use:

```text
Help me set up Bloon on this computer. Read
https://raw.githubusercontent.com/banagale/bloon/main/docs/agent-setup.md
and follow it with me.
```

Your agent looks at how you work, suggests a setup, and changes things only after you agree:

1. **Install** the `bloon` command.
2. **[Projects](https://github.com/banagale/bloon/blob/main/docs/agent-setup-projects.md).** It suggests your most active projects to start with, and shows what their task IDs will look like, such as `web-1`.
3. **[Skills](https://github.com/banagale/bloon/blob/main/docs/agent-setup-skills.md).** You pick the ones you want. They go where your agent reads skills, next to the ones you have.
4. **[Sync](https://github.com/banagale/bloon/blob/main/docs/agent-setup-sync.md).** If you work on the same projects from more than one computer, it suggests where to run a small sync server.

**If you are the agent,** follow the [setup guide](https://github.com/banagale/bloon/blob/main/docs/agent-setup.md) instead of the manual steps below.

## Install it yourself

Requires Python 3.13 or newer. With [uv](https://docs.astral.sh/uv/):

```bash
uv tool install bloon
```

Or use `pipx install bloon`.

## Quick Start

Try this with a new project called `demo`. The first command registers it with the task prefix `dm`.

```bash
bloon add "Reproduce the CSV export bug" -p demo --prefix dm
bloon add "Fix CSV quoting" -p demo --priority high
bloon link dm-1 blocks dm-2
bloon ready -p demo
```

Only `dm-1` is ready. The fix is waiting on the reproduction.

Record what you found, then finish the first task.

```bash
bloon comment dm-2 "Names containing commas split into two columns."
bloon done dm-1 --note "Reproduced with a two-column CSV."
bloon ready -p demo
```

Now `dm-2` is ready. In a fresh session, retrieve the task and your notes with one command.

```bash
bloon context dm-2 --markdown
```

Omit `--markdown` for JSON. Run `bloon ready --global` to see ready tasks across all your projects.

### Use Bloon in a repository

Run `bloon init` from the root of your repository to review the detected settings and create `project-config.yaml`. Preview the changes first with `bloon init --dry-run --json`.

Once configured, Bloon detects the project from that directory or its subdirectories. You can leave off `-p` when adding or listing tasks.

## Coding agents

Bloon comes with skills that let your coding agent look up tasks, prepare work, and resume an investigation. They are standard Agent Skills. Install the ones you want:

```bash
bloon skills list
bloon skills install bloon start bloon-resume
```

They go in `~/.agents/skills`, and in `~/.claude/skills` if you have Claude Code. Use `--dir` for another folder. Skills you already have are left alone.

Ask your agent to run the `start` skill (`/start` in Claude Code, `$start` in Codex). The skill checks your work queue and current focus, then suggests available work if there's nothing to resume.

Already know which task you want? Run `bloon-resume dm-2` the same way.

The session startup workflow uses Bash and `jq`. Run `bloon doctor` to check your installation and `bloon skills status` to inspect the installed skills.

Optional Claude Code hooks record session activity, save checkpoints before context compaction, and show the current task in the status line.

```bash
bloon hooks install
bloon hooks check
```

The hooks use Bash and `jq`. [Agent setup and integration](https://github.com/banagale/bloon/blob/main/docs/ai-integration.md) covers the details.

## Features

- **Plan your work.** Set priorities, due dates, and deferrals. Organize larger tasks into subtasks with explicit completion criteria.
- **Track dependencies.** Link blockers, duplicates, and related tasks. `bloon ready` filters out blocked and deferred work.
- **Keep the evidence.** Attach screenshots, logs, and design documents. Mark a brief as primary so its text can travel with the task handoff.
- **Connect to your issue tracker.** Reference GitHub and Linear issues, or import assigned Linear issues into Bloon. Comments and attachments stay off the external tracker.
- **Run agents in parallel.** Each Git worktree has its own focused task, and `bloon ready` skips tasks focused in other worktrees, so two agents don't pick up the same task.
- **Review what happened.** Search tasks and comments, inspect activity, and record a completion note. When available, `bloon done` also records the current Git commit and branch.
- **Read tasks anywhere you work.** Use `bloon read dm-2` in the terminal or `bloon view dm-2` for a browser snapshot.
- **Build your own tools.** Many commands support structured JSON output. See the [JSON contract](https://github.com/banagale/bloon/blob/main/docs/commands.md#json-results-and-errors).

## Optional multi-machine sync

If you work on several machines, you can synchronize tasks, comments, references, links, and attachments through a [Valt](https://github.com/banagale/valt) server you host yourself.

Install Bloon with the Valt client included.

```bash
uv tool install bloon --with valt-sync
```

Once your server is running, configure the client and perform the initial pull.

```bash
bloon cloud setup
bloon cloud pull
```

After that, Bloon syncs during ordinary CLI use. You can keep working offline. Worktree focus and session history stay local.

See the [sync guide](https://github.com/banagale/bloon/blob/main/docs/cloud-sync.md) for setup, existing-data migration, and recovery.

## Documentation

- [Command reference](https://github.com/banagale/bloon/blob/main/docs/commands.md)
- [Project setup](https://github.com/banagale/bloon/blob/main/docs/project-setup.md)
- [Task lifecycle and completion criteria](https://github.com/banagale/bloon/blob/main/docs/task-lifecycle.md)
- [Development and testing](https://github.com/banagale/bloon/blob/main/docs/development.md)
- [All documentation](https://github.com/banagale/bloon/blob/main/docs/README.md)

## About

Made by the developer of [Contextify](https://contextify.sh), a searchable history of your Claude Code and Codex sessions.

## License

[MIT](https://github.com/banagale/bloon/blob/main/LICENSE)
