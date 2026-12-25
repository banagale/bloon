# Project setup

A project gives its tasks a name and an ID prefix, such as `web-1` and `web-2`
for the prefix `web`. Bloon knows which project you are in from the
`project-config.yaml` in the checkout. Without that file, pass `-p PROJECT`.

To set up several projects at once, or a repository you share with other
people, see [Projects without a config file](#projects-without-a-config-file).

## Project types

Run `bloon init` inside the project directory when the user authorizes
initialization. It can write project settings and focus, and can create
shadows in a configured external PM project.

- **New project.** Without `project-config.yaml`, `bloon init --dry-run
  --json` previews setup. A real initialization creates the project config
  and registers the project. It does not change `AGENTS.md` or `CLAUDE.md`.
  Run interactively to review the prompts or use `--yes` after authorization.
- **External PM project.** Initialization can query assigned Linear issues,
  create missing local shadows and report stale ones. Follow the
  [assigned-issue preview procedure](external-pm-integration.md#quick-start)
  when the user asks what would be created.
- **Bloon-only project.** Initialization reports open task counts and
  can fill empty focus with a task suggestion.

`bloon init --dry-run` previews new, Bloon-only and external PM projects.
A config missing `repo` follows the new-project preview. A preview writes no project file, database,
focus or focus cache, runs no automatic sync and sends no tracker request. It
reports detected settings for a new or unconfigured checkout. A Bloon-only
preview reports local task counts. Both configured-project previews report
`suggested_focus` and `would_set_focus` in JSON. The external PM preview
describes the tracker query without running it.

Creating external shadows needs the consent prompt or `--yes`. `--json` only
chooses the output format: `bloon init --json` on an external PM project
without `--yes` exits with an error and creates nothing. `--no-focus`
suppresses autofocus.

## Projects without a config file

You can register a project without adding a file to its repository:

```bash
bloon project add web-app --prefix web
bloon project set-path web-app ~/code/web-app
bloon add "Fix the login redirect" -p web-app   # Created web-1
```

Use `-p web-app` with commands for that project. To have Bloon detect the
project from the directory, run `bloon init` there later. It reuses the name
and prefix registered for that path.

`project-config.yaml` records the checkout's path on your machine. In a shared
repository, agree on committing it first, or keep it out of Git for yourself
only by adding `project-config.yaml` to `.git/info/exclude`.

## Focus selection logic

Initialization fills empty focus when `task.autofocus` is enabled
(the default). It preserves existing worktree focus. From the project
being initialized, it chooses an in-progress task first, then an open
task. Within either status, P0 comes before P1, P2 and P3, with the newest
task first within the same priority.

Use `bloon init --no-focus` to skip autofocus for one initialization or
set `task.autofocus: false` in `project-config.yaml` for the project.
See [Focus after completion](focus-continuity.md#focus-after-completion)
for how finishing a task changes focus.
