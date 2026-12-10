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

Use the dry-run preview only when the configuration file is absent. With a
valid existing configuration, initialization can set focus or create external
issue shadows despite `--dry-run`. A configuration without a `repo` value can
enter setup. Check the file before running initialization. `--json` bypasses the
external PM consent prompt. `--no-focus` suppresses autofocus.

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
