# Work alignment guide

## Quick Start

For a roadmap or a status check, gather project-scoped information with
cloud auto-sync disabled. Use the latest task status and counts, then
consult Git history or prior session context if the request needs it.

```bash
BLOON_AUTO_SYNC=0 bloon status -p product --json
BLOON_AUTO_SYNC=0 bloon stats -p product --json
```

For an empty project, `stats --json` reports the project name, `total: 0`
and zero-valued metrics. See the [JSON contract](commands.md#json-results-and-errors)
for command failures.

Use `/work-alignment` for a roadmap that summarizes the current state,
focus and concrete next steps. For a session handoff or a task switch,
use `/start` or `/bloon-resume`. For a requested
setup, follow the initialization path below.

## Project types

Run `bloon init` inside the project directory when the user authorizes
initialization. It can write project settings and focus, and can create
shadows in a configured external PM project.

- **New project.** Without `project-config.yaml`, `bloon init --dry-run
  --json` previews setup. A real initialization creates the project config,
  registers the project and can add project instructions. Run interactively
  to review the prompts or use `--yes` after authorization.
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
