---
session_id: 00000000-0000-0000-0000-000000000000
---

# Work Alignment Guide

## Overview

Work alignment is the process of synchronizing your local task management state with your project context when starting a work session. The `bloon init` command provides a unified entry point that:

- Auto-detects your project type
- Configures new projects with a guided setup
- Syncs with external project management systems (Linear, GitHub)
- Analyzes existing tasks and suggests focus
- Sets your current task focus automatically

This eliminates the manual work of running multiple commands to understand project state and decide what to work on.

## Quick Start

Navigate to your project directory and run:

```bash
bloon init
```

That's it. Bloon detects your project type and handles the rest.

## Project Types

### New/Unconfigured Projects

If no `project-config.yaml` exists, `bloon init` walks you through project setup:

```
$ bloon init
No project configuration found.

Project setup:
  Repository name: my-project
  Description: My awesome project
  Task prefix: mp

Create project-config.yaml? [Y/n]
Created: /path/to/my-project/project-config.yaml
Registered: my-project (prefix: mp)

Create your first task with: bloon add "Your task" -p my-project
```

The wizard:
1. Detects the repository name from git remote or directory name
2. Prompts for description and task prefix
3. Validates prefix uniqueness against existing projects
4. Creates `project-config.yaml` in the current directory
5. Registers the project in your global bloon configuration

Use `--yes` to accept all defaults without prompts:

```bash
bloon init --yes
```

### External PM Projects (Linear/GitHub)

For projects with external PM integration configured, `bloon init` syncs your assigned issues:

```
$ bloon init
Project: my-project (Linear: TEAM)

Work alignment will:
  - Query your assigned issues from Linear
  - Create local shadow tasks for tracking
  - NOT modify any Linear issues

Proceed? [Y/n]

Syncing with Linear...
  + mp-22: Shadow: New feature X (TEAM-9012)
  + mp-23: Shadow: Bug fix Y (TEAM-9013)

Stale shadows detected:
  mp-14 -> TEAM-9007 (external: Done)

  Consider closing with: bloon done mp-14

Focus set to: mp-22
```

The sync:
1. Shows a consent prompt explaining what will happen (skippable with `--yes`)
2. Queries your assigned issues from the external PM
3. Creates shadow tasks for issues without local tracking
4. Reports stale shadows (local tasks for externally-closed issues)
5. Auto-sets focus to highest priority in-progress task

### Bloon-only Projects

For projects using bloon natively without external PM:

```
$ bloon init
Project: my-project (bloon-native)

  Git branch: feature/new-thing
  Open tasks: 12 (2 P1, 5 P2, 5 P3)

Suggested focus:
  mp-42 (P1): Implement user auth [in progress]

Focus set to: mp-42
```

The analysis:
1. Shows git context (current branch)
2. Summarizes open tasks by priority
3. Selects highest priority task for focus (preferring in-progress over open)
4. Auto-sets focus

## Configuration

### Project Configuration

The `task.autofocus` setting in `project-config.yaml` controls whether `bloon init` automatically sets focus:

```yaml
schema_version: 1
repo: my-project
description: My project

task:
  default_priority: 2
  autofocus: true  # Default: auto-set focus on init
```

Set `autofocus: false` to disable automatic focus setting:

```yaml
task:
  autofocus: false  # Only suggest, don't auto-set
```

### Command Flags

| Flag | Description |
|------|-------------|
| `--yes` | Skip all confirmation prompts |
| `--no-focus` | Don't auto-set focus (one-time override) |
| `--status TEXT` | Filter external issues by status (default: `in_progress`) |
| `--json` | Output as JSON for AI/automation |

Example: Initialize without setting focus:

```bash
bloon init --no-focus
```

Example: Sync all external issues regardless of status:

```bash
bloon init --status all
```

## JSON Output

For AI agents and automation, use `--json` for structured output:

```bash
bloon init --json
```

### New Project Response

```json
{
  "ok": true,
  "project_type": "new",
  "action": "detected",
  "suggested_repo": "my-project",
  "path": "/path/to/my-project"
}
```

When created (interactive mode):

```json
{
  "ok": true,
  "project_type": "new",
  "action": "created",
  "project": {
    "name": "my-project",
    "prefix": "mp",
    "path": "/path/to/my-project"
  },
  "config_path": "/path/to/my-project/project-config.yaml"
}
```

### External PM Response

```json
{
  "ok": true,
  "project_type": "external_pm",
  "pm_type": "linear",
  "project": "my-project",
  "git": {
    "branch": "main",
    "commit": "abc123"
  },
  "sync_result": {
    "unshadowed_found": 5,
    "shadows_created": [
      {"task_id": "mp-22", "external_id": "TEAM-9012", "title": "New feature X"}
    ],
    "stale": [
      {"task_id": "mp-14", "external_id": "TEAM-9007", "external_status": "Done"}
    ],
    "errors": []
  },
  "focus": {
    "task_id": "mp-22",
    "title": "Shadow: New feature X",
    "reason": "highest_priority_in_progress"
  }
}
```

### Bloon-only Response

```json
{
  "ok": true,
  "project_type": "bloon_only",
  "project": "my-project",
  "git": {
    "branch": "feature/new-thing",
    "commit": "def456"
  },
  "open_tasks": {
    "p0": 0,
    "p1": 2,
    "p2": 5,
    "p3": 5,
    "total": 12
  },
  "focus": {
    "task_id": "mp-42",
    "title": "Implement user auth",
    "reason": "highest_priority_in_progress"
  }
}
```

## Examples

### Daily Workflow

Start each work session with:

```bash
cd ~/projects/my-project
bloon init
```

### CI/Automation Integration

Use JSON output in scripts:

```bash
focus_task=$(bloon init --json --yes | jq -r '.focus.task_id')
if [ "$focus_task" != "null" ]; then
  echo "Working on: $focus_task"
fi
```

### Skip Focus for Quick Check

See project state without changing focus:

```bash
bloon init --no-focus
```

### Initialize Multiple Projects

```bash
for dir in ~/projects/*/; do
  (cd "$dir" && bloon init --yes --json) 2>/dev/null
done
```

## Focus Selection Logic

When auto-selecting a focus task, `bloon init` uses this priority order:

1. In-progress tasks (P0 > P1 > P2 > P3)
2. Open tasks (P0 > P1 > P2 > P3)

This prefers continuing existing work over starting new work, and higher priority over lower.

## Error Handling

| Condition | Behavior |
|-----------|----------|
| No git repo | Continues without git context |
| External PM CLI not found | Shows error with install instructions |
| External PM API error | Shows partial results if available |
| Database error | Exits with error message |
| Prefix collision | Prompts for alternative prefix |

## /work-alignment Skill

For deeper project state analysis beyond `bloon init`, use the `/work-alignment` skill. This provides LLM-powered synthesis of multiple data sources into a workflow roadmap.

### Trigger Phrases

- `/work-alignment`
- "where are we at"
- "what's the state of this project"
- "help me get oriented"
- "workflow roadmap"

### When to Use

Use this skill when:
- Starting work on a project after time away
- Feeling lost or unclear on priorities
- Need to understand project state holistically
- Want AI-synthesized recommendations (not just raw data)

For quick structured data without analysis, use `bloon init --json` directly.

### Data Sources

The skill gathers data from:

1. **bloon init --json** (required) - Project type, task counts, focus, git info
2. **git history** (required) - Recent commits and branch information
3. **Contextify** (optional) - Recent session topics if available
4. **Current task details** (if focused) - Full task context

### Output

The skill produces a markdown report with:

- **Project State Summary** - Name, type, task counts, external PM status
- **Recent Context** - Commit themes, Contextify sessions, patterns
- **Current Focus Analysis** - Task details, progress, blockers
- **Recommended Next Steps** - Prioritized action items
- **Context Gaps** - What information was unavailable

### Example Output

```markdown
## Workflow Roadmap: my-project

### Project State
- **Type:** Bloon-native
- **Open:** 26 tasks (5 P1, 17 P2, 4 P3)
- **Branch:** main (last commit: 2h ago)

### Recent Context
Last 10 commits focused on:
- Feature X implementation
- Bug fixes for login flow

### Current Focus
**mp-42: Implement user auth** (P1)
- Progress: In progress, auth service integrated
- Blockers: None

### Recommended Next Steps
1. Complete mp-42 (current focus)
2. Then mp-45 (next P1)
3. Address stale shadows from external PM

### Notes
- Contextify not available
```

### Comparison: bloon init vs /work-alignment

| Aspect | `bloon init` | `/work-alignment` |
|--------|--------------|-------------------|
| Speed | Fast (seconds) | Slower (LLM analysis) |
| Output | Structured data | Synthesized narrative |
| Analysis | None (raw data) | AI-powered insights |
| Best for | Quick status check | Deep orientation |
| Dependencies | None | bloon init, git |
