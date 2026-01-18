# Bloon Design Specification

**Version:** 0.2.0
**Date:** 2026-01-05
**Status:** Draft

## Overview

Bloon is a CLI-first cross-project task database. It provides a unified query layer for tasks across multiple projects, each with their own workflows and source systems.

**Name origin:** Short for "doubloon" (treasure coin), evoking a collection of valuable tasks.

**Core philosophy:**
- Pure task layer - bloon stores tasks, nothing else
- CLI-first with JSON output for automation/AI
- Other systems (admin app, contextify, etc.) are clients that create/resolve tasks
- No daemon, no sync complexity, no magic

---

## Architecture

```
┌─────────────────────────────────────────────────────────────────────┐
│                            BLOON                                     │
│                     (pure task database)                             │
│                                                                      │
│  • Tasks with titles, status, due dates, tags, subtasks             │
│  • Refs are opaque strings (bloon doesn't fetch/validate them)      │
│  • CLI interface + JSON output                                       │
│  • SQLite storage (cloud-syncable)                                   │
└─────────────────────────────────────────────────────────────────────┘
        ▲               ▲               ▲               ▲
        │               │               │               │
   CLI client      Claude Code      Admin App       Mobile App
   (bloon cmd)     (--json mode)        │               │
                                        ▼               │
                                 ┌─────────────┐        │
                                 │ Admin Proj  │←───────┘
                                 │ inbox/*.md  │
                                 │ PDF parsing │
                                 │ doc intake  │
                                 └─────────────┘
```

**Bloon doesn't know about:**
- Admin's inbox/*.md structure or PDF parsing
- Contextify's transcript monitoring
- Client's Linear integration
- How documents are processed

**Bloon just knows:**
- Tasks with metadata
- How to query and filter them
- How to output JSON for other tools

---

## Problem Statement

Developers working across multiple projects face:
1. No unified view of tasks across projects
2. Context switching loses track of low-priority "token-burn" tasks
3. Each project has its own tracking (TODOS.md, Linear, ad-hoc markdown)
4. No way to query "what's ready to work on right now" across all projects
5. AI sessions start cold, need to re-establish what's pending
6. Life admin tasks (registrations, renewals, appointments) compete with code work but use different systems

---

## Project Integration

### Contextify
**Role:** Full replacement of TODOS.md

- All tasks migrate to bloon
- TODOS.md is deleted after migration
- Supporting docs remain in `build/notes/todo-support/` with bloon refs

### Administration
**Role:** Task orchestration layer

- Admin app processes documents (photos, PDFs, mail)
- Admin app creates/resolves bloon tasks
- Mobile app talks to admin app for document intake
- Rich markdown docs stay in `inbox/*.md`, bloon just tracks task status
- Bloon doesn't parse or understand admin documents

### Client
**Role:** Mirror Linear + private tasks

- Linear tickets assigned to alex are mirrored in bloon
- Private prep work (research, PM questions) lives only in bloon
- Parking lot docs (`notes/*-parking-lot.md`) stay as planning artifacts
- Bloon refs point to Linear tickets and parking lot docs

### Shadow Tickets
**Role:** Private notes layer for external issue trackers

Shadow tickets allow Bloon to act as a private companion to client-visible issue trackers like Linear or GitHub Issues. This is useful when you need to track research, investigation notes, or context that should not be visible to clients or teammates.

**Data model:** Shadow tickets use the existing `task_refs` table with refs like `linear:PROJ-XXX` or `github:org/repo#123`. No special schema is required.

**Workflow:**

```
┌─────────────────────────────────────────────────────────────────────┐
│                     External Issue Tracker                          │
│                     (Linear, GitHub, etc.)                          │
│                                                                     │
│   PROJ-9008: Implement widget endpoint                        │
│   - Public description                                              │
│   - Client-visible comments                                         │
└──────────────────────────────┬──────────────────────────────────────┘
                               │
                               │ ref: linear:PROJ-9008
                               ▼
┌─────────────────────────────────────────────────────────────────────┐
│                         Bloon Shadow                                │
│                                                                     │
│   pd-1: PROJ-9008 shadow                                          │
│   - Private research notes                                          │
│   - Investigation comments                                          │
│   - Questions for self                                              │
│   - Activity log                                                    │
└─────────────────────────────────────────────────────────────────────┘
```

**Example:** Client/product project with PROJ team

```bash
# Create shadow for a Linear ticket
bloon shadow PROJ-9008 -p product
# Created pd-1: PROJ-9008 shadow [product]

# Add private research notes
bloon comment pd-1 "Research: widget approach looks promising"
bloon comment pd-1 "Rate limit concern: check batch endpoint limits"
bloon comment pd-1 "Ask PM: is 500ms latency acceptable?"

# When switching AI sessions, get full context
bloon context pd-1 --json
# Returns task details, all comments, activity log, and the Linear ref
```

The shadow ticket workflow keeps sensitive notes local while maintaining traceability to the original issue via the ref.

---

## Data Model

### Tasks Table

```sql
CREATE TABLE tasks (
    id TEXT PRIMARY KEY,           -- Short hash: bl-a1b2
    title TEXT NOT NULL,
    project TEXT NOT NULL,         -- contextify, admin, client
    status TEXT DEFAULT 'open',    -- open, in_progress, done, archived
    priority INTEGER DEFAULT 2,    -- 0=P0 (critical), 1=P1, 2=P2, 3=P3
    due DATE,                      -- Optional due date
    defer DATE,                    -- Hidden until this date
    owner TEXT,                    -- alex, sam (single owner, not shared)
    tags TEXT,                     -- Comma-separated: deadline,finance
    blocked_by TEXT,               -- Comma-separated task IDs or strings
    parent_id TEXT,                -- Parent task ID for subtasks
    notes TEXT,                    -- Freeform notes
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    completed_at DATETIME,         -- When status changed to done
    FOREIGN KEY (parent_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE INDEX idx_tasks_project ON tasks(project);
CREATE INDEX idx_tasks_status ON tasks(status);
CREATE INDEX idx_tasks_due ON tasks(due);
CREATE INDEX idx_tasks_parent ON tasks(parent_id);
```

### Task References Table

```sql
CREATE TABLE task_refs (
    task_id TEXT NOT NULL,
    ref_type TEXT NOT NULL,        -- markdown, linear, github, url, etc.
    ref_value TEXT NOT NULL,       -- Path, ticket ID, URL
    label TEXT,                    -- Optional display name
    PRIMARY KEY (task_id, ref_type, ref_value),
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);
```

### ID Generation

Task IDs use format `bl-XXXX` where XXXX is a 4-character lowercase alphanumeric hash derived from title + timestamp. This prevents collisions while keeping IDs short and typeable.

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
  contextify:
    path: ~/code/projects/contextify
    description: Personal product - AI session monitor
  admin:
    path: /path/to/admin
    description: Household admin
  client:
    path: ~/code/example
    description: Client contract work via Agency

# Default settings
defaults:
  priority: 2
  owner: alex

# Database location (optional, defaults shown)
database:
  path: ~/.local/share/bloon/bloon.db
  # Alternative for cloud sync:
  # path: ~/Dropbox/bloon/bloon.db
```

---

## CLI Commands

### Task Creation

```bash
# Basic
bloon add "Task title" -p PROJECT

# Full options
bloon add "Renew car registration" \
    -p admin \
    --due 2026-01-15 \
    --defer 2026-01-10 \
    --priority 0 \
    --owner alex \
    --tags deadline,finance,penalty-risk \
    --ref markdown:~/admin/inbox/registration.md \
    --ref url:https://example.test/registration \
    --note "Fee is on the renewal notice, confirm the amount"

# With parent (subtask)
bloon add "Report route skeleton" -p client --parent bl-a1b2 --ref linear:PROJ-101
```

### Querying Tasks

```bash
# Ready tasks (unblocked, not deferred, not done, leaf tasks only)
bloon ready                        # All projects
bloon ready -p admin               # Single project
bloon ready --due-within 7d        # Due in next 7 days
bloon ready --tags token-burn      # By tag
bloon ready --owner alex          # By owner

# Blocked tasks
bloon blocked                      # All blocked tasks
bloon blocked -p contextify        # Single project

# List all tasks
bloon list                         # All open tasks
bloon list -p admin                # Single project
bloon list --status done           # Completed tasks
bloon list --all                   # Include done/archived
bloon list --include-parents       # Show hierarchy

# Search
bloon search "taxes"               # Search title and notes
bloon search "PROJ" -p client     # Search within project

# Show task details
bloon show bl-a1b2                 # Full details with subtasks
```

### Modifying Tasks

```bash
# Update fields
bloon edit bl-a1b2 --status in_progress
bloon edit bl-a1b2 --due 2026-01-20
bloon edit bl-a1b2 --priority 1
bloon edit bl-a1b2 --owner alex
bloon edit bl-a1b2 --tags deadline,urgent  # Replaces all tags
bloon edit bl-a1b2 --add-tag urgent        # Adds tag
bloon edit bl-a1b2 --rm-tag finance        # Removes tag

# Complete a task
bloon done bl-a1b2
bloon done bl-a1b2 --note "Shipped in v1.2"

# Reopen a task
bloon reopen bl-a1b2

# Archive (hide from normal queries)
bloon archive bl-a1b2

# Delete (permanent)
bloon delete bl-a1b2
bloon delete bl-a1b2 --force       # Skip confirmation
```

### Dependencies

```bash
# Block a task
bloon block bl-a1b2 --by bl-c3d4              # By another task
bloon block bl-a1b2 --by "doctor-response"    # By external dependency

# Unblock
bloon unblock bl-a1b2 --from bl-c3d4
bloon unblock bl-a1b2 --from "doctor-response"
```

### References

```bash
# Add reference
bloon ref bl-a1b2 --add markdown:~/notes/design.md
bloon ref bl-a1b2 --add linear:PROJ-100
bloon ref bl-a1b2 --add github:banagale/contextify#42
bloon ref bl-a1b2 --add url:https://docs.example.com

# Remove reference
bloon ref bl-a1b2 --rm url:https://old-link.com

# List references
bloon refs bl-a1b2
```

### Output Formats

```bash
# Human-readable table (default)
bloon ready

# JSON for AI/scripting
bloon ready --json

# Quiet mode (IDs only, for scripting)
bloon ready -q

# Count only
bloon ready --count
```

---

## Example Workflows

### Workflow 1: Session Startup

Starting a new coding session, need context on what's pending.

```bash
$ bloon ready
PROJECT      ID        TITLE                              DUE         TAGS
admin        bl-a1b2   Renew car registration             Jan 15      deadline,finance
admin        bl-c3d4   Renew library card                 Jan 9       deadline,errand
client       bl-e5f6   PROJ-101 route skeleton          -           -
contextify   bl-g7h8   Fix timeline scroll bug            -           quick-win

$ bloon ready --due-within 7d
PROJECT      ID        TITLE                              DUE         TAGS
admin        bl-c3d4   Renew library card                 Jan 9       deadline,errand
```

### Workflow 2: Token-Burn Task Discovery

Main work is blocked, have spare AI quota to use productively.

```bash
$ bloon ready --tags token-burn
PROJECT      ID        TITLE                              DUE         TAGS
client       bl-o5p6   Audit memory files for relevance   -           token-burn,housekeeping
contextify   bl-q7r8   Update README with new features    -           token-burn,docs
admin        bl-s9t0   Research savings plan options      -           token-burn,finance

# Pick one and work on it
$ bloon edit bl-q7r8 --status in_progress
```

### Workflow 3: Cross-Project Dependency

example-app launch depends on a pending vendor decision.

```bash
# Create the blocking decision task
$ bloon add "vendor renewal decision" -p admin --due 2026-03-01 --tags decision
Created bl-k1l2: vendor renewal decision [admin]

# Create dependent task
$ bloon add "Prepare Contextify quarterly review deck" -p contextify
Created bl-m3n4: Prepare Contextify quarterly review deck [contextify]

# Link them
$ bloon block bl-m3n4 --by bl-k1l2

# Query blocked tasks
$ bloon blocked
PROJECT      ID        TITLE                              BLOCKED BY
contextify   bl-m3n4   Prepare Contextify quarterly review deck      bl-k1l2 (vendor renewal)
```

### Workflow 4: Administration Deadline Tracking

Track life admin tasks with financial consequences.

```bash
$ bloon ready -p admin --tags penalty-risk
PROJECT      ID        TITLE                              DUE         TAGS
admin        bl-a1b2   Renew car registration             Jan 15      deadline,penalty-risk
admin        bl-u1v2   Annual filing fee                  Mar 1       deadline,penalty-risk

$ bloon ready -p admin --owner alex
PROJECT      ID        TITLE                              DUE         OWNER
admin        bl-x1y2   Schedule check-up appointments      Jan 20      alex
admin        bl-z3w4   Submit reimbursement receipts      Jan 31      alex
```

### Workflow 5: Client Epic with Subtasks

Managing a Linear epic with multiple tickets across worktrees.

```bash
# Create epic
$ bloon add "PROJ-100 Export Report" -p client --tags epic --ref linear:PROJ-100
Created bl-epic: PROJ-100 Export Report [client]

# Add subtasks (Linear tickets)
$ bloon add "Report route skeleton" -p client --parent bl-epic --ref linear:PROJ-101
$ bloon add "Report layout" -p client --parent bl-epic --ref linear:PROJ-102
$ bloon add "Wire export redirect" -p client --parent bl-epic --ref linear:PROJ-103

# Add private prep task (not in Linear)
$ bloon add "Research: does the API support bulk export?" -p client --parent bl-epic --tags private

# View epic with subtasks
$ bloon show bl-epic
ID:       bl-epic
Title:    PROJ-100 Export Report
Project:  client
Status:   open
Tags:     epic
Refs:     [linear] PROJ-100

Subtasks (4):
  [ ] bl-101  Report route skeleton     [linear:PROJ-101]
  [ ] bl-102  Report layout             [linear:PROJ-102]
  [ ] bl-103  Wire export redirect             [linear:PROJ-103]
  [ ] bl-priv  Research: does the API support bulk export?  [private]

# Ready shows leaf tasks, not the epic
$ bloon ready -p client
PROJECT      ID        TITLE                              TAGS
client       bl-101   Report route skeleton        -
client       bl-102   Report layout                -
client       bl-103   Wire export redirect                -
client       bl-priv   Research: does the API support bulk export?  private
```

### Workflow 6: Mobile Document Intake (via Admin App)

Photo of mail processed through admin app into bloon task.

```
1. User takes photo of utility refund letter on phone
2. Mobile app sends to Admin app with note: "deposited check into household account"
3. Admin app:
   - Saves image to inbox/
   - Creates markdown doc with extracted info
   - Creates bloon task:
     bloon add "Utility refund received" -p admin \
       --owner alex \
       --tags finance,completed \
       --note "Deposited $25 to household account, confirmation #12345" \
       --ref markdown:inbox/2026-01-utility-refund.md
4. User sees task in bloon ready (or already done if auto-completed)
```

### Workflow 7: AI Agent Integration

Claude Code querying tasks at session start.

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
    "owner": "alex",
    "tags": ["deadline", "finance", "penalty-risk"],
    "blocked_by": [],
    "parent_id": null,
    "refs": [
      {"type": "markdown", "value": "~/admin/inbox/registration.md"}
    ]
  },
  {
    "id": "bl-g7h8",
    "title": "Fix timeline scroll bug",
    "project": "contextify",
    "status": "open",
    "priority": 2,
    "due": null,
    "owner": "alex",
    "tags": ["quick-win"],
    "blocked_by": [],
    "parent_id": null,
    "refs": []
  }
]
```

---

## TODOS.md Migration Plan

This migration validates that bloon can fully replace Contextify's TODOS.md.

### Pre-Migration Checklist

Before migrating, bloon must support:

- [x] Priority levels (P0-P3 → priority 0-3)
- [x] Status tracking (not started, in progress, done)
- [x] Tags for categorization
- [x] References to supporting docs
- [x] Subtasks with parent relationships
- [x] Notes field for context/background
- [x] Search across tasks
- [ ] `bloon import-todos` command (v2, manual migration for v1)

### Migration Process

#### Step 1: Export Current State

```bash
# Document current TODOS.md structure
cat ~/code/projects/contextify/TODOS.md | head -100
```

#### Step 2: Create Parent Tasks (Epics/Sections)

Map TODOS.md sections to parent tasks:

```bash
# P0 items
bloon add "Reduce AI Thinking Messages in Timeline" -p contextify --priority 0 --tags p0

# P1 sections
bloon add "Image Rendering Pipeline Optimization" -p contextify --priority 1 --tags p1,performance
bloon add "Image Rendering UI/UX Polish" -p contextify --priority 1 --tags p1,ux
bloon add "Performance Audit" -p contextify --priority 1 --tags p1,performance
```

#### Step 3: Create Subtasks

Map individual TODO items to subtasks:

```bash
# Under "Reduce AI Thinking Messages"
bloon add "#THINKING-FILTER: Filter out AI thinking messages" \
  -p contextify \
  --parent bl-thinking \
  --priority 0 \
  --note "Regression from side chain feature. Main timeline should show user messages, assistant responses, and tool use - not thinking."

# Under "Image Rendering Pipeline"
bloon add "#IMAGE-RENDER-UX: Address minor UX issues" \
  -p contextify \
  --parent bl-imgpipe \
  --priority 1 \
  --tags image-render \
  --note "Index bounds, gestures, decode errors"

# Under "Image Rendering UI/UX Polish"
bloon add "#IMG-POLISH-THUMBNAILS: Refine thumbnail styling" \
  -p contextify \
  --parent bl-imgux \
  --priority 1 \
  --tags image-render,ux

bloon add "#IMG-POLISH-A11Y: Add VoiceOver support" \
  -p contextify \
  --parent bl-imgux \
  --priority 1 \
  --tags image-render,a11y
```

#### Step 4: Migrate Supporting Doc References

```bash
bloon ref bl-perf --add markdown:build/notes/todo-support/PERF-AUDIT-plan.md
bloon ref bl-perf --add markdown:build/docs/performance/benchmark-guide.md
```

#### Step 5: Validate Migration

```bash
# Count tasks by priority
bloon list -p contextify --count
bloon list -p contextify --priority 0 --count
bloon list -p contextify --priority 1 --count

# Verify structure
bloon list -p contextify --include-parents

# Test queries
bloon ready -p contextify
bloon ready -p contextify --tags performance
bloon search "thinking" -p contextify
```

#### Step 6: Delete TODOS.md

Once validated:

```bash
cd ~/code/projects/contextify
git rm TODOS.md
git commit -m "chore: migrate TODOS.md to bloon task database"
```

### Post-Migration Workflow

Instead of editing TODOS.md:

```bash
# Add new task
bloon add "New feature request" -p contextify --priority 2

# Update task status
bloon edit bl-xxxx --status in_progress

# Complete task
bloon done bl-xxxx --note "Shipped in v1.3"

# Query what to work on
bloon ready -p contextify
```

---

## Storage

### File Locations

| Data | Path | Notes |
|------|------|-------|
| Database | `~/.local/share/bloon/bloon.db` | SQLite, can be cloud-synced |
| Config | `~/.config/bloon/config.yaml` | Project registry, defaults |

### Cloud Sync

For multi-machine access, place database in cloud-synced folder:

```yaml
# ~/.config/bloon/config.yaml
database:
  path: ~/Dropbox/bloon/bloon.db
```

**Assumption:** Single-writer (personal use). No conflict resolution needed.

---

## Roadmap

### v1.0 - Core (Current)

- [x] Project scaffolding
- [ ] Database layer (SQLite, migrations)
- [ ] Config loader (YAML)
- [ ] ID generation (bl-XXXX)
- [ ] Core commands: add, list, ready, show, edit, done, delete
- [ ] Subtasks (parent_id)
- [ ] Dependencies (blocked_by)
- [ ] References (task_refs table)
- [ ] Search command
- [ ] JSON output mode
- [ ] Owner field

### v2.0 - Import/Export

- [ ] `bloon import-todos <path>` - Parse TODOS.md format
- [ ] `bloon import-inbox <path>` - Parse admin markdown frontmatter
- [ ] `bloon export --ics` - Calendar export for deadlines
- [ ] `bloon export --json` - Full database export
- [ ] `bloon gc` - Archive done tasks older than N days

### v3.0 - Advanced Features

- [ ] Recurring tasks (`--recur weekly|monthly|quarterly|yearly`)
- [ ] History/audit log (task change history)
- [ ] `bloon stats` - Completion metrics, velocity
- [ ] Shell completions (bash, zsh, fish)
- [ ] Interactive mode (`bloon tui`)

### v4.0 - API & Mobile

- [ ] REST API layer (for mobile/web clients)
- [ ] Authentication (API keys or OAuth)
- [ ] Mobile app (iOS) - query and update tasks
- [ ] Real-time sync (if needed beyond cloud storage)
- [ ] Webhook notifications on task changes

---

## Non-Goals

These are explicitly out of scope:

- **Per-repo task storage** - Use beads if you want tasks in each repo
- **Team collaboration** - This is a personal task system
- **Web UI** - CLI-first, mobile app later
- **Document processing** - Admin app handles this, not bloon
- **Linear/GitHub sync** - Manual mirroring via refs, not auto-sync
- **Complex recurring rules** - Simple intervals only (weekly, monthly)

---

## Design Decisions

### Why SQLite over JSONL?

- Queryable without loading entire file
- Indexes for fast filtering
- ACID transactions
- Cloud sync works fine for single-writer

### Why single owner, not "joint"?

Tasks have one responsible person. "Joint" is about the nature of a decision (affects both people), not shared responsibility. Use tags for coordination:

```bash
bloon add "Choose a phone plan" -p admin --owner alex --tags joint,decision
```

### Why subtasks as tasks with parent_id?

- Everything is queryable the same way
- No special subtask table or logic
- Parent can be any task, enabling flexible hierarchies
- `bloon ready` naturally shows leaf tasks

### Why refs are opaque strings?

Bloon doesn't validate or fetch refs. It just stores them. This keeps bloon simple and decoupled from external systems. The ref format `type:value` is a convention, not enforced.

---

## Appendix: Tag Conventions

| Tag | Meaning | Projects |
|-----|---------|----------|
| `token-burn` | Low-priority, good for spare AI quota | All |
| `quick-win` | Small task, high value | All |
| `deadline` | Has a hard due date | Admin |
| `penalty-risk` | Financial penalty if missed | Admin |
| `joint` | Requires coordination between owners | Admin |
| `decision` | Requires a choice | Admin |
| `private` | Not in external system (Linear) | Client |
| `epic` | Parent task grouping subtasks | All |
| `p0`, `p1`, `p2`, `p3` | Priority tags (alternative to field) | Contextify |
| `performance`, `ux`, `a11y` | Category tags | Contextify |
