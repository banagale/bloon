# Work alignment guide

## Quick Start

For a roadmap or a status check, gather project-scoped information with
cloud auto-sync disabled. Use the latest task status and counts, then
consult Git history or prior session context if the request needs it.

```bash
BLOON_AUTO_SYNC=0 bloon status -p product --json
BLOON_AUTO_SYNC=0 bloon stats -p product --json
```

`bloon stats --json` prints `No tasks found` as plain text for an empty project.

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

`bloon init --dry-run` previews any project type: absent, invalid (no `repo`
value), Bloon-only or external PM. A preview writes no project file, database,
focus or focus cache, runs no automatic sync and sends no tracker request. It
reports the detected settings, open task counts and the focus autofocus would
set (`suggested_focus`, `would_set_focus`). An external PM preview describes
the tracker query without running it.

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
