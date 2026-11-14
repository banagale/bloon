---
session_id: 00000000-0000-0000-0000-000000000000
date: 2026-01-17
status: approved
---

# Bloon Architecture Evolution: Project Configuration

> **Historical document.** It records design intent at the time it was written. Commands it names that are not in `bloon --help` (`export`, `export-attachment`, `import-inbox`, `import-todos`, `migrate-config`) were planned and never shipped; use `bloon --help` and the README for the current CLI.

## Executive Summary

This document describes the architectural shift from Bloon's current centralized configuration model to a distributed, repo-centric model where project settings live in each repository's `project-config.yaml` file.

**Key change:** Bloon will read project settings from `project-config.yaml` (in each repo) rather than duplicating them in `~/.config/bloon/config.yaml`.

---

## Historical Context

### Phase 1: Initial Design (v1.0)

Bloon started as a cross-project task manager with a simple central configuration:

```yaml
# ~/.config/bloon/config.yaml
projects:
  example-app:
    path: /path/to/projects/example-app
    description: macOS SwiftUI HUD for AI sessions
  orchestrator:
    path: /path/to/orchestrator
    description: Client consulting project
```

This worked well for basic project registration - Bloon needed to know:
1. Project name (key)
2. Path on filesystem
3. Optional description

### Phase 2: Git Worktree Integration

Projects using git worktrees introduced complexity. A single project like `example-app` might have multiple paths:

```
/path/to/projects/example-app      (primary)
/path/to/projects/example-app-wb1  (worktree 1)
/path/to/projects/example-app-wb2  (worktree 2)
```

The worktree tooling (wt-* scripts in worktree-tooling) needed its own configuration, leading to `.worktrees.json`:

```json
{
  "schemaVersion": 1,
  "repo": "example-app",
  "canonicalBranch": "main",
  "sync": { "strategy": "merge", "pushLanding": true },
  "worktrees": [
    { "name": "primary", "path": "...", "landingBranch": "main" },
    { "name": "wb1", "path": "...", "landingBranch": "main-wb1" }
  ]
}
```

Now we had two configuration files with overlapping concerns:
- `~/.config/bloon/config.yaml` - "project X is at path Y"
- `.worktrees.json` - "project X has these worktrees at these paths"

### Phase 3: Task Tracker Integration

AI coding assistants (Claude Code, Cursor, Codex) needed to know which task tracker a project uses. The `/autopilot` and `/mission` skills needed to read tasks from the right source.

Adding `task.type` to `.worktrees.json` seemed natural:

```json
{
  "repo": "example-app",
  "task": {
    "type": "bloon"
  },
  "worktrees": [...]
}
```

But this revealed deeper problems:
1. **Naming mismatch**: `.worktrees.json` now contained non-worktree config
2. **Format limitations**: JSON doesn't support comments
3. **Duplication**: Project name in both Bloon config and worktrees config
4. **Drift risk**: Settings could get out of sync between files

### Phase 4: The Consolidation (Current)

The decision was made to:
1. Rename `.worktrees.json` to `project-config.yaml`
2. Use YAML for comment support and cleaner syntax
3. Make this file the single source of truth for project settings
4. Reduce Bloon's config to just a registry of paths

---

## Current Architecture (Before)

```
┌─────────────────────────────────────────────────────────────────┐
│                    ~/.config/bloon/config.yaml                   │
│                    (Central, machine-specific)                   │
├─────────────────────────────────────────────────────────────────┤
│  projects:                                                       │
│    example-app:                                                   │
│      path: /path/to/projects/example-app                           │
│      description: macOS SwiftUI HUD                             │
│    orchestrator:                                                │
│      path: /path/to/orchestrator                                │
│      description: Consulting project                            │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│                    .worktrees.json (per repo)                    │
│                    (Travels with repo)                           │
├─────────────────────────────────────────────────────────────────┤
│  {                                                               │
│    "repo": "example-app",        ◄── Duplicated!                 │
│    "task": { "type": "bloon" },                                 │
│    "worktrees": [...]                                           │
│  }                                                               │
└─────────────────────────────────────────────────────────────────┘
```

### Problems

1. **Duplication**: Project name appears in both files
2. **Drift**: Settings can diverge between files
3. **No comments**: JSON doesn't support inline documentation
4. **Naming confusion**: `.worktrees.json` contains non-worktree settings
5. **Onboarding friction**: Clone a repo, still need to register with Bloon
6. **Settings don't travel**: Bloon-specific settings stuck on one machine

---

## New Architecture (After)

```
┌─────────────────────────────────────────────────────────────────┐
│                  ~/.config/bloon/registry.yaml                   │
│                  (Minimal, just paths)                           │
├─────────────────────────────────────────────────────────────────┤
│  # Where to find projects                                        │
│  scan_paths:                                                     │
│    - /path/to/projects                                             │
│    - /path/to/consulting                                           │
│                                                                  │
│  # Or explicit list:                                             │
│  project_paths:                                                  │
│    - /path/to/projects/example-app                                  │
│    - /path/to/orchestrator                                      │
└─────────────────────────────────────────────────────────────────┘
                              │
                              │ Bloon reads settings from each repo
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│               project-config.yaml (per repo)                     │
│               (Source of truth, travels with repo)               │
├─────────────────────────────────────────────────────────────────┤
│  # Project identity                                              │
│  repo: example-app                                                │
│  description: macOS SwiftUI HUD for AI sessions                 │
│                                                                  │
│  # Task management                                               │
│  task:                                                           │
│    type: bloon                                                   │
│    require_validation: true                                      │
│    default_priority: 1                                           │
│                                                                  │
│  # Git workflow                                                  │
│  canonical_branch: main                                          │
│  sync:                                                           │
│    strategy: merge                                               │
│    push_landing: true                                            │
│                                                                  │
│  # Worktrees (optional)                                          │
│  worktrees:                                                      │
│    - name: primary                                               │
│      path: /path/to/projects/example-app                           │
│      landing_branch: main                                        │
└─────────────────────────────────────────────────────────────────┘
```

### Benefits

1. **Single source of truth**: All settings in `project-config.yaml`
2. **Settings travel**: Clone repo → settings are there
3. **Comments supported**: YAML allows inline documentation
4. **Clear naming**: File name reflects broader purpose
5. **Reduced Bloon config**: Registry is just "where to look"
6. **Better onboarding**: `bloon scan` discovers projects automatically

---

## Schema Definition

### registry.yaml (Bloon's config)

```yaml
# ~/.config/bloon/registry.yaml
# Minimal: just tells Bloon where to find projects

# Option A: Scan directories for project-config.yaml
scan_paths:
  - /path/to/projects
  - /path/to/consulting
  - /path/to/oss

# Option B: Explicit project paths
project_paths:
  - /path/to/projects/example-app
  - /path/to/orchestrator

# Global Bloon settings (not project-specific)
defaults:
  editor: nvim
  date_format: "%Y-%m-%d"
```

### project-config.yaml (Per-repo)

```yaml
# project-config.yaml
# Source of truth for project settings

# ─────────────────────────────────────────────────────────────────
# Identity
# ─────────────────────────────────────────────────────────────────
schema_version: 1
repo: example-app
description: macOS SwiftUI HUD for AI sessions

# ─────────────────────────────────────────────────────────────────
# Task Management
# ─────────────────────────────────────────────────────────────────
task:
  type: bloon              # bloon | linear | github | jira | none
  # project: override      # defaults to 'repo' if omitted
  require_validation: true # tasks must have validation/done-when
  default_priority: 1      # P1 if not specified
  default_tags: []         # auto-applied tags

# ─────────────────────────────────────────────────────────────────
# Git Workflow (optional, for worktree tooling)
# ─────────────────────────────────────────────────────────────────
canonical_branch: main
remote: origin

sync:
  strategy: merge          # merge | ff-only
  push_landing: true       # push landing branch after sync
  publish_to_canonical: false

hooks:
  pre_sync_all: null
  post_sync_all: null
  pre_sync: null
  post_sync: null

# ─────────────────────────────────────────────────────────────────
# Worktrees (optional)
# ─────────────────────────────────────────────────────────────────
worktrees:
  - name: primary
    path: /path/to/projects/example-app
    landing_branch: main

  - name: wb1
    path: /path/to/projects/example-app-wb1
    landing_branch: main-wb1

  - name: wb2
    path: /path/to/projects/example-app-wb2
    landing_branch: main-wb2
    archived: false

# ─────────────────────────────────────────────────────────────────
# Future Extensions (reserved)
# ─────────────────────────────────────────────────────────────────
# deploy:
#   targets: [staging, production]
#
# integrations:
#   mcp_servers: []
#   ci: github-actions
```

---

## Migration Path

### For Existing Bloon Users

**Phase 1: Backward Compatibility**

Bloon continues to read `~/.config/bloon/config.yaml` as before. No breaking changes.

**Phase 2: project-config.yaml Support**

When Bloon accesses a project, it checks for `project-config.yaml` at the project path:
- If found: read settings from there
- If not found: fall back to config.yaml settings

**Phase 3: Deprecation Warnings**

If settings exist in both places and conflict:
```
Warning: Project 'example-app' has settings in both config.yaml and project-config.yaml
  Using project-config.yaml (source of truth)
  Consider removing settings from ~/.config/bloon/config.yaml
```

**Phase 4: Registry Migration**

Provide migration command:
```bash
bloon migrate-config
# Reads existing config.yaml
# Creates registry.yaml with just paths
# Prompts to create project-config.yaml in each repo
```

**Phase 5: Deprecation**

After transition period:
- `config.yaml` format deprecated
- `registry.yaml` is new standard
- Projects without `project-config.yaml` prompted to create one

### For Existing .worktrees.json Users

The wt-* tooling migration (worktree-tooling bl-4c6b) handles:
1. Renaming `.worktrees.json` → `project-config.yaml`
2. Converting JSON → YAML
3. Updating key names (camelCase → snake_case)
4. Backward compatibility during transition

---

## Implementation Plan

### Bloon Changes (bl-585d)

1. **Add YAML parser** for project-config.yaml
2. **Update project discovery**:
   - Read registry.yaml for paths
   - For each path, look for project-config.yaml
   - Merge: path from registry, settings from project-config
3. **Settings precedence**: project-config.yaml > config.yaml
4. **New commands**:
   - `bloon scan` - discover projects in scan_paths
   - `bloon migrate-config` - migrate to new format
   - `bloon init` - create project-config.yaml in current repo
5. **Cross-project queries**: read all project-config.yaml files

### wt-* Tooling Changes (bl-4c6b)

1. **Update common.sh** - parse YAML, support both file names
2. **Update all wt-* scripts** - use abstracted config reader
3. **Migrate existing files** - JSON → YAML conversion
4. **Deprecation warnings** - when old format detected

---

## Design Decisions

### Why YAML over JSON?

| Aspect | JSON | YAML |
|--------|------|------|
| Comments | No | Yes |
| Human editing | Error-prone | Cleaner |
| Multiline strings | Escaped | Natural |
| Precedent | package.json | docker-compose, k8s |

Comments are critical for configuration files that humans edit.

### Why not merge into AGENTS.md?

AGENTS.md is for AI assistant instructions (Markdown, human-readable prose).
project-config.yaml is for machine-readable settings (structured data).

Different purposes, different formats.

### Why registry.yaml instead of auto-discovery?

Pure auto-discovery (scanning all of /path/to) is slow and may find unwanted projects.
Explicit paths or scan_paths gives user control while reducing boilerplate.

### Why snake_case in YAML?

YAML convention is snake_case (like Python, Ruby configs).
JSON convention is camelCase (like JavaScript).
Following format conventions reduces cognitive load.

---

## Appendix: Related Tasks

| Task ID | Project | Description |
|---------|---------|-------------|
| bl-4c6b | worktree-tooling | Parent: Migrate .worktrees.json to project-config.yaml |
| bl-e25b | worktree-tooling | Phase 1: Update common.sh config discovery |
| bl-220c | worktree-tooling | Phase 2: Update wt-* scripts |
| bl-92ae | worktree-tooling | Phase 3: Update documentation |
| bl-e9b2 | worktree-tooling | Phase 4: Update templates |
| bl-f3cc | worktree-tooling | Phase 5: Migrate repos |
| bl-efe6 | worktree-tooling | Phase 6: Deprecation warnings |
| bl-9598 | worktree-tooling | Phase 7: Bloon reads project-config.yaml |
| bl-585d | bloon | Architecture refactor implementation |

---

## Appendix: Session Context

This architecture was developed during session `00000000-0000-0000-0000-000000000000` on 2026-01-17, originating from work to:

1. Make `/mission` and `/autopilot` skills project-management agnostic
2. Migrate Example App from TODOS.md to Bloon
3. Add session ID hooks for task provenance
4. Standardize project configuration across tools

The discussion evolved from "where should task.type live?" to "what is the right architecture for project configuration?" - leading to this consolidated design.
