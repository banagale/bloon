# External PM Integration Guide

This guide explains how to configure bloon to work with external project management systems like Linear or GitHub Issues.

## Overview

Bloon's external PM integration provides:

- **Shadow tasks**: Private bloon tasks linked to external issues
- **Auto-sync detection**: Alerts when assigned issues don't have shadows
- **Stale detection**: Alerts when external issues are done but shadows are open
- **Duplicate prevention**: Warns if creating shadow for already-shadowed issue

## Quick Start

### 1. Configure your project

Add external PM settings to your project's `project-config.yaml`:

```yaml
# project-config.yaml
repo: my-project
description: My project description

task:
  type: bloon
  external:
    linear:
      team: PROJ                              # Your Linear team prefix
      skill: linear-integration                # Skill for Linear operations
      user_id: "00000000-0000-0000-0000-000000000000..."       # Your Linear user ID
```

For GitHub Issues:

```yaml
task:
  external:
    github:
      repo: owner/repo                         # GitHub repository
      skill: github-issues                     # Skill for GitHub operations
      user_id: "your-github-username"         # Your GitHub username
```

### 2. Create shadows for your assigned issues

Check what needs shadows:

```bash
bloon sync -p my-project
```

Create shadows automatically:

```bash
bloon sync -p my-project --create
```

Or create individually:

```bash
bloon shadow PROJ-1234
```

### 3. Work with shadows

Add private notes:

```bash
bloon comment pd-1 "Investigation notes..."
```

Set focus:

```bash
bloon focus pd-1
```

When done, close the shadow:

```bash
bloon done pd-1
```

## Session Start Integration

When you start a Claude Code session, the SessionStart hook automatically checks:

1. **Unshadowed issues**: Shows assigned issues without shadows
2. **Stale shadows**: Shows shadows where external issue is done

Example output:

```
🔄 External PM (linear) - 2 new assigned issues without shadows:
  - PROJ-9008: Implement endpoint
  - PROJ-9009: Fix validation
  Run 'bloon sync --create' to create shadows

⚠️ Stale shadows (1) - external issues done but shadows open:
  - pd-5 → PROJ-9007 (external: done)
  Consider closing with 'bloon done pd-5'
```

## Commands Reference

### bloon sync

Check sync status between bloon and external PM:

```bash
bloon sync -p PROJECT              # Check sync status
bloon sync -p PROJECT --create     # Auto-create missing shadows
bloon sync -p PROJECT --status all # Include todo items
bloon sync -p PROJECT --json       # Output as JSON
```

### bloon shadow

Create a shadow task for an external issue:

```bash
bloon shadow PROJ-1234            # Auto-detect project from team
bloon shadow PROJ-1234 -p proj    # Specify project
bloon shadow PROJ-1234 --force    # Create even if duplicate
bloon shadow PROJ-1234 --note "..." # Add initial notes
```

## The `/shadow` skill (enriched shadows)

The `bloon shadow` CLI command above is the low-level primitive: it creates a bare shadow task with a `linear:PROJ-XXXX` reference and, optionally, an initial note. It does not author a brief or derive success criteria.

The `/shadow` skill is the full enrichment workflow that wraps that primitive. When you run `/shadow PROJ-1234` (or bare `/shadow` to distill the problem from the current conversation), it:

1. Reads the referenced tracker issue read-only (or distills the problem from the conversation when no id is given).
2. Calls `/tech-briefing` to author an engineering brief in `/tmp/`.
3. Creates the shadow in the matching project (the same shadow `bloon shadow` would create) and attaches the brief as the primary attachment.
4. Derives a `done_when` from the brief's behavior list, tagging each bullet with its verification mode.

The result is a shadow that is ready to drive with `/execute`: brief attached, success criteria set. Reach for the `bloon shadow` CLI command when you only need a bare notes-layer shadow; reach for the `/shadow` skill when you want the brief and `done_when` derived in one pass. The skill never creates or mutates a tracker issue (Linear stays read-only).

## Configuration Reference

### Linear Configuration

```yaml
task:
  external:
    linear:
      team: PROJ                  # Required: Linear team prefix
      skill: linear-integration    # Optional: Skill to use (default: linearis CLI)
      user_id: "uuid"              # Optional: Your Linear user ID for assignee filtering
```

To find your Linear user ID:

```bash
linearis users list | jq -r '.[] | "\(.id): \(.name)"'
```

### GitHub Configuration

```yaml
task:
  external:
    github:
      repo: owner/repo             # Required: Repository
      skill: github-issues         # Optional: Skill to use
      user_id: "username"          # Optional: Your GitHub username
```

## Creating External PM Skills

If you need custom behavior, create a skill that implements these operations:

### Required Operations

| Operation | Description |
|-----------|-------------|
| List assigned | `linearis issues search "" --assignee USER_ID --status "In Progress"` |
| Read issue | `linearis issues read PROJ-XXX` |

### Optional Operations (require user approval)

| Operation | Description |
|-----------|-------------|
| Create issue | `linearis issues create "Title" --team TEAM ...` |
| Update status | `linearis issues update PROJ-XXX --status "Done"` |
| Add comment | `linearis comments create PROJ-XXX --body "..."` |

## AGENTS.md Template

Add this to your project's AGENTS.md for AI guidance:

```markdown
## External PM Integration

This project uses Linear for task tracking. Bloon shadows provide private notes.

**Workflow:**
1. At session start, check for unshadowed issues: `bloon sync`
2. Create shadows for issues you're working on: `bloon shadow PROJ-XXX`
3. Add private notes to shadows: `bloon comment gh-N "..."`
4. When external issue is done, close shadow: `bloon done gh-N`

**Important:**
- Create bloon tasks for discovered work (bugs, follow-ups)
- Only create Linear tickets when explicitly requested
- Shadow-first: always have a bloon shadow before modifying Linear
```

## Troubleshooting

### "No project found with Linear team 'XXX'"

Add the team mapping to your project-config.yaml:

```yaml
task:
  external:
    linear:
      team: XXX
```

### Shadow already exists

Use `--force` to create anyway, or check existing shadow:

```bash
bloon search --ref linear:PROJ-1234
```

### Sync shows no issues

Check that:
1. `user_id` is set correctly in config
2. You have issues assigned to you in the external PM
3. The status filter matches (default: "in_progress")

Try with all statuses:

```bash
bloon sync --status all
```
