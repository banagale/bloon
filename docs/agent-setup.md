# Set up Bloon with your user

This guide is for a coding agent whose user asked it to install Bloon. Bloon is
a command-line task manager that keeps its data in a local SQLite file. Setup
takes a few minutes and one or two rounds of questions.

Work in this order: look, propose, then change only what the user agreed to.

## 1. Look

Start with what you can already see: this conversation, your memory or
instruction files, and the current directory. Then run read-only checks:

```bash
command -v bloon uv pipx
bloon --version    # if it is installed
```

If Bloon is already installed, run `bloon doctor` and `bloon project list`, and
only offer what is missing.

Work out as much as you can of the following. Tell the user what you concluded
and why, so they can correct it.

| Question | Why it matters |
|---|---|
| Which repositories are they most active in? | These become the first [projects](agent-setup-projects.md). |
| Which coding agents do they use, and where does each one read skills? | This decides where the [skills](agent-setup-skills.md) go. |
| Do they work on the same project from more than one computer? | If so, suggest [sync](agent-setup-sync.md). |
| Do they use GitHub or Linear issues? | Bloon can link its tasks to them. |
| Is this an employer's computer? | Its rules on software and data apply. If the user is not sure that Bloon is allowed, stop until they have checked. |

You will probably have to ask about the second computer. For example: "Do you
ever work on the same project from two computers, such as a laptop some days
and a desktop on others?"

## 2. Propose

Send one short message with your plan and wait for the answer. For example:

> Here is what I suggest:
>
> - **Install** Bloon with `uv tool install bloon`.
> - **Projects:** your five most active repositories. Tasks in `web-app` would
>   be `web-1`, `web-2`, tasks in `billing-api` would be `bill-1`, and so on.
>   (table)
> - **In your repositories:** one small file each, `project-config.yaml`, so
>   Bloon knows which project it is in. Git would ignore it, so your team never
>   sees it. Or I can add nothing and name the project in each command.
> - **Skills:** `bloon` and `bloon-resume`, for Claude Code. You already have
>   your own `start`, so I would leave Bloon's out.
> - **Hooks:** none for now. They would record which task each Claude Code
>   session worked on.
> - **Sync:** not needed if you only use this computer. Do you ever work on
>   these projects from another one?
>
> Does that look right, or would you change anything?

Read the [projects](agent-setup-projects.md) and
[skills](agent-setup-skills.md) guides before you write it, and the
[sync](agent-setup-sync.md) guide if they use more than one computer.

Each step can be undone:

| Step | What it writes | To undo it |
|---|---|---|
| Install | A `uv` tool environment and the `bloon` command | `uv tool uninstall bloon` |
| Projects and tasks | `~/.config/bloon/` and `~/.local/share/bloon/`, and generated pages in `~/.local/state/bloon/` | Delete the folders. This deletes the tasks. |
| `bloon init` in a repository | `project-config.yaml` in that repository, and nothing else there | Delete the file, and its line in `.git/info/exclude` if you added one |
| Skills | One entry per skill in the folder you choose | `bloon skills uninstall`, with the same `--dir` if you used one |
| Claude Code hooks | Hooks and a status line in `~/.claude/settings.json`, after a backup beside it | Remove those entries, or restore the backup |
| Sync | The server address and key in `~/.config/bloon/cloud.json` | Delete the file |

Bloon makes no network requests unless the user sets up sync or a tracker.

## 3. Install

Bloon needs Python 3.13 or newer, which `uv` downloads by itself if needed.

```bash
uv tool install bloon                    # one computer
uv tool install bloon --with valt-sync   # if they want sync, now or soon
bloon --version
```

If the shell cannot find `bloon`, its folder is not on the user's `PATH`.
`uv tool update-shell` fixes that by editing their shell profile, so ask first.

Without `uv`, use `pipx install bloon`, or ask before you
[install uv](https://docs.astral.sh/uv/getting-started/installation/).

## 4. Configure

Follow the guide for each part the user agreed to, in this order:

1. [Sync](agent-setup-sync.md), if a server already exists. It comes first
   because the server may already hold their projects. If the server is still to
   be built, set up everything else first and connect it afterwards.
2. [Projects](agent-setup-projects.md).
3. [Skills](agent-setup-skills.md).
4. Hooks, for Claude Code only and only if they want them. Hooks record which
   task each session worked on, save a checkpoint before the context is
   compacted, and show the current task in the status line. A status line the
   user already has is kept. They need Bash and `jq`. See
   [Hooks](commands.md#hooks), then run `bloon hooks install`.

## 5. Check and hand over

```bash
bloon doctor
bloon project list
bloon ready --global
```

Then tell the user, briefly:

- what you set up, where it is, and anything you left out;
- the project prefixes, so they recognize an ID like `web-3`;
- something to try next, such as "show my tasks" or "add a task to web-app". If
  you installed the `start` skill, a new session can begin with `/start` in
  Claude Code or `$start` in Codex.

If you just installed skills, your current session may not list them yet. A new
session will.
