# Choose the skills

Part of [Set up Bloon with your user](agent-setup.md).

Bloon ships [Agent Skills](https://agentskills.io) that teach a coding agent
its commands and a few workflows. They are optional: the `bloon` command works
without them. Some users want all of them, some want one or two.

## Suggest a few

This table is enough for the proposal. Once Bloon is installed,
`bloon skills list` describes each skill and `--json` gives its folder, so you
and the user can read one first.

| Skill | Suggest it when |
|---|---|
| `bloon` | Always. It covers adding, finding and finishing tasks in plain language. |
| `start` | They want a session to begin with "what was I working on?" |
| `bloon-resume` | They switch between tasks and want a task's notes loaded each time. |
| `triage` | They bring a large or old list of tasks. |
| `ready`, `tech-briefing` | They want a task turned into a written brief and steps before work starts. |
| `execute`, `tdd` | They want an agent to carry a whole task through several subagents. These use many more tokens. |

`bloon`, `start` and `bloon-resume` are a good first set.

## Find the right folder

Use the folder your own documentation names, and follow the way the user
already manages skills. If they keep skills in a dotfiles repository or a
shared folder, put these there too.

| Coding agent | Folder for the user's own skills |
|---|---|
| Claude Code | `~/.claude/skills` |
| Codex | `~/.agents/skills` |
| Others | See its documentation. Many read `~/.agents/skills`. |
| One repository only | `.claude/skills` or `.agents/skills` in it. Ask before adding files to a shared repository. |

Without `--dir`, Bloon uses `~/.agents/skills`, and also `~/.claude/skills` if
the folder `~/.claude` exists.

Look at what is already in these folders. If the user has their own skill with
the same name in one of them, leave Bloon's out of all of them. Otherwise the
same name would do different things in different agents.

## Install them

```bash
bloon skills install bloon start bloon-resume --dry-run
bloon skills install bloon start bloon-resume
bloon skills status
```

Add `--dir FOLDER` to choose the folder, once for each folder. Bloon adds one
entry per skill and leaves everything else there alone.

**If a name is taken.** Bloon keeps the user's skill, installs the others, and
exits 1 to say so. Their skill wins by default. If they want both, use `--dir`
to put Bloon's in another folder their agent reads, or leave it out.

**If links do not work.** The entries are links to the installed package. Use
`--copy` for a folder that is committed, synced or mounted in a container, or if
their agent ignores links. Run the same command again after each Bloon upgrade.

**If they want to change a skill.** Install it with `--copy` and edit the copy.
Bloon will not overwrite an edited copy.

**If you cannot use the installer.** Copy the folder that
`bloon skills list --json` gives as `path`. Links inside it that lead to other
skills or to `docs/` will not work in a hand-made copy. `--copy` fixes them.

## Without skills

If the user's agent has no skills, or they would rather not add any, offer to
put a short note in the instruction file it reads, such as `AGENTS.md`:

```markdown
## Task management

Tasks are in Bloon, a command-line tool. Run `bloon ready -p web-app` for open
work and `bloon context web-1 --markdown` before starting a task. Record
findings with `bloon comment web-1 "..."`, and finish with
`bloon done web-1 --note "what changed"`. `bloon --help` lists the rest.
```
