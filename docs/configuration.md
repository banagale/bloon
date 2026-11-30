# Configuration

## Global Config

Config file: `~/.config/bloon/config.yaml`

```yaml
defaults:
  project: myproject
  owner: yourname
  priority: 2

database:
  path: ~/.local/share/bloon/bloon.db
```

## Project Config

Per-project settings in `project-config.yaml` (created by `bloon init`):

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
