# Bloon Design Specification

**Version:** 0.1.0
**Date:** 2026-01-05

## Overview

Bloon is a CLI-first cross-project task manager designed for developers who work across multiple codebases and need a unified view of tasks, deadlines, and dependencies.

**Name origin:** Short for "doubloon" (treasure), evoking a collection of valuable tasks.

## Problem Statement

Developers working across multiple projects face:
1. No unified view of tasks across projects
2. Context switching loses track of low-priority "token-burn" tasks
3. Each project has its own tracking (TODOS.md, Linear, ad-hoc notes)
4. No way to query "what's ready to work on right now" across all projects
5. AI sessions start cold, need to re-establish what's pending

## Design Principles

1. **Global database** - Single SQLite DB, not per-repo isolation
2. **CLI-first** - JSON output for AI integration, human-readable default
3. **References over replacement** - Tasks point to docs, don't replace them
4. **No daemon** - Explicit operations, no background processes
5. **Project as tag** - Projects are a field, not separate databases

---

## Data Model

### Tasks Table

```sql
CREATE TABLE tasks (
    id TEXT PRIMARY KEY,           -- Short hash: bl-a1b2
    title TEXT NOT NULL,
    project TEXT NOT NULL,         -- client, contextify, admin
    status TEXT DEFAULT 'open',    -- open, in_progress, done, archived
    priority INTEGER DEFAULT 2,    -- 0=P0 (critical), 1=P1, 2=P2, 3=P3
    due DATE,                      -- Optional due date
    defer DATE,                    -- Hidden until this date
    tags TEXT,                     -- Comma-separated: deadline,finance
    blocked_by TEXT,               -- Comma-separated task IDs
    notes TEXT,                    -- Freeform notes
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
);
```

### Task References Table

```sql
CREATE TABLE task_refs (
    task_id TEXT NOT NULL,
    ref_type TEXT NOT NULL,        -- markdown, linear, github, url
    ref_value TEXT NOT NULL,       -- Path, ticket ID, URL
    label TEXT,                    -- Optional display name
    PRIMARY KEY (task_id, ref_type, ref_value),
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);
```

### ID Generation

Task IDs use format `bl-XXXX` where XXXX is a 4-character hash derived from title + timestamp. This prevents collisions while keeping IDs short and typeable.

---

## Configuration

### Config File Location

```
~/.config/bloon/config.yaml
```

### Config Schema

```yaml
# Project registry
projects:
  client:
    path: ~/code/example
    description: Client contract work
    tags: [paid, consulting]
  contextify:
    path: ~/code/projects/contextify
    description: Personal product
    tags: [product, personal]
  admin:
    path: /path/to/admin
    description: Household admin
    tags: [life-ops, deadlines]

# Default settings
defaults:
  priority: 2
  project: null  # Must specify explicitly

# Database location (optional, defaults shown)
database:
  path: ~/.local/share/bloon/bloon.db
```

---

## CLI Commands

### Task Creation

```bash
# Basic creation
bloon add "Task title" -p PROJECT

# Full options
bloon add "Renew car registration" \
    -p admin \
    --due 2026-01-15 \
    --defer 2026-01-10 \
    --priority 0 \
    --tags deadline,finance,penalty-risk \
    --ref markdown:~/admin/inbox/registration.md \
    --ref url:https://example.test/registration \
    --note "Fee is on the renewal notice, confirm the amount"
```

### Querying Tasks

```bash
# Ready tasks (unblocked, not deferred, not done)
bloon ready                        # All projects
bloon ready -p admin               # Single project
bloon ready --due-within 7d        # Due in next 7 days
bloon ready --tags token-burn      # By tag

# Blocked tasks
bloon blocked                      # All blocked tasks
bloon blocked -p contextify        # Single project

# List all tasks
bloon list                         # All open tasks
bloon list -p admin                # Single project
bloon list --status done           # Completed tasks
bloon list --all                   # Include done/archived

# Show task details
bloon show bl-a1b2
```

### Modifying Tasks

```bash
# Update fields
bloon edit bl-a1b2 --status in_progress
bloon edit bl-a1b2 --due 2026-01-20
bloon edit bl-a1b2 --priority 1
bloon edit bl-a1b2 --tags deadline,urgent  # Replaces tags
bloon edit bl-a1b2 --add-tag urgent        # Adds tag
bloon edit bl-a1b2 --rm-tag finance        # Removes tag

# Complete a task
bloon done bl-a1b2
bloon done bl-a1b2 --note "Shipped in v1.2"

# Manage dependencies
bloon block bl-a1b2 --by bl-c3d4
bloon unblock bl-a1b2 --from bl-c3d4

# Manage references
bloon ref bl-a1b2 --add markdown:~/notes/design.md
bloon ref bl-a1b2 --add linear:PROJ-100
bloon ref bl-a1b2 --rm url:https://old-link.com
bloon refs bl-a1b2                 # List all refs
```

### Output Formats

```bash
# Human-readable (default)
bloon ready

# JSON for AI/scripting
bloon ready --json

# Quiet (IDs only)
bloon ready -q
```

---

## Scenarios

### Scenario 1: Session Startup

**Context:** Starting a new coding session, need to know what's pending.

```bash
$ bloon ready
PROJECT      ID        TITLE                              DUE         TAGS
admin        bl-a1b2   Renew car registration             Jan 15      deadline,finance
admin        bl-c3d4   Renew library card                 Jan 9       deadline,errand
client       bl-e5f6   PROJ-100 leave confirmation       -           -
contextify   bl-g7h8   Fix timeline scroll bug            -           quick-win

$ bloon ready --due-within 7d
PROJECT      ID        TITLE                              DUE         TAGS
admin        bl-c3d4   Renew library card                 Jan 9       deadline,errand
```

### Scenario 2: Adding a Task in Project Context

**Context:** Working in contextify repo, want to add a task for that project.

```bash
$ cd ~/code/projects/contextify
$ bloon add "Add export to CSV feature" -p contextify --tags feature
Created bl-i9j0: Add export to CSV feature [contextify]
```

### Scenario 3: Cross-Project Dependency

**Context:** example-app launch depends on a pending vendor decision.

```bash
# Add the blocking task
$ bloon add "vendor renewal decision" -p admin --due 2026-03-01 --tags decision
Created bl-k1l2: vendor renewal decision [admin]

# Add dependent task
$ bloon add "Prepare Contextify quarterly review deck" -p contextify
Created bl-m3n4: Prepare Contextify quarterly review deck [contextify]

# Link them
$ bloon block bl-m3n4 --by bl-k1l2

# Query blocked tasks
$ bloon blocked
PROJECT      ID        TITLE                              BLOCKED BY
contextify   bl-m3n4   Prepare Contextify quarterly review deck      bl-k1l2 (vendor renewal decision)
```

### Scenario 4: Token-Burn Task Discovery

**Context:** Main work is blocked, have spare AI quota to burn.

```bash
$ bloon ready --tags token-burn
PROJECT      ID        TITLE                              DUE         TAGS
client       bl-o5p6   Audit memory files for relevance   -           token-burn,housekeeping
contextify   bl-q7r8   Update README with new features    -           token-burn,docs
admin        bl-s9t0   Research savings plan options      -           token-burn,finance
```

### Scenario 5: Administration Deadline Tracking

**Context:** Need to see what life admin tasks have financial consequences.

```bash
$ bloon ready -p admin --tags penalty-risk
PROJECT      ID        TITLE                              DUE         TAGS
admin        bl-a1b2   Renew car registration             Jan 15      deadline,finance,penalty-risk
admin        bl-u1v2   Annual filing fee                   Mar 1       deadline,finance,penalty-risk
```

### Scenario 6: Task with Multiple References

**Context:** Complex task needs links to spec, ticket, and docs.

```bash
$ bloon add "Implement user authentication" -p contextify \
    --ref markdown:~/docs/auth-design.md \
    --ref github:banagale/contextify#42 \
    --ref url:https://docs.apple.com/security
Created bl-w3x4: Implement user authentication [contextify]

$ bloon show bl-w3x4
ID:       bl-w3x4
Title:    Implement user authentication
Project:  contextify
Status:   open
Priority: P2

References:
  [markdown] ~/docs/auth-design.md
  [github]   banagale/contextify#42
  [url]      https://docs.apple.com/security
```

### Scenario 7: AI Agent Integration

**Context:** Claude Code session querying tasks.

```bash
$ bloon ready --json
[
  {
    "id": "bl-a1b2",
    "title": "Renew car registration",
    "project": "admin",
    "status": "open",
    "priority": 0,
    "due": "2026-01-15",
    "tags": ["deadline", "finance", "penalty-risk"],
    "blocked_by": [],
    "refs": [
      {"type": "markdown", "value": "~/admin/inbox/registration.md"}
    ]
  }
]
```

### Scenario 8: Completing a Task

**Context:** Finished a task, want to mark it done with context.

```bash
$ bloon done bl-a1b2 --note "Renewed online, confirmation #12345"
Completed bl-a1b2: Renew car registration

# Task moves to done status but remains queryable
$ bloon list -p admin --status done
PROJECT      ID        TITLE                              COMPLETED
admin        bl-a1b2   Renew car registration             2026-01-15
```

---

## Storage Locations

| Data | Path | Notes |
|------|------|-------|
| Database | `~/.local/share/bloon/bloon.db` | SQLite, can be cloud-synced |
| Config | `~/.config/bloon/config.yaml` | Project registry |

### Cloud Sync

The database can be placed in a cloud-synced folder:

```yaml
# ~/.config/bloon/config.yaml
database:
  path: ~/Dropbox/bloon/bloon.db
```

Single-writer assumption for personal use (no conflict resolution needed).

---

## Future Considerations (v2+)

- `bloon import-todos <path>` - Parse TODOS.md into tasks
- `bloon import-inbox <path>` - Parse admin markdown frontmatter
- `bloon export --ics` - Calendar export for deadlines
- `bloon gc` - Archive done tasks older than 30 days
- `bloon stats` - Task completion metrics
- Shell completions (bash, zsh, fish)

---

## Non-Goals

- Per-repo task storage (use beads for that)
- Team collaboration features
- Web UI
- Mobile app
- Real-time sync between machines (use cloud storage)
