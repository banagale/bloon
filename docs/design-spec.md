# Bloon Design Specification

> **Historical document.** It records design intent at the time it was written. Commands it names that are not in `bloon --help` (`export`, `export-attachment`, `import-inbox`, `import-todos`, `migrate-config`) were planned and never shipped; use `bloon --help` and the README for the current CLI.

**Version:** 0.2.0
**Date:** 2026-01-05
**Status:** Draft

## Overview

Bloon is a CLI-first cross-project task database. It provides a unified query layer for tasks across multiple projects, each with their own workflows and source systems.

**Name origin:** Short for "doubloon" (treasure coin), evoking a collection of valuable tasks.

**Core philosophy:**
- Pure task layer - bloon stores tasks, nothing else
- CLI-first with JSON output for automation/AI
- Other systems (admin app, example-app, etc.) are clients that create/resolve tasks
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

- Linear tickets assigned to the user are mirrored in bloon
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
│   PROJ-9008: Implement reference-capture endpoint                   │
│   - Public description                                              │
│   - Client-visible comments                                         │
└──────────────────────────────┬──────────────────────────────────────┘
                               │
                               │ ref: linear:PROJ-9008
                               ▼
┌─────────────────────────────────────────────────────────────────────┐
│                         Bloon Shadow                                │
│                                                                     │
│   pd-1: PROJ-9008 shadow                                            │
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
bloon comment pd-1 "Research: reference-capture approach looks promising"
bloon comment pd-1 "Rate limit concern: check batch endpoint limits"
bloon comment pd-1 "Ask PM: is 500ms latency acceptable?"

# When switching AI sessions, load the task handoff
bloon context pd-1 --json
# Returns task details, all comments, refs, Linear results, and the primary brief
```

Context includes attachment metadata and inlines eligible primary attachment
text. It names omitted attachment content with the command that retrieves it.
It carries the parent ID and points to the parent's brief when present.
Use `bloon show TASK_ID --json` for subtasks and typed links and
`bloon log TASK_ID` for the activity log.

The shadow ticket workflow keeps sensitive notes local while maintaining traceability to the original issue via the ref.

### External PM Adapter (bl-152)

The external PM adapter provides an abstraction layer for integrating with external project management systems (Linear, GitHub Issues, Jira, etc.).

**Architecture:**

```
┌─────────────────────────────────────────────────────────────────────┐
│                        External PM Adapter                          │
│                      (src/bloon/external_pm.py)                     │
│                                                                     │
│   • Abstract interface for PM operations                            │
│   • Delegates to project-specific skills                            │
│   • Normalizes status/data across systems                           │
└─────────────────────────────────────────────────────────────────────┘
        │                    │                    │
        ▼                    ▼                    ▼
   ┌─────────┐         ┌─────────┐         ┌─────────┐
   │ Linear  │         │ GitHub  │         │  Jira   │
   │  Skill  │         │  Skill  │         │  Skill  │
   └─────────┘         └─────────┘         └─────────┘
```

**Project Configuration:**

```yaml
# project-config.yaml
task:
  external:
    linear:
      team: PROJ                    # Linear team prefix
      skill: linear-integration      # Skill to invoke for operations
      user_id: "00000000-0000-0000-0000-000000000000"        # Your user ID in Linear
```

**Skill Contract:**

External PM skills should support these operations (not all required):

| Operation | Description | Required |
|-----------|-------------|----------|
| `list_assigned(status)` | Fetch issues assigned to user | Yes |
| `read(id)` | Get issue details | Yes |
| `get_status(id)` | Get current status | Yes |
| `create(title, ...)` | Create new issue | No (approval required) |
| `update(id, ...)` | Update issue | No (approval required) |

**Auto-sync at Session Start:**

The SessionStart hook checks for:
1. **Unshadowed issues**: Assigned issues in external PM without bloon shadows
2. **Stale shadows**: External issues marked Done but shadow still open

```
🔄 External PM (linear) - 3 new assigned issues without shadows:
  - PROJ-9008: Implement endpoint
  - PROJ-9009: Fix validation
  Run 'bloon sync --create' to create shadows

⚠️ Stale shadows (1) - external issues done but shadows open:
  - pd-5 → PROJ-9007 (external: done)
  Consider closing with 'bloon done pd-5'
```

**Commands:**

```bash
bloon sync -p PROJECT            # Check sync status
bloon sync -p PROJECT --create   # Auto-create missing shadows
bloon sync --status all          # Include todo items (not just in_progress)
bloon shadow PROJ-XXX           # Create shadow for specific issue
bloon shadow PROJ-XXX --force   # Create even if shadow exists (duplicate)
```

**Design Decisions:**

1. **Only auto-shadow "In Progress" issues** - Reduces noise from backlog
2. **Prompt for shadow creation** - Don't auto-create without user approval
3. **Stale detection alerts** - Notify but don't auto-close shadows
4. **Flat structure** - Don't mirror external hierarchy, store parent in metadata
5. **Read ops auto-run, write ops need approval** - Protect external system

---

## Data Model

### Tasks Table

```sql
CREATE TABLE tasks (
    id TEXT PRIMARY KEY,           -- Short hash: bl-a1b2
    title TEXT NOT NULL,
    project TEXT NOT NULL,         -- example-app, admin, orchestrator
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
    description TEXT,              -- Human/AI-readable description of what the ref contains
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
  example-app:
    path: /path/to/example-app
    description: Personal product - AI session monitor
  admin:
    path: /path/to/admin
    description: Household admin
  orchestrator:
    path: /path/to/orchestrator
    description: Client contract work via consulting

# Default settings
defaults:
  priority: 2
  owner: alex

# Database location (optional, defaults shown)
database:
  path: ~/.local/share/bloon/bloon.db
  # Multi-machine sync uses Valt (see docs/cloud-sync.md); the database stays
  # local and is not placed in a file-sync folder.

# Attachments settings (optional)
attachments:
  # Files directory for large attachments. Defaults to <db_dir>/files
  # files_dir: /path/to/files  # Override if needed
  # Size threshold in bytes. Files >= this size stored externally.
  # threshold: 524288  # 512KB default, configurable in future versions
```

### Project Config Schema (project-config.yaml)

Per-project configuration lives in `project-config.yaml` at the project root:

```yaml
schema_version: 1
repo: example
description: Example project

task:
  default_priority: 2
  autofocus: true  # Auto-set focus after bloon init (default: true)

  # External PM integration (optional)
  external:
    linear:
      team: PROJ                    # Linear team prefix
      skill: linear-integration      # Skill to invoke for operations
      user_id: "00000000-0000-0000-0000-000000000000"        # Your user ID in Linear
```

The `task.autofocus` setting controls whether `bloon init` automatically sets focus to the highest priority task. Set to `false` to disable auto-focus and manually select tasks.

---

## CLI Commands

### Project Initialization

The `bloon init` command provides a unified entry point for project work alignment. It auto-detects project type and routes to the appropriate initialization flow.

```bash
bloon init [OPTIONS]

Options:
  --json          Output as JSON (for AI consumption)
  --yes           Skip confirmation prompts (auto-yes)
  --no-focus      Don't auto-set focus after initialization
  --status TEXT   Filter external issues by status [default: in_progress]
```

**Detection Logic:**

```
bloon init
    |
    v
[Check for project-config.yaml in cwd or ancestors]
    |
    +-- NOT FOUND --> [New/Unconfigured Project Flow]
    |
    +-- FOUND --> [Read project-config.yaml]
                      |
                      v
                 [Check task.external.linear OR task.external.github]
                      |
                      +-- PRESENT --> [External PM Project Flow]
                      |
                      +-- ABSENT --> [Bloon-only Project Flow]
```

#### Flow 1: New/Unconfigured Project

When no `project-config.yaml` is found, init guides creation of a new project:

```
$ bloon init
No project configuration found.

Project setup:
  Repository name: [auto-detected from git remote or directory name]
  Description: [prompt]
  Task prefix: [reuse registered/imported prefix, otherwise suggest from name]

Create project-config.yaml? [Y/n]
```

**Actions:**
1. Detect git remote URL or use directory name as default repo name
2. Prompt for repo name, description, prefix (unless `--yes`). Recover a missing
   registration from existing numeric task IDs before suggesting a prefix from
   the name. Validate prefixes as a letter followed by letters or digits; see
   [local registration after sync](cloud-sync.md#setup-and-initial-reconciliation).
3. Create `project-config.yaml` in cwd
4. Register project in `~/.config/bloon/config.yaml` with path
5. Offer to create first task (unless `--yes` which skips)

#### Flow 2: External PM Project (Linear/GitHub)

When `project-config.yaml` contains `task.external.linear` or `task.external.github`:

```
$ bloon init
Project: product (Linear: PROJ)

Work alignment will:
  - Query your assigned issues from Linear
  - Create local shadow tasks for tracking
  - NOT modify any Linear issues

Proceed? [Y/n]

Syncing with Linear...
  Found 5 assigned issues in progress
  Creating shadows:
    pd-22: Shadow: New feature X (PROJ-9012)
    pd-23: Shadow: Bug fix Y (PROJ-9013)
    ...

  Stale shadows detected:
    pd-14 -> PROJ-9007 (external: Done)
    Consider closing with: bloon done pd-14

Focus set to: pd-22 (highest priority in progress)
```

**Actions:**
1. Load external PM config
2. Show explanation message about what will happen
3. Consent prompt (skipped with `--yes`)
4. Query unshadowed issues from external PM
5. Create shadows for each unshadowed issue
6. Report stale shadows (external issues done but shadows open)
7. Auto-set focus to highest priority task (unless `--no-focus` or `task.autofocus: false`)

#### Flow 3: Bloon-only Project

When `project-config.yaml` exists but no `task.external.*`:

```
$ bloon init
Project: bloon (bloon-native)

Analyzing project state...
  Git branch: main-wb1
  Open tasks: 12 (2 P1, 5 P2, 5 P3)

Recent sessions (via Contextify):
  - 2h ago: Working on bl-152, 87% context used
  - Yesterday: Completed bl-147

Suggested focus:
  1. bl-158 (P1): Unified project work alignment [in progress]
  2. bl-155 (P1): Improve session checkpoint recovery [open]

Focus set to: bl-158
```

**Actions:**
1. Get project info from current directory
2. Get git context (branch, commit)
3. Query Contextify for recent sessions (graceful degradation if unavailable)
4. List open tasks by priority
5. Select highest priority open/in_progress task
6. Auto-set focus (unless `--no-focus` or `task.autofocus: false`)

#### JSON Output Schema

All flows output structured JSON with `--json`:

```json
{
  "ok": true,
  "project_type": "new|external_pm|bloon_only",
  "project": "project_name",
  "pm_type": "linear|github|null",

  "created": {
    "config_path": "/path/to/project-config.yaml",
    "prefix": "ex"
  },

  "git": {
    "branch": "main-wb1",
    "commit": "ba9dd5f"
  },

  "sync_result": {
    "unshadowed_found": 5,
    "shadows_created": [],
    "stale": [],
    "errors": []
  },

  "recent_sessions": [],

  "open_tasks": {
    "p0": 0, "p1": 2, "p2": 5, "p3": 5, "total": 12
  },

  "suggestions": [],

  "focus": {
    "task_id": "bl-158",
    "title": "...",
    "reason": "highest_priority_in_progress|user_selected|none"
  },

  "warnings": [],
  "error": null
}
```

### Task Creation

All user-facing task creation paths allocate the friendly task ID and insert the
task row through a single DB-layer allocator boundary. The allocator holds a
serialized SQLite write transaction while it repairs the project counter, picks
the next candidate ID, inserts the task, and advances `projects.next_seq`. This
prevents same-machine parallel `bloon add`, `decompose --execute`, shadow, sync,
and bootstrap flows from racing on the same `{prefix}-{seq}` value. Explicit-ID
inserts still exist for migrations, imports, tests, and repair flows.

Across machines the canonical identity is `tasks.uuid`; the friendly id is a
display label, so sync matches rows by UUID. Disconnected machines can still mint
the same `{prefix}-{seq}` for different tasks; a zero-config collision-proof
scheme (UUID plus a hash-derived placeholder display id) is the going-forward
fix, and until it lands such collisions are non-fatal and healed by
`bloon cloud reconcile` (see docs/cloud-sync.md and docs/conflict-reconciliation.md).

```bash
# Basic
bloon add PROJECT "Task title"

# Full options
bloon add admin "Renew car registration" \
    --due 2026-01-15 \
    --defer 2026-01-10 \
    --priority 0 \
    --owner alex \
    --tags deadline,finance,penalty-risk \
    --ref markdown:~/admin/inbox/registration.md \
    --ref url:https://example.test/registration \
    --note "Fee is on the renewal notice, confirm the amount"

# With parent (subtask)
bloon add orchestrator "Report route skeleton" --parent bl-a1b2 --ref linear:PROJ-101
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
bloon blocked -p example-app        # Single project

# List all tasks
bloon list                         # All open tasks
bloon list -p admin                # Single project
bloon list --status done           # Completed tasks
bloon list --all                   # Include done/archived
bloon list --include-parents       # Show hierarchy
bloon list --has-attachments       # Only tasks with attachments

# Sorting
bloon list --sort newest           # Most recently created first
bloon list --sort priority:desc    # Lowest priority first
bloon list --sort due              # By due date (soonest first)
bloon list --sort status           # By workflow state (open -> in_progress -> done)
bloon list --sort title            # Alphabetical by title

# Search
bloon search "registration"               # Search titles, descriptions, and comments
bloon search pd-123                 # Find an exact internal task ID (case-insensitive)
bloon search "keyword" -p orchestrator # Search text within a project
bloon search --ref linear:TEAM-123  # Search external references
bloon search --has-attachments     # All tasks with attachments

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
bloon edit bl-a1b2 --add-tag urgent        # Adds tag (comma list or repeat)
bloon edit bl-a1b2 --rm-tag finance        # Removes tag
bloon edit bl-a1b2 --replace-tags deadline,urgent  # Replaces all tags
bloon edit bl-a1b2 --tags urgent           # Add-only; refused if it would drop a tag

# Every edit prints a per-field before -> after diff; changes are recorded
bloon history bl-a1b2                      # Field history on this machine
bloon revert bl-a1b2 --field tags          # Restore the previous value
# See docs/edit-safety.md for the replace-all audit

# Complete a task
bloon done bl-a1b2
bloon done bl-a1b2 --note "Shipped in v1.2"

# Move to different project (ID changes to match new prefix)
bloon move bl-a1b2 admin
# Note: All subtasks are moved along with the parent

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

### Task Decomposition

```bash
# Coaching packet: items with stable IDs, the brief, subtasks, rules, schema
bloon decompose bl-a1b2 --json

# Validate an agent-written work-unit plan and preview it
bloon decompose bl-a1b2 --units @/tmp/bl-a1b2-plan.json

# Create the units, blocks links and closing subtasks; attach the plan
bloon decompose bl-a1b2 --units @/tmp/bl-a1b2-plan.json --execute

# Re-plan onto existing subtasks after the definition changes
bloon decompose bl-a1b2 --units @/tmp/bl-a1b2-plan.json --refresh --execute

# One subtask per done_when item (small, step-shaped tasks)
bloon decompose bl-a1b2 --per-item --execute

# Define done_when criteria and decompose in one step
bloon decompose bl-a1b2 --define '- Step A\n- Step B'
```

Decompose is coach-then-apply. Without a plan it prints a coaching packet for the calling agent
and creates nothing. The agent groups the items into work units and submits a JSON plan; bloon
refuses a plan with an uncovered item, an item covered twice, a dependency cycle or dangling
link, a unit without done_when or a stale item set, warns on fragmented or oversized plans, and
with `--execute` creates one subtask per unit with its items copied verbatim. Refresh matches by
stable item ID and unit key, never deletes manually added subtasks, and never rewrites or
deletes in-progress or done subtasks without `--confirm`. Gate units are closed only by the
operator. Each applied plan is attached as a version. See [decompose.md](decompose.md).

When called on a task without `done_when`, decompose outputs lifecycle-aware guidance instead of hard-stopping. It infers the task's phase (captured vs research) based on available context (description, comments) and suggests appropriate next steps. The `--define` flag lets AI agents set `done_when` and decompose in a single command, bridging the Research-to-Defined transition.

Duplicate guard: `--execute` without `--refresh` fails if pending subtasks already exist, preventing accidental duplicates. A bare `--execute` with neither `--units` nor `--per-item` is refused.

`add`, `edit` and `attachment add --primary` print a one-line decompose nudge when the definition changes materially (item hashes, the primary-attachment hash, a description diff over about 20% of lines), and stay quiet on typo, formatting and status-only edits.

### References

```bash
# Add reference with description (helps AI understand without fetching)
bloon ref bl-a1b2 --add "url:https://docs.example.com|API design document"
bloon ref bl-a1b2 --add "linear:PROJ-100|Parent epic for auth refactor"

# Add reference without description
bloon ref bl-a1b2 --add markdown:~/notes/design.md
bloon ref bl-a1b2 --add github:example/example-app#42

# Remove reference
bloon ref bl-a1b2 --rm url:https://old-link.com

# List references
bloon refs bl-a1b2
```

### Output Formats

```bash
# Human-readable table (default)
bloon list -p PROJECT

# Markdown (for documentation, reports)
bloon list -p PROJECT --format markdown
bloon list -p PROJECT --format md          # alias

# CSV (for spreadsheets, data analysis)
bloon list -p PROJECT --format csv

# JSON for AI/scripting
bloon list -p PROJECT --json
bloon list -p PROJECT --format json        # equivalent

# Quiet mode (IDs only, for scripting)
bloon list -p PROJECT -q

# Count only
bloon list -p PROJECT --count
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
orchestrator bl-e5f6   PROJ-101 route skeleton          -           -
example-app  bl-g7h8   Fix timeline scroll bug            -           quick-win

$ bloon ready --due-within 7d
PROJECT      ID        TITLE                              DUE         TAGS
admin        bl-c3d4   Renew library card                 Jan 9       deadline,errand
```

### Workflow 2: Token-Burn Task Discovery

Main work is blocked, have spare AI quota to use productively.

```bash
$ bloon ready --tags token-burn
PROJECT      ID        TITLE                              DUE         TAGS
orchestrator bl-o5p6   Audit memory files for relevance   -           token-burn,housekeeping
example-app  bl-q7r8   Update README with new features    -           token-burn,docs
admin        bl-s9t0   Research savings plan options      -           token-burn,finance

# Pick one and work on it
$ bloon edit bl-q7r8 --status in_progress
```

### Workflow 3: Cross-Project Dependency

example-app launch depends on a pending vendor decision.

```bash
# Create the blocking decision task
$ bloon add admin "vendor renewal decision" --due 2026-03-01 --tags decision
Created bl-k1l2: vendor renewal decision [admin]

# Create dependent task
$ bloon add example-app "Prepare example-app quarterly review deck"
Created bl-m3n4: Prepare example-app quarterly review deck [example-app]

# Link them
$ bloon block bl-m3n4 --by bl-k1l2

# Query blocked tasks
$ bloon blocked
PROJECT      ID        TITLE                              BLOCKED BY
example-app  bl-m3n4   Prepare example-app quarterly review deck      bl-k1l2 (vendor renewal)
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
$ bloon add orchestrator "PROJ-100 Export Report" --tags epic --ref linear:PROJ-100
Created bl-epic: PROJ-100 Export Report [orchestrator]

# Add subtasks (Linear tickets)
$ bloon add orchestrator "Report route skeleton" --parent bl-epic --ref linear:PROJ-101
$ bloon add orchestrator "Report layout" --parent bl-epic --ref linear:PROJ-102
$ bloon add orchestrator "Wire export redirect" --parent bl-epic --ref linear:PROJ-103

# Add private prep task (not in Linear)
$ bloon add orchestrator "Research: does the API support bulk export?" --parent bl-epic --tags private

# View epic with subtasks
$ bloon show bl-epic
ID:       bl-epic
Title:    PROJ-100 Export Report
Project:  orchestrator
Status:   open
Tags:     epic
Refs:     [linear] PROJ-100

Subtasks (4):
  [ ] bl-101  Report route skeleton     [linear:PROJ-101]
  [ ] bl-102  Report layout             [linear:PROJ-102]
  [ ] bl-103  Wire export redirect             [linear:PROJ-103]
  [ ] bl-priv  Research: does the API support bulk export?  [private]

# Ready shows leaf tasks, not the epic
$ bloon ready -p orchestrator
PROJECT      ID        TITLE                              TAGS
orchestrator bl-101   Report route skeleton        -
orchestrator bl-102   Report layout                -
orchestrator bl-103   Wire export redirect                -
orchestrator bl-priv   Research: does the API support bulk export?  private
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
     bloon add admin "Utility refund received" \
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
    "project": "example-app",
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
cat /path/to/example-app/TODOS.md | head -100
```

#### Step 2: Create Parent Tasks (Epics/Sections)

Map TODOS.md sections to parent tasks:

```bash
# P0 items
bloon add example-app "Reduce AI Thinking Messages in Timeline" --priority 0 --tags p0

# P1 sections
bloon add example-app "Image Rendering Pipeline Optimization" --priority 1 --tags p1,performance
bloon add example-app "Image Rendering UI/UX Polish" --priority 1 --tags p1,ux
bloon add example-app "Performance Audit" --priority 1 --tags p1,performance
```

#### Step 3: Create Subtasks

Map individual TODO items to subtasks:

```bash
# Under "Reduce AI Thinking Messages"
bloon add example-app "#THINKING-FILTER: Filter out AI thinking messages" \
  --parent bl-thinking \
  --priority 0 \
  --note "Regression from side chain feature. Main timeline should show user messages, assistant responses, and tool use - not thinking."

# Under "Image Rendering Pipeline"
bloon add example-app "#IMAGE-RENDER-UX: Address minor UX issues" \
  --parent bl-imgpipe \
  --priority 1 \
  --tags image-render \
  --note "Index bounds, gestures, decode errors"

# Under "Image Rendering UI/UX Polish"
bloon add example-app "#IMG-POLISH-THUMBNAILS: Refine thumbnail styling" \
  --parent bl-imgux \
  --priority 1 \
  --tags image-render,ux

bloon add example-app "#IMG-POLISH-A11Y: Add VoiceOver support" \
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
bloon list -p example-app --count
bloon list -p example-app --priority 0 --count
bloon list -p example-app --priority 1 --count

# Verify structure
bloon list -p example-app --include-parents

# Test queries
bloon ready -p example-app
bloon ready -p example-app --tags performance
bloon search "thinking" -p example-app
```

#### Step 6: Delete TODOS.md

Once validated:

```bash
cd /path/to/example-app
git rm TODOS.md
git commit -m "chore: migrate TODOS.md to bloon task database"
```

### Post-Migration Workflow

Instead of editing TODOS.md:

```bash
# Add new task
bloon add example-app "New feature request" --priority 2

# Update task status
bloon edit bl-xxxx --status in_progress

# Complete task
bloon done bl-xxxx --note "Shipped in v1.3"

# Query what to work on
bloon ready -p example-app
```

---

## Storage

### File Locations

| Data | Path | Notes |
|------|------|-------|
| Database | `~/.local/share/bloon/bloon.db` | SQLite, can be cloud-synced |
| Config | `~/.config/bloon/config.yaml` | Project registry, defaults |

### Cloud Sync

Multi-machine sync is provided by Valt, a server that gives every task row a
canonical UUID and synchronizes at command boundaries. The database stays local;
it is not placed in a Dropbox or other file-sync folder. The friendly id
`{prefix}-{seq}` is a display label; sync matches rows by UUID. Disconnected
machines can still mint the same `{prefix}-{seq}` for different tasks, so bloon
makes such collisions non-fatal (an automatic pull skips and records them rather
than wedging) and `bloon cloud reconcile` heals them. A zero-config
collision-proof allocation scheme (UUID plus a hash-derived placeholder display
id) is the going-forward fix.

Comments, references, links, aliases and attachments sync as their own Valt
kinds. Every table is classified as synced or machine-local in
`src/bloon/sync_registry.py`, and a test fails on any table left unclassified.

See [Valt cloud sync](cloud-sync.md) for setup and offline behavior, and
[Reconciliation](conflict-reconciliation.md) for healing display-id collisions.
The historical Dropbox single-file sync path (single writer, conflict-copy
reconciliation) is documented under "Historical" in the reconciliation doc.

### Project Path Management

Projects can have an associated filesystem path for workspace detection and project-config.yaml discovery.

```bash
# Set path for a project
bloon project set-path PROJECT /path/to/project

# Auto-detect path for a project (searches common locations)
bloon project detect-path PROJECT
bloon project detect-path PROJECT --set  # Auto-set if found

# List projects (shows path and has_project_config fields)
bloon project list
```

---

## Attachments

Attachments allow files to be stored directly with tasks, providing a self-contained alternative to external references.

### Attachments vs References

| Concept | What it is | Bloon manages it? | Use case |
|---------|-----------|-------------------|----------|
| **Attachment** | File stored by bloon (in DB or managed dir) | Yes | Screenshots, receipts, small docs |
| **Reference** | Pointer to external resource | No | URLs, Linear tickets, large files elsewhere |

Both can coexist on the same task.

### Storage Strategy

**Hybrid approach with content-addressed deduplication:**

1. **Small files (< 512KB):** Stored as BLOBs directly in SQLite
2. **Large files (>= 512KB):** Stored in managed directory, path recorded in DB
3. **Deduplication:** Files are content-addressed by SHA-256 hash; same file attached to multiple tasks is stored once

**Files directory location:**

The `files/` directory is **relative to the database location** by default:

```
files_dir = db_path.parent / "files"
```

This keeps the files directory colocated with the database. Valt sync carries
attachments, including files in `files/` up to a configurable cap; larger files
are machine-local (see docs/cloud-sync.md). Examples:

| Database Path | Files Directory |
|---------------|-----------------|
| `~/.local/share/bloon/bloon.db` | `~/.local/share/bloon/files/` |
| `/custom/location/bloon.db` | `/custom/location/files/` |

Override via config if needed (not recommended):
```yaml
attachments:
  files_dir: ~/custom/path/files
```

**Directory structure:**
```
<db_dir>/
├── bloon.db              # SQLite database (includes small file BLOBs)
└── files/                # Large file storage (same parent as DB)
    ├── a1b2c3d4...       # Files named by hash (no extension)
    └── e5f6g7h8...
```

**Threshold configurability:** The 512KB threshold is hardcoded for v1.1 but the implementation should accept it as a parameter, enabling future config override without code changes.

### Data Model

```sql
-- Content-addressed storage (deduped across all tasks)
CREATE TABLE attachments (
    hash TEXT PRIMARY KEY,           -- SHA-256 of file content
    content BLOB,                    -- File bytes (NULL if stored externally)
    external_path TEXT,              -- Relative path in files/ dir (NULL if inline)
    size INTEGER NOT NULL,           -- File size in bytes
    compression TEXT NOT NULL DEFAULT 'none',
    mime_type TEXT,                  -- MIME type (image/png, application/pdf, etc.)
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    -- Enforce exactly one storage mode: either DB blob or external file
    CHECK (
        (content IS NOT NULL AND external_path IS NULL)
        OR
        (content IS NULL AND external_path IS NOT NULL)
    ),
    CHECK (compression IN ('none', 'zstd')),
    CHECK (compression = 'none' OR content IS NOT NULL),
    CHECK (size >= 0),
    -- external_path must be valid SHA-256 hex (64 chars, no traversal)
    CHECK (external_path IS NULL OR (
        length(external_path) = 64 AND
        external_path NOT LIKE '%/%' AND
        external_path NOT LIKE '%\%'
    ))
);

-- Many-to-many: tasks to attachments
CREATE TABLE task_attachments (
    task_id TEXT NOT NULL,
    hash TEXT NOT NULL,
    label TEXT,                      -- Optional per-task label for this attachment
    original_name TEXT,              -- Original filename (per-attachment-instance)
    mime_type TEXT,                  -- MIME type (per-attachment-instance)
    added_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (task_id, hash),
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
    FOREIGN KEY (hash) REFERENCES attachments(hash)
);

CREATE INDEX idx_task_attachments_task ON task_attachments(task_id);
CREATE INDEX idx_task_attachments_hash ON task_attachments(hash);
```

**Schema notes:**
- `original_name` and `mime_type` are in `task_attachments`, not `attachments`, because the same content may be attached with different names (e.g., `receipt.pdf` and `invoice-copy.pdf` are identical but named differently per task)
- CHECK constraints ensure data integrity: exactly one storage mode, non-negative size, and safe external paths
- `external_path` must be hash-only (no slashes) to prevent directory traversal attacks during GC

### Attachment Flow

```
User: bloon attach bl-a1b2 ~/Downloads/receipt.pdf

1. Stream-read file, compute SHA-256 hash of the original bytes (chunked, not all in RAM)
2. Check if hash exists in attachments table
   → Yes: Skip to step 4 (deduplication)
   → No: Continue to step 3
3. Store file:
   - If size < 512KB: Store bytes in `content` column. If size >= 256 bytes,
     compress the stored bytes with zstd level 3 and set `compression='zstd'`;
     otherwise store raw bytes with `compression='none'`.
   - If size >= 512KB:
     a. Write to files/<hash>.tmp.<pid> (temporary file)
     b. Stream copy content (chunked)
     c. Rename to files/<hash> (atomic on same filesystem)
     d. Store hash as `external_path` (just the hash, no directory)
   - Record original uncompressed size in attachments table
4. Insert row into task_attachments (task_id, hash, label, original_name, mime_type)
5. Update task's updated_at timestamp
6. Handle dedupe race: if PK conflict on insert, treat as success

Implementation notes:
- Hash computation must be streaming (chunked reads) to handle large files
- Hashes and `size` are based on original uncompressed bytes so dedupe identity
  and user-visible file size do not change when inline BLOBs are compressed.
- Attachment readers transparently decompress `compression='zstd'` rows before
  returning bytes to `attachment show`, `attachment export`, `attachment dump`,
  and other call sites.
- External file writes use temp file + atomic rename to prevent corruption
- If atomic rename fails (destination exists from race), delete temp file and proceed
  (content is identical by hash definition)
- If concurrent attach operations race on same hash, one wins the insert,
  both succeed in linking to the attachment
- Re-attaching same file to same task: treat as UPDATE (allows changing label/name),
  not error. PK conflict triggers upsert behavior.
```

### CLI Commands

```bash
# Attach a file to a task
bloon attachment add bl-a1b2 ./receipt.pdf
bloon attachment add bl-a1b2 ./screenshot.png --label "Error state"
bloon attachment add bl-a1b2 ./receipt.pdf --move        # Delete source after copying
bloon attachment add bl-a1b2 --stdin --name data.json    # Read from stdin
bloon attachment add bl-a1b2 ./file --type image/png     # Override MIME detection
bloon attachment add bl-a1b2 ./file --json               # Output as JSON

# List attachments on a task
bloon attachment list bl-a1b2
bloon attachment list bl-a1b2 --json
bloon attachment list --all                          # List all attachments across tasks
bloon attachment list bl-a1b2 --short                # Hash prefix, name, size only

# Remove (unlink) - keeps blob if used by other tasks
bloon attachment remove bl-a1b2 a1b2c3d4    # By hash prefix (min 4 chars)
# Error if prefix is ambiguous: "prefix matches N attachments; provide more chars"

# Export attachment to file
bloon attachment export a1b2c3d4 ~/Desktop/renamed.pdf   # Explicit filename
bloon attachment export a1b2c3d4 ~/Desktop/ --task bl-a1b2  # Use original_name from specific task
bloon attachment export a1b2c3d4 ~/Desktop/ --force      # Overwrite if exists
# Note: Since original_name is per-task, export to directory requires --task flag
# Error if multiple names exist: "hash has names: receipt.pdf, invoice.pdf; use --task or explicit filename"

# Output attachment content to stdout
bloon attachment show a1b2c3d4

# One-shot migration - compress existing inline blobs in place
bloon attachment migrate-compress
bloon attachment migrate-compress --json

# Garbage collection - remove orphaned blobs
bloon gc --attachments
bloon gc --attachments --dry-run

# Verify attachment integrity
bloon verify --attachments                       # Check all external files exist
bloon verify --attachments --json                # Machine-readable output
```

### User Feedback on Storage Location

When attaching files, inform users about storage:

```bash
$ bloon attachment add bl-a1b2 ./small-image.png
Attached small-image.png to bl-a1b2 (stored in database, 128KB)

$ bloon attachment add bl-a1b2 ./large-document.pdf
Attached large-document.pdf to bl-a1b2 (stored in ~/.local/share/bloon/files/, 2.3MB)

$ bloon attachment add bl-a1b2 ./duplicate.png
Attached duplicate.png to bl-a1b2 (deduplicated, already stored)
```

### JSON Output

```bash
$ bloon attachments bl-a1b2 --json
[
  {
    "hash": "a1b2c3d4e5f6...",
    "original_name": "receipt.pdf",
    "label": null,
    "size": 245678,
    "mime_type": "application/pdf",
    "storage": "database",
    "status": "ok",
    "added_at": "2026-01-19T15:30:00"
  },
  {
    "hash": "f7g8h9i0j1k2...",
    "original_name": "screenshot.png",
    "label": "Error state",
    "size": 1048576,
    "mime_type": "image/png",
    "storage": "external",
    "status": "ok",
    "added_at": "2026-01-19T15:31:00"
  }
]
```

**Status field values:**
- `ok` - Attachment is accessible
- `missing` - External file is missing from disk (deleted outside bloon)

### Missing External File Behavior

When an external file is deleted outside of bloon:

1. **Listing (`bloon attachments`):** Shows `status: missing` in JSON, displays warning in human output
2. **Export (`bloon export-attachment`):** Fails with clear error: "attachment file missing from disk; expected: <path>"
3. **Show (`bloon show`):** Displays attachment with "(missing)" indicator
4. **GC (`bloon gc --attachments`):** Removes orphaned DB rows even if external file already deleted; reports it

Use `bloon verify --attachments` to check all external files exist. This is useful after syncing DB to a new machine.

### Integration with `bloon show`

```bash
$ bloon show bl-a1b2
ID:       bl-a1b2
Title:    Fix login bug
Project:  myproject
Status:   open
...

Attachments (2):
  [a1b2c3d4] receipt.pdf (245KB, database)
  [f7g8h9i0] screenshot.png "Error state" (1.0MB, external)

Refs:
  [linear] PROJ-123
```

**JSON output (`bloon show --json`)** includes attachments inline:

```json
{
  "id": "bl-a1b2",
  "title": "Fix login bug",
  "project": "myproject",
  "status": "open",
  "attachments": [
    {
      "hash": "a1b2c3d4...",
      "original_name": "receipt.pdf",
      "label": null,
      "size": 245678,
      "mime_type": "application/pdf",
      "storage": "database",
      "compression": "zstd",
      "status": "ok"
    }
  ],
  "refs": [...]
}
```

This enables AI agents to see attachments when querying task details.

### Migration (Schema v6)

```python
# Migration to v6: add attachments tables
if current_version < 6:
    # Create attachments table with CHECK constraints
    conn.execute("""
        CREATE TABLE IF NOT EXISTS attachments (
            hash TEXT PRIMARY KEY,
            content BLOB,
            external_path TEXT,
            size INTEGER NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            CHECK (
                (content IS NOT NULL AND external_path IS NULL)
                OR
                (content IS NULL AND external_path IS NOT NULL)
            ),
            CHECK (size >= 0),
            CHECK (external_path IS NULL OR (
                length(external_path) = 64 AND
                external_path NOT LIKE '%/%' AND
                external_path NOT LIKE '%\%'
            ))
        )
    """)

    # Create task_attachments junction table
    # Note: original_name and mime_type are per-instance, not per-hash
    conn.execute("""
        CREATE TABLE IF NOT EXISTS task_attachments (
            task_id TEXT NOT NULL,
            hash TEXT NOT NULL,
            label TEXT,
            original_name TEXT,
            mime_type TEXT,
            added_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (task_id, hash),
            FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
            FOREIGN KEY (hash) REFERENCES attachments(hash)
        )
    """)

    # Create indexes
    conn.execute("CREATE INDEX IF NOT EXISTS idx_task_attachments_task ON task_attachments(task_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_task_attachments_hash ON task_attachments(hash)")

    # Create files directory relative to database location
    files_dir = db_path.parent / "files"
    files_dir.mkdir(parents=True, exist_ok=True)

    conn.execute("UPDATE schema_version SET version = 6")
```

### Migration (Schema v19)

Schema v19 adds inline compression metadata to attachment BLOB storage:

```sql
ALTER TABLE attachments
ADD COLUMN compression TEXT NOT NULL DEFAULT 'none';
```

Fresh databases include:

```sql
compression TEXT NOT NULL DEFAULT 'none',
CHECK (compression IN ('none', 'zstd')),
CHECK (compression = 'none' OR content IS NOT NULL)
```

`compression='none'` preserves compatibility for old rows and direct inserts
that omit the column. `compression='zstd'` is only valid for inline `content`
rows; external file attachments are not migrated or recompressed.
SQLite cannot add the new `CHECK` constraints with `ALTER TABLE`, so v19
migrated databases rely on application write paths for marker validity; fresh
databases enforce the constraints at the table level.

Existing inline rows are migrated explicitly, not automatically during startup:

```bash
bloon attachment migrate-compress
```

The command walks rows where `compression='none'`, `content IS NOT NULL`, and
`size >= 256`, compresses stored content with zstd level 3, and leaves the hash
and `size` as the original uncompressed values. It is idempotent and safe to
re-run. After compressing at least one row, it runs `VACUUM` so SQLite releases
freed pages and the database file shrinks on disk.

### Garbage Collection

Orphan detection query:

```sql
SELECT a.hash, a.external_path
FROM attachments a
LEFT JOIN task_attachments ta ON ta.hash = a.hash
WHERE ta.hash IS NULL;
```

GC safety rules:
1. Only delete attachments with zero task_attachments references
2. Validate external_path is hash-only before deleting (no directory traversal)
3. If external file is already missing, still remove DB row and report it
4. Verify file resolves under files_dir before deletion

### Task Deletion Behavior

When a task is deleted (`bloon delete`):
- `task_attachments` rows are removed via ON DELETE CASCADE
- Attachment blobs are **retained** until GC runs
- This is intentional: allows "undo" scenarios and prevents accidental data loss

### Test Plan

#### Unit Tests

```python
# test_attachments.py

def test_attach_small_file_stored_in_db():
    """Files under 512KB should be stored in the content BLOB."""
    # Create 100KB test file
    # Attach to task
    # Verify content is in DB, external_path is NULL

def test_attach_large_file_stored_externally():
    """Files >= 512KB should be stored in files/ directory."""
    # Create 1MB test file
    # Attach to task
    # Verify content is NULL, external_path points to files/<hash>
    # Verify file exists on disk

def test_attach_deduplication():
    """Same file attached to multiple tasks should be stored once."""
    # Attach file to task A
    # Attach same file to task B
    # Verify only one row in attachments table
    # Verify two rows in task_attachments

def test_detach_keeps_blob_if_used_elsewhere():
    """Detaching should not delete blob if other tasks use it."""
    # Attach file to tasks A and B
    # Detach from task A
    # Verify blob still exists (used by B)

def test_detach_last_reference_keeps_blob():
    """Detaching last reference should keep blob until gc."""
    # Attach file to task A only
    # Detach from task A
    # Verify blob still exists (orphaned)
    # Run gc
    # Verify blob deleted

def test_gc_removes_orphaned_blobs():
    """Garbage collection should remove unreferenced attachments."""
    # Create orphaned attachment (no task_attachments rows)
    # Run gc --attachments
    # Verify attachment row deleted
    # Verify external file deleted (if applicable)

def test_export_attachment():
    """Should export attachment to specified path."""
    # Attach file
    # Export to temp directory
    # Verify exported file matches original

def test_hash_prefix_lookup():
    """Should find attachment by hash prefix."""
    # Attach file with known hash
    # Look up by first 8 characters
    # Verify correct attachment returned
```

#### Integration Tests

```python
def test_attach_via_cli():
    """End-to-end test of attach command."""
    result = runner.invoke(cli, ["attach", "bl-test", str(test_file)])
    assert result.exit_code == 0
    assert "Attached" in result.output

def test_attachments_list_via_cli():
    """End-to-end test of attachments list command."""
    # Attach file first
    result = runner.invoke(cli, ["attachments", "bl-test", "--json"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert len(data) == 1

def test_show_includes_attachments():
    """bloon show should display attachments section."""
    # Attach file
    result = runner.invoke(cli, ["show", "bl-test"])
    assert "Attachments" in result.output
```

### Validation Checklist

Before releasing attachments feature:

- [ ] Small file (< 512KB) stored in DB BLOB
- [ ] Large file (>= 512KB) stored in files/ directory
- [ ] Files directory created relative to DB location
- [ ] Duplicate file deduplicated (same hash)
- [ ] Detach removes task_attachments row but keeps blob
- [ ] GC removes orphaned blobs and external files
- [ ] GC handles already-deleted external files gracefully
- [ ] Export recreates original file correctly
- [ ] Export --force overwrites existing files
- [ ] JSON output includes all attachment metadata
- [ ] `bloon show` displays attachments section
- [ ] `bloon show --json` includes attachments inline
- [ ] Hash prefix lookup works (minimum 4 chars)
- [ ] Ambiguous hash prefix returns clear error
- [ ] MIME type detection works for common types
- [ ] --type flag overrides MIME detection
- [ ] --move flag deletes source after attach
- [ ] --stdin flag reads from stdin
- [ ] Migration from v5 to v6 succeeds on existing DB
- [ ] Files directory created if missing
- [ ] Proper error on non-existent file
- [ ] Proper error on non-existent task
- [ ] Missing external file shows status: missing
- [ ] bloon verify --attachments detects missing files
- [ ] Task updated_at updated when attachments change
- [ ] Atomic external writes (temp file + rename)
- [ ] Rename race handling (delete temp if dest exists)
- [ ] Streaming hash computation (no full file in RAM)
- [ ] Re-attach same file updates label (upsert behavior)
- [ ] Export requires --task or explicit filename when multiple names exist
- [ ] external_path CHECK enforces length=64

### Backup Considerations

**DB-only backup limitation:** If you back up only the database file without the `files/` directory, external attachments will be missing. The database will show `status: missing` for those attachments.

**Recommended backup:** Back up the entire database directory (including `files/` subdirectory) to preserve all attachments.

**Future consideration:** A `bloon export --bundle` command could create a self-contained archive of database plus all external files.

---

## Work Alignment

Work alignment helps AI agents and users stay focused on declared tasks across sessions. It solves three problems:

1. **Transience** - Conversations end, context is lost, progress vanishes
2. **Drift** - Work diverges from the intended task without awareness
3. **Cold start** - New sessions begin with no knowledge of prior state

### Core Concepts

**Session**: A Claude Code conversation, identified by `session_id`. Sessions have start/end times, link to tasks, and track metrics like context usage and cost.

**Focus**: The current task being worked on, stored per worktree root in the local database. Set by `bloon focus`, cleared by `bloon unfocus` or when the task is completed.

**Checkpoint**: Progress markers logged during a session (e.g., git commits, state changes). Used for crash recovery since sessions may end abruptly on context exhaustion.

**Interrupted session**: A session that never received an end event, likely due to context exhaustion. Detected at next session start and surfaced for recovery.

### Data Model

```sql
CREATE TABLE sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL UNIQUE,    -- Claude Code session UUID
    task_id TEXT,                        -- Linked bloon task (nullable)
    started_at DATETIME NOT NULL,
    ended_at DATETIME,                   -- NULL if interrupted/active
    transcript_path TEXT,                -- Path to conversation transcript
    model TEXT,                          -- Model used (claude-sonnet-4-20250514, etc.)
    context_used_pct REAL,               -- Last known context usage (0-100)
    cost REAL,                           -- Session cost in USD
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE SET NULL
);

CREATE INDEX idx_sessions_task ON sessions(task_id);
CREATE INDEX idx_sessions_started ON sessions(started_at);
```

### State Files

| File | Location | Purpose |
|------|----------|---------|
| Local `focus` table | Per-worktree | Contains the focused task ID |
| User state focus cache | Per-worktree | Derived task ID and sanitized title for shell hooks |

The focus row is set by `bloon focus <task>` and cleared by `bloon unfocus` or completion. Session start reads the database; hot-path hooks read the derived cache under the user's state directory.

### Work Queue

The work queue solves a critical gap: **bloon models tasks but not work plans**. Without a persistent queue, AI agents cannot maintain alignment across context compaction.

**The problem:**
- After context compaction, we lose which tasks to work on and in what order
- No distinction between "planned work" and "discovered during work"
- No "step 2 of 4" progress tracking

**Core concepts:**

| Concept | Purpose |
|---------|---------|
| **Queue** | Ordered list of tasks to accomplish (persists across sessions) |
| **Position** | Order in queue (1, 2, 3...) |
| **Category** | `planned` (intentional) vs `discovered` (found during work) |

**Queue vs Focus:**
- `bloon focus` sets the active task (transient)
- `bloon queue` shows the ordered work plan (persistent)
- `bloon queue next` completes current, auto-focuses next item

#### Queue Data Model

```sql
CREATE TABLE work_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL UNIQUE,     -- One entry per task
    position INTEGER NOT NULL,         -- Order in queue (1, 2, 3...)
    added_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    added_from_session TEXT,           -- Which session added it
    category TEXT DEFAULT 'planned',   -- 'planned' or 'discovered'
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE INDEX idx_work_queue_position ON work_queue(position);
```

#### Queue CLI Commands

```bash
# View queue
bloon queue                          # Show current work queue
bloon queue --json                   # Machine-readable

# Manage queue
bloon queue add <task> [--at N]      # Add at end or position N
bloon queue add <task> --discovered  # Mark as discovered (not planned)
bloon queue remove <task>            # Remove (doesn't close task)
bloon queue next                     # Complete current, focus next
bloon queue clear                    # Clear queue (tasks remain open)

# Reorder
bloon queue move <task> --to N       # Move task to position N
bloon queue swap <task1> <task2>     # Swap positions
```

#### Queue Hook Integration

SessionStart hook outputs queue state:

```
Work Queue (3 items):
  → #1 bl-112 [in_progress] Fix artifact watcher
    #2 bl-114 [blocked by #1] Subtask progress
    #3 bl-115 [pending] Checkpoint command

Discovered this session (not in queue):
  - bl-117: Document phase convention
  - bl-118: Stop hook for artifacts

Resume: Run 'bloon queue' to see full queue, or 'bloon focus bl-112' to continue.
```

#### Queue Workflow Example

```bash
# Start session, see queue
bloon queue
# Queue (3 items):
#   → #1 bl-112 [in_progress]
#     #2 bl-114 [blocked]
#     #3 bl-115 [pending]

# Work on bl-112...
# Discover new issue during work
bloon add bloon "Fix edge case X"
# Created bl-123

# Add to queue as discovered (not planned)
bloon queue add bl-123 --discovered
# Added bl-123 to backlog (discovered)

# Finish bl-112
bloon queue next
# Completed bl-112, focused bl-114

# Context compacts...
# New session starts...
# SessionStart hook outputs queue!
```

### CLI Commands

```bash
# Focus management
bloon focus <task>              # Set current worktree's local database focus
bloon unfocus                   # Clear current task focus

# Session tracking
bloon session start [task] --session-id <id>  # Start tracking (called by hook)
bloon session end <session-id>                # End session (called by hook)
bloon session update <id> --context-pct N     # Update metrics (called by statusline)
bloon session check                           # Check for interrupted sessions
bloon session list [task]                     # List sessions, optionally for a task
```

### Claude Code Hooks

Hooks integrate bloon with the Claude Code lifecycle. Install via `bloon hooks install`.

| Hook | Event | Purpose |
|------|-------|---------|
| `bloon-session-start.sh` | SessionStart | Start session, report interrupted sessions from the same worktree, inject context |
| `bloon-session-end.sh` | SessionEnd | End session (best effort, may not fire on crash) |
| `bloon-checkpoint.sh` | PostToolUse (Bash) | Log checkpoints on git commits and bloon commands |
| `bloon-statusline.sh` | (statusLine config) | Display task, context %, duration, cost |
| `bloon-frontmatter-inject.sh` | PostToolUse (Write) | Add session metadata to .md/.txt files in /tmp |
| `bloon-artifact-watch.sh` | (launchd daemon) | Scan /tmp for files and attach to tasks |

**Checkpoint strategy**: Since SessionEnd may not fire on context exhaustion, the checkpoint hook logs progress incrementally. This allows recovery context to be reconstructed from checkpoints.

**No prompt hook**: An earlier `bloon-prompt-detect.sh` (UserPromptSubmit) set focus
whenever a task ID appeared in a prompt. Background-agent notifications, negations and
file paths all triggered it, so it misattributed work across sessions and projects, and
it was retired (bl-662). `bloon hooks install` removes a handler that still names it.

### Status Line

The status line displays work alignment state:

```
[bl-75] Session tracking system | 45% | 32min | $0.15
```

Context usage is color-coded:
- **Green** (< 70%): Normal operation
- **Yellow** (70-85%): Consider checkpointing more frequently
- **Red** (85-90%): Warning, prepare for potential exhaustion
- **Blinking red** (> 90%): Imminent context exhaustion

### Interrupted Session Recovery

When a session starts, the hook checks for interrupted sessions that started in the
same worktree root (each session records the root it started in). It reports them but
never adopts one: the interrupted session's task does not become the focus, the new
session is not linked to it, and nothing is logged on it. Only the worktree's stored
focus links a new session to a task.

```
⚠️ INTERRUPTED SESSION DETECTED

A previous session crashed (likely context exhaustion).

Previous Session: 00000000-0000-4000-8000-000000000001...
Task: bl-75 - Session tracking system
Started: 2026-01-31T10:00:00
Last known context usage: 92%

Done when: All hooks working, status line showing

Recent checkpoints:
  - [Checkpoint] Git commit: fix hook JSON format
  - [Checkpoint] Git commit: add focus inference

RECOMMENDED ACTIONS:
1. Review the transcript
2. Check git log for recent commits
3. Continue work on bl-75
```

### Alignment Checking

The `bloon pulse` command provides on-demand alignment analysis:

```bash
bloon pulse              # Check current focus
bloon pulse bl-75        # Check specific task
bloon pulse --json       # Machine-readable output
```

Output:
```
Task: bl-75 - Session tracking system
Focus time: 45m
Alignment: 🟢 on_track

Signals:
  ✓ Task is currently focused
  ✓ Last checkpoint: 12 min ago
  ✓ Task mentioned 8x in last 1 day(s)
```

**Alignment signals** (heuristics-based, no LLM required):
1. **Focus** - Is this task currently focused?
2. **Checkpoints** - When was the last work_log entry?
3. **Mentions** - How often is task ID mentioned in recent conversation-history activity?

**Alignment states:**
- 🟢 `on_track` - 2+ positive signals, no negatives
- 🟡 `uncertain` - Mixed signals
- 🔴 `drifting` - 2+ negative signals

**Conversation-history integration**: Pulse queries a conversation-history search tool for prior sessions:
```bash
conversation-history search "bl-75" --project . --days 1 --json
conversation-history activity --project . --days 1 --json
```

The `transcriptId` in the conversation-history tool maps directly to bloon's `session_id`.

### Task Provenance

Tasks track which session created them via `created_in_session`:

```sql
ALTER TABLE tasks ADD COLUMN created_in_session TEXT;
```

This enables "time travel" - from any task, trace back to the conversation that spawned it via the conversation-history search tool.

Set automatically from `$CLAUDE_SESSION_ID` environment variable on task creation
paths that create work on behalf of an AI session.

### Artifact Collection

The artifact watcher automatically attaches files from `/tmp` to bloon tasks.

**Detection methods** (in priority order):
1. **Task ID from filename** - `bl-75-report.md` → attaches to `bl-75`
2. **Session ID from filename** - `report-00000000-0000-0000-0000-000000000000.md` → lookup linked task
3. **Session ID from frontmatter** - Parse YAML frontmatter for `session_id`, lookup linked task

**Supported files:** `.md`, `.txt` in `/tmp` and subdirectories (depth 3)

**Installation:** Runs as a launchd daemon, installed via `bloon hooks install --global`

**Frontmatter injection hook:** The `bloon-frontmatter-inject.sh` hook (PostToolUse on Write) automatically adds YAML frontmatter to `.md`/`.txt` files written to `/tmp`:

```yaml
---
session_id: 00000000-0000-0000-0000-000000000000
date: 2026-02-01
---
```

### Multi-Phase Task Convention

For complex features requiring multiple phases, use subtasks with "Phase N:" prefixes. This pattern enables:
- Clear progress tracking across context compactions
- Review/approval gates between phases
- Independent focus on each phase

**Convention:**
```bash
# Create parent task
bloon add PROJECT "Implement feature X" --tags epic

# Create phase subtasks
bloon add PROJECT "Phase 1: Research and design" --parent bl-PARENT
bloon add PROJECT "Phase 2: Core implementation" --parent bl-PARENT
bloon add PROJECT "Phase 3: Tests and validation" --parent bl-PARENT
bloon add PROJECT "Phase 4: Documentation" --parent bl-PARENT
```

**Workflow with phases:**
```
bloon subtasks bl-PARENT              # See all phases and progress
bloon focus bl-PHASE1                 # Focus on current phase
# ... work on phase ...
bloon done bl-PHASE1 --note "Research complete, design approved"
bloon focus bl-PHASE2                 # Move to next phase
```

**Progress tracking:** Parent tasks show completion percentage:
```
bloon show bl-PARENT
# Progress: 2/4 (50%)
#   [x] Phase 1: Research and design
#   [x] Phase 2: Core implementation
#   [ ] Phase 3: Tests and validation
#   [ ] Phase 4: Documentation
```

**When to use phases:**
- Tasks estimated at 4+ hours of AI work
- Work requiring external review between steps
- Features with distinct stages (design → implement → test)
- Work that may span multiple sessions

**Phases vs simple subtasks:**
- Use phases for sequential work with dependencies
- Use simple subtasks for parallel or independent items
- Phases imply order; subtasks don't

### Future: Advanced Alignment

Planned but not yet implemented:

- **LLM-based pulse** (`bloon pulse --llm`): Richer analysis using LLM to compare activity against `done_when` criteria
- **Drift detection**: Proactive notices when conversation diverges from focused task
- **Nudges**: Gentle prompts when drift is detected

---

## Roadmap

### v1.0 - Core ✅

- [x] Project scaffolding
- [x] Database layer (SQLite, migrations)
- [x] Config loader (YAML)
- [x] ID generation (prefix-XXXX)
- [x] Core commands: add, list, ready, show, edit, done, delete
- [x] Subtasks (parent_id)
- [x] Dependencies (blocked_by)
- [x] References (task_refs table)
- [x] Search command
- [x] JSON output mode
- [x] Owner field

### v1.1 - Attachments ✅

- [x] Attachments schema (v6 migration)
- [x] `bloon attachment add` command (with --move, --stdin, --type flags)
- [x] `bloon attachment list` command (with --all, --short flags)
- [x] `bloon attachment remove` command (with ambiguous prefix error handling)
- [x] `bloon attachment export` command (with --force flag)
- [ ] `bloon gc --attachments` garbage collection
- [ ] `bloon verify --attachments` integrity check
- [x] Integration with `bloon show` and `bloon show --json`
- [x] Skill update for natural language attach

### v1.2 - Work Alignment

- [x] Sessions schema and CLI (`bloon session` command group)
- [x] Focus management (`bloon focus`, `bloon unfocus`)
- [x] Time tracking (`bloon time`)
- [x] Claude Code hooks (SessionStart, SessionEnd, PostToolUse; UserPromptSubmit since retired)
- [x] Status line script with context usage display
- [x] Interrupted session detection and recovery context
- [x] Task ID normalization in prompt detection (retired with the prompt hook)
- [x] Hook installer (`bloon hooks install`)
- [x] `bloon pulse` alignment check command (Contextify integration)
- [x] Artifact collection (filename-based detection, frontmatter injection)
- [x] Task provenance (`created_in_session` field)
- [ ] Work queue schema and CLI (`bloon queue` command group)
- [ ] Queue hook integration (SessionStart outputs queue)
- [ ] LLM-based alignment analysis (`bloon pulse --llm`)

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
- Works with Valt row-level sync across machines (see docs/cloud-sync.md)

### Why single owner, not "joint"?

Tasks have one responsible person. "Joint" is about the nature of a decision (affects both people), not shared responsibility. Use tags for coordination:

```bash
bloon add admin "Insurance plan decision" --owner alex --tags joint,decision
```

### Why subtasks as tasks with parent_id?

- Everything is queryable the same way
- No special subtask table or logic
- Parent can be any task, enabling flexible hierarchies
- `bloon ready` naturally shows leaf tasks

### Why refs are opaque strings?

Bloon doesn't validate or fetch refs. It just stores them. This keeps bloon simple and decoupled from external systems. The ref format `type:value` is a convention, not enforced.

### Why hybrid attachment storage?

Attachments use a hybrid approach: small files (< 512KB) in SQLite BLOBs, larger files in a managed directory. Inline BLOBs at or above 256 bytes are compressed with zstd level 3 before storage.

**Why not all in DB?**
- Large files bloat the database
- Whole-file sync (the pre-Valt Dropbox model) re-synced the entire DB on any change
- SQLite BLOB performance degrades with many large files

**Why not all external?**
- Small files benefit from atomic transactions with task data
- Single-file backup/sync for most common attachments (screenshots, small docs)
- No risk of orphaned files for typical use

**Why content-addressed (hash-based)?**
- Automatic deduplication across tasks
- Immutable storage (same hash = same content)
- Simple garbage collection (delete if no references)

The 512KB threshold balances these tradeoffs for typical personal use.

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
