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
  # If this key is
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
        kind: review
        enabled: true
      - id: documentation
        title: "Documentation: check and update affected docs"
        enabled: true
```

## Execution workflows

`/execute` reads `task.execute` from the nearest `project-config.yaml`. Each of
`implementation`, `review` and `landing` falls back independently to the same
key in the user config (`BLOON_CONFIG_PATH` or `~/.config/bloon/config.yaml`).
Omitted settings use the built-in defaults. An invalid setting warns on stderr
and uses its built-in default. Ask the project operator before enabling a
workflow in a project config.

```yaml
task:
  execute:
    implementation:
      model: example-model
    review:
      workflow: docs/review.md
    landing:
      workflow: docs/landing.md
```

| Setting | Accepted values | Default |
|---|---|---|
| `implementation` | Either `model: <alias>` for the bundled implementation agent or `workflow: <skill name or document path>` | Bundled implementation agent with `opus` |
| `review.workflow` | `built-in`, a skill name or document path, or an ordered list of skills or documents | Built-in review |
| `landing.workflow` | `merge`, a skill name or a document path | Existing merge gate, subject to the project's landing rules |

Relative document paths start at the project root. Skill names and model aliases
must resolve in the runtime running the skill. `/ready` uses the same
`review.workflow` when a brief needs review. The built-in branch review runs a
second fresh pass above `task.review.large_changeset_threshold_lines` in project
config. The threshold defaults to 1500 added plus deleted lines. Set it to 0 to
disable the second pass.

If no valid `review.workflow` is configured, a review title in the effective
`task.decompose.closing_subtasks` list can still name slash skills. That
selection applies to the matching closing subtask in `/execute`. An explicit
`review.workflow: built-in` selects the built-in review for all review units.

Run `bloon execute-settings --json` from the worktree to inspect the resolved
settings and their sources.
