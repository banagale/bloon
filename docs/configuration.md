# Configuration

## Global Config

Config file: `~/.config/bloon/config.yaml`

```yaml
defaults:
  owner: yourname
  priority: 2

database:
  path: ~/.local/share/bloon/bloon.db

projects:
  product:
    path: /path/to/project
```

Use `BLOON_CONFIG_PATH` to override the configuration file path and
`BLOON_DB_PATH` to override `database.path`. Bloon uses built-in defaults
for omitted settings. For the matching database and external files backup,
see [Backup considerations](design-spec.md#backup-considerations).

## Project Config

Put structured, commentable settings in `project-config.yaml` and
keep agent instructions in `AGENTS.md`. Bloon finds the nearest project
config by walking up from the current directory. `bloon init` can
create this file. The `repo` key names the project. For commands that
infer project scope, `task.project` can direct that lookup to another
project. See [Project selection](commands.md#project-selection). When a
command such as `bloon sync` loads settings for a named project, it uses
the checkout path in the global config's `projects` section. Settings in
that checkout's `project-config.yaml` take precedence for supported fields.
The CLI's `project set-path` command records a path in the local database.

```yaml
repo: myproject
description: My project description

task:
  autofocus: true  # Auto-set focus during bloon init (default: true)

  # Optional: closing subtasks that `bloon decompose --execute` adds once at the
  # parent (the preview lists them). In `--units` mode every work unit blocks
  # them, and a closer is skipped when a planned unit has the same `kind`
  # (optional; otherwise inferred from the id or title prefix: review, docs).
  # A one-unit plan suggests keeping one task with its done_when criteria.
  # Applying it adds new closers only if this project sets a valid list here.
  # For multi-unit plans and per-item mode, an omitted or invalid project list
  # falls back to the same key in your user config (~/.config/bloon/config.yaml).
  # If that list is unset too, the defaults are
  # "Review: code review with no remaining P0/P1 issues" and
  # "Documentation: check and update affected docs (ops guides, env vars, API
  # docs, architecture)".
  # Set `enabled: false` on an entry to skip it, or set `closing_subtasks: []`
  # to add none. An entry is skipped when a subtask whose title starts with the
  # same text before the colon already exists.
  decompose:
    closing_subtasks:
      - id: review
        title: "Review: code review with no remaining P0/P1 issues"
        kind: review
        enabled: true
      - id: documentation
        title: "Documentation: check and update affected docs"
        enabled: true
```

## Execution workflows

`/execute` reads `task.execute` from the nearest `project-config.yaml`. Each of
`design`, `implementation`, `review` and `landing` falls back independently to
the same key in the user config (`BLOON_CONFIG_PATH` or
`~/.config/bloon/config.yaml`). Omitted settings use the built-in defaults. An
invalid setting warns on stderr and uses its built-in default, even when the
user config sets a valid value. Ask the project operator before enabling a
workflow in a project config.

```yaml
task:
  execute:
    design:
      workflow: docs/example-design.md
    implementation:
      model: example-model
    review:
      workflow: docs/review.md
    landing:
      workflow: docs/landing.md
```

| Setting | Accepted values | Default |
|---|---|---|
| `design` | Either `model: <alias>` for the bundled design agent or `workflow: <skill name or document path>` | Bundled design agent with `opus` |
| `implementation` | Either `model: <alias>` for the bundled implementation agent or `workflow: <skill name or document path>` | Bundled implementation agent with `opus` |
| `review.workflow` | `built-in`, a skill name or document path, or an ordered list of skills or documents | Built-in review |
| `landing.workflow` | `merge`, a skill name or a document path | Existing merge gate, subject to the project's landing rules |

Relative document paths start at the project root, except in a user-sourced
`design` setting (see [design setting](#design-setting)). Skill names and model
aliases must resolve in the runtime running the skill. `/ready` uses the same
`review.workflow` when a brief needs review. The built-in branch review runs a
second fresh pass above `task.review.large_changeset_threshold_lines` in project
config. The threshold defaults to 1500 added plus deleted lines. Set it to 0 to
disable the second pass.

If no valid `review.workflow` is configured, a review title in the effective
`task.decompose.closing_subtasks` list can still name slash skills. That
selection applies to the matching closing subtask in `/execute`. An explicit
`review.workflow: built-in` selects the built-in review for all review units.

### Design setting

One `design` setting covers both design routes. `/ready` applies it through
`/tech-briefing` when a new or materially revised brief needs design work,
including a brief that skips review. `/execute` applies it to every design unit
and every fresh design retry.

| Effective setting | `/tech-briefing` | `/execute` |
|---|---|---|
| Default (`source: default`) | The main author designs inline | Bundled design agent with `opus` |
| `model: <alias>` from project or user config | A design seat with that alias writes the brief | Bundled design agent with that alias |
| `workflow: <skill name or document path>` from project or user config | The workflow writes the brief | The workflow writes the design specification |

An explicit `model` requests a design seat even when it names the default alias.
A design seat or workflow writes the whole brief, its done_when and proposed
work units, or the Execute design specification. It does not implement, change
tracker state, approve its own work or invoke `/ready`, `/tech-briefing` or
`/execute`. The main session spot-checks its claims, sends errors back to it
and never rewrites the brief.
`/execute` checks the returned specification before attaching it.

Design workflow paths depend on the config that set them:

| Source | Accepted workflow | Example |
|---|---|---|
| Project config | A skill name, or a document path. A relative path starts at the project root. | `docs/example-design.md` |
| User config | A skill name, or an absolute or `~/` document path. A relative path is refused. | `~/example/design.md` |

A user config applies to every project, so a relative path there has no single
root. The design route refuses it and reports the setting. Tech Briefing pauses
on an unavailable design selection. Execute keeps named workflows intact and
uses a comparable OpenAI model through Codex when a Claude seat is unavailable
and the role and data are authorized for OpenAI. Standing approval applies across runs.
It reports the switch and preserves the role and access limits. Other unavailable
selections pause the affected route. The switch leaves saved settings unchanged,
so `execute-settings` still shows the configured choice.

Run `bloon execute-settings --json` from the worktree to inspect the resolved
settings and their sources.
