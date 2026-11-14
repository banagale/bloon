---
title: Bloon CLI Improvements
type: backlog
created: 2026-01-17
status: draft
source: AI session observations during an example project migration
---

> **Historical document.** It records design intent at the time it was written. Commands it names that are not in `bloon --help` (`export`, `export-attachment`, `import-inbox`, `import-todos`, `migrate-config`) were planned and never shipped; use `bloon --help` and the README for the current CLI.

# Bloon CLI Improvement Ideas

Observations from real-world usage during an example project's TODOS.md → Bloon migration.

## Priority 0: Task Hygiene (AI-First Design)

Bloon is primarily operated by AI CLIs. Every task should have validation criteria ("definition of done"). This is foundational for AI agents to know when work is complete.

### 0.1 Done-when field

**Problem:** Tasks lack explicit success criteria. AI agents complete work but can't verify it meets requirements.

**Proposed:**

```bash
# Add with validation criteria
bloon add project "Fix login bug" --done-when "Login works on Safari, no console errors"

# View shows validation
bloon show bl-xxxx
# ...
# Done when: Login works on Safari, no console errors

# Edit to add later
bloon edit bl-xxxx --done-when "Tests pass"
```

**Schema change:** Add `done_when` TEXT column to tasks table.

**Soft enforcement (default):**
```bash
bloon add project "Fix bug"
# ⚠ Task bl-xxxx created without validation criteria.
# Add with: bloon edit bl-xxxx --done-when "..."
```

**Strict mode (opt-in via config):**
```yaml
# ~/.config/bloon/config.yaml
enforcement:
  require_done_when: true  # Error if --done-when not provided
```

**JSON schema for bulk operations:**
```json
{
  "title": "Fix bug",
  "priority": 1,
  "done_when": "Tests pass, no console errors"
}
```

### 0.2 Audit command

**Problem:** No way to find tasks with poor hygiene (missing validation, stale, etc.).

**Proposed:**

```bash
bloon audit -p project
# Task Hygiene Audit: project
#
# Missing validation (done_when):
#   bl-a1b2: Fix login bug
#   bl-c3d4: Add feature X
#
# Stale (no update in 30 days):
#   bl-e5f6: Research Y (created 2025-12-01)
#
# Summary: 3 issues found

bloon audit -p project --json  # For CI integration
bloon audit -p project --fix   # Interactive fix mode
```

**Exit codes:**
- 0: No issues
- 1: Issues found (for CI gating)

### 0.3 AI session metadata

**Problem:** When AI creates tasks, there's no record of which session/context created them.

**Interim workaround (hook-based):**

A SessionStart hook injects the session ID into conversation context. Install via:

```bash
/path/to/your/hooks/setup-session-hook.sh
```

Once installed, AI sessions can include session ID in task notes:

```bash
bloon add project "Task" --note "Source: session <session-id>"
```

This works today without any Bloon CLI changes. See [GitHub Issue #1990](https://github.com/anthropics/claude-code/issues/1990) for background.

**Proposed native support:**

```bash
# Auto-capture from environment
bloon add project "Task"
# Stores: created_by_session=$CLAUDE_SESSION_ID or $CONTEXTIFY_TRANSCRIPT_ID

# Explicit annotation
bloon add project "Task" --source "migration from TODOS.md"

# Query by source
bloon list -p project --created-by session:abc123
```

---

## Priority 1: AI Integration Gaps

These improvements would significantly improve AI agent efficiency.

### 1.1 Quiet/ID-only output mode

**Problem:** No way to get just task IDs for scripting/piping.

**Current behavior:**
```bash
bloon search "keyword" -p project
# Returns formatted table, hard to parse
```

**Proposed:**
```bash
bloon search "keyword" -p project -q
# Returns: bl-a1b2 bl-c3d4 bl-e5f6

bloon search "keyword" -p project --ids-only
# Same as -q
```

**Use case:** Enables patterns like:
```bash
bloon search "COMPLETED" -p project -q | xargs -I {} bloon done {}
```

### 1.2 Bulk operations

**Problem:** No efficient way to operate on multiple tasks. AI sessions frequently need to add/complete many tasks at once.

**Proposed commands:**

```bash
# Bulk add from JSON (stdin or file)
echo '[{"title": "Task 1", "priority": 1}, {"title": "Task 2"}]' | bloon bulk-add project
bloon bulk-add project --file tasks.json

# Bulk add from YAML
bloon bulk-add project --file tasks.yaml

# Mark multiple tasks done
bloon done bl-a1b2 bl-c3d4 bl-e5f6 --note "Batch completion"

# Bulk edit by filter
bloon edit --filter "tags:v1.1" --add-tag shipped

# Delete by filter
bloon delete --filter "status:done,project:test" --force

# Archive all done tasks
bloon archive --all-done -p project
```

**JSON format for bulk add:**
```json
[
  {"title": "#TASK-1: Description", "priority": 1, "tags": ["feature"]},
  {"title": "#TASK-2: Another task", "priority": 2, "due": "+7d"}
]
```

**Use case:** AI agents creating multiple tasks from analysis:
```bash
cat <<EOF | bloon bulk-add bloon
[
  {"title": "#QUIET-MODE: Add -q flag", "priority": 1, "tags": ["ai-integration"]},
  {"title": "#BULK-ADD: Bulk add from JSON", "priority": 1, "tags": ["ai-integration"]}
]
EOF
```

### 1.3 Import from TODOS.md format

**Problem:** `import-todos` is planned but not implemented.

**Proposed:**
```bash
bloon import-todos path/to/TODOS.md -p project [--dry-run]
```

**Parser should handle:**
- `- [ ] #ID: Description` format
- Priority extraction from context (P0, P1, etc.)
- Tag extraction from `--tags` or inline markers
- Parent/child relationships from indentation

### 1.4 Export to markdown

**Problem:** No way to generate readable task lists from Bloon.

**Proposed:**
```bash
bloon export -p project --format markdown > TASKS.md
bloon export -p project --format json > tasks.json
bloon export -p project --format csv > tasks.csv
```

---

## Priority 2: UX Polish

### 2.1 Flag consistency

**Problem:** `--tag` doesn't exist, only `--tags`.

```bash
bloon add "Task" --tag feature    # Error: No such option: --tag
bloon add "Task" --tags feature   # Works
```

**Fix:** Add `--tag` as alias for `--tags`.

### 2.2 Dry-run for destructive operations

**Problem:** No way to preview destructive operations.

**Proposed:**
```bash
bloon done bl-xxxx --dry-run
# Would mark bl-xxxx as done: "Task title"

bloon delete bl-xxxx --dry-run
# Would delete bl-xxxx: "Task title"
```

### 2.3 Task hierarchy visualization

**Problem:** `bloon list` doesn't show parent/child relationships.

**Proposed:**
```bash
bloon tree -p project
# example-app (58 tasks)
# ├── bl-911c: Reduce AI Thinking Messages (1 subtask)
# │   └── bl-964f: #THINKING-FILTER (done)
# ├── bl-83ca: #TAB-PERSIST (P0)
# └── ...
```

### 2.4 Statistics command

**Problem:** No quick way to see project health.

**Proposed:**
```bash
bloon stats -p project
# Project: example-app
# Total: 58 tasks
# By status: 56 open, 2 in_progress, 0 done
# By priority: 1 P0, 15 P1, 30 P2, 12 P3
# Blocked: 2 tasks
# Created this week: 3
# Completed this week: 7
```

---

## Priority 3: Advanced Features

### 3.1 Task templates

**Problem:** Repetitive task creation with similar structures.

**Proposed:**
```bash
bloon template create "bug-report" --fields "component,severity,steps"
bloon add project --template bug-report
# Prompts for: component, severity, steps
```

### 3.2 Due date relative queries

**Problem:** Can't easily find overdue or upcoming tasks.

**Proposed:**
```bash
bloon list --overdue
bloon list --due-within 7d
bloon list --due-today
```

### 3.3 Task links/dependencies

**Problem:** `blocked_by` only supports task IDs, not URLs or external refs.

**Current:** `bloon block bl-xxxx --by bl-yyyy`

**Proposed:** Allow blocking by external references:
```bash
bloon block bl-xxxx --by "PR #123"
bloon block bl-xxxx --by "waiting-for-review"
```

### 3.4 Watch mode

**Problem:** No way to monitor task changes.

**Proposed:**
```bash
bloon watch -p project
# Live updates when tasks change
# Useful for dashboard displays
```

---

## Priority 4: Integration

### 4.1 Git hooks integration

**Proposed:**
```bash
bloon hooks install
# Adds pre-commit hook that checks for task references in commit messages
# Adds post-commit hook that can auto-update task status
```

### 4.2 Linear/GitHub sync

**Problem:** Manual reference management is tedious.

**Proposed:**
```bash
bloon sync linear -p orchestrator
# Creates bloon tasks from Linear issues
# Updates refs bidirectionally

bloon sync github -p example-app --repo example/example-app
# Syncs with GitHub issues
```

---

## Implementation Notes

### For AI skill authors

All improvements below are now documented in the `/bloon` SKILL.md. The skill covers all 82 commands/subcommands.

### Implementation Status

| Feature | Status | Notes |
|---------|--------|-------|
| `--done-when` field | **Implemented** | Schema column, CLI flag on add/edit, decompose uses it |
| `audit` command | **Implemented** | `bloon audit -p PROJECT [--json]` |
| `--tag` alias | **Implemented** | On add and edit; on edit a bare `--tags`/`--tag` is add-only (see `docs/edit-safety.md`) |
| `-q` / `--ids-only` flag | **Implemented** | On list, ready, blocked, search |
| `bulk-add` | **Implemented** | `bloon bulk-add` from stdin JSON |
| `bulk done` | **Implemented** | `bloon done bl-1 bl-2 bl-3` (variadic) |
| `--dry-run` | **Implemented** | On done, delete, decompose, bootstrap |
| `import-todos` | Superseded | `bloon bootstrap --scan` scans project docs |
| `export` (markdown/csv) | **Implemented** | `bloon list --format md/csv/json` |
| `stats` command | **Implemented** | `bloon stats [-p PROJECT] [--json]` |
| `tree` command | **Implemented** | `bloon tree` / `bloon roadmap` |
| Session metadata | **Implemented** | `created_in_session` field, hooks auto-capture |
| Linear sync | **Implemented** | `bloon sync`, `bloon shadow`, external_pm module |
| Task templates | Not implemented | |
| Due date queries | **Partially** | `--due-within` exists, no `--overdue` or `--due-today` |
| Task links | **Implemented** | `bloon link`/`unlink` with blocks/duplicates/relates-to/spawned-from |
| Watch mode | Not implemented | |
| Git hooks | **Implemented** | `bloon hooks install [--global]` |
