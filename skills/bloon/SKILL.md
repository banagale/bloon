---
name: bloon
description: Cross-project task management via Bloon CLI. Use when user asks about tasks, TODOs, work items, priorities, attachments, shadow tickets, linking to Linear/GitHub, or wants to read or open a task in the terminal or a browser. Triggers include "what should I work on", "add a task", "mark done", "attach file to issue", "link to PROJ-XXX", "open bl-XXX", "show me that issue", "read that ticket", "browse my tasks", "bloon".
---

# Bloon Task Management

Bloon is a CLI-first task manager for cross-project work. Tasks are stored in a local SQLite database with support for priorities, tags, subtasks, blocking, and external references.

## Citing tickets to people

In messages, reports, and questions, accompany every ticket ID with a few words
about its topic, unless it was the subject of the immediately preceding exchange.
A bare list of IDs is never enough. Use `bloon label pd-1 pd-2` to look up
titles together, then shorten them carefully if useful. The command prints the
canonical ID and full title; `--json` provides structured results.

## Session Workflow

### Session start (/start skill)

The `/start` skill runs a decision tree at session start that automatically selects a task:

1. **Queue** (authoritative): If a work queue is set (`bloon queue list`), the next unblocked item is selected
2. **Focus** (fallback): If no queue, the currently focused task from `bloon status --json` is validated and resumed
3. **Suggest** (discovery): If no queue and no focus, `bloon suggest` presents ranked candidates for the user to pick

The selected task gets full context loaded (`bloon context --json`) and its `done_when` criteria are turned into TaskCreate items automatically.

### Mid-session task switching (/bloon-resume)

Use `/bloon-resume bl-XXX` (requires a task ID) to switch to a specific task during a session. It warns if the task isn't the queue's next item or is blocked, but proceeds regardless.

Generic "resume" or "pick up where I left off" without an ID triggers /start, not /bloon-resume.

### Task completion auto-advance (bloon CLI behavior)

When a task is completed via `bloon done`, the CLI's focus transition behavior depends on the task's
hierarchy depth:

**Leaf execution steps (depth 2+, e.g., subtask of a subtask):**
Auto-advance silently. The CLI sets focus to the next queue item or same-parent sibling automatically.
No user interaction needed. These are mechanical steps within a larger work unit.

**Substantial subissues (depth 1, direct child of a top-level task):**
The CLI outputs a candidate but does NOT auto-set focus. Present the candidate to the user:
> "bl-125 (Implement auth flow) is next. Want me to switch focus?"

If the user confirms, run `bloon focus bl-125`. If they want something else, run `bloon suggest`
and let them pick.

**Top-level tasks (depth 0, no parent):**
The CLI clears focus entirely. This is a moment of reflection. Do NOT silently move to the next thing.
Instead:
1. Run `bloon suggest --json` to get ranked candidates
2. Present the top candidate with reasoning, plus 2-3 alternatives
3. Wait for the user to pick, then `bloon focus <selected>`

The reasoning should explain WHY the top pick makes sense: "bl-200 is next in queue and is P1 priority"
or "bl-180 has a due date approaching" -- not just list tasks.

### When to use the queue

- Starting a work block with 3-5 ordered tasks
- Multi-session work that needs to survive context exhaustion
- Breaking down an epic: `bloon queue add --from-subtasks bl-XXX`

## Lifecycle Escort: From Idea to Implementation

Users never run bloon commands directly. The AI operates bloon on their behalf. When a user expresses an idea, the AI escorts it through the task lifecycle to completion.

When the user asks to brief and decompose an existing task, use `/ready pd-12` to enrich it in place. Use bare `/ready` for the conversation or `/ready PROJ-123` for a tracker issue. With `/ready ... and /execute`, hand the verified task to `/execute` in the same turn.

### The definition gate

The lifecycle has one required human decision: approving the success criteria (done_when). Everything before it is AI-driven research. Everything after it is AI-driven execution. The AI's job is to reach that gate as fast as possible, present clear criteria, and then execute autonomously.

```
INTERACTIVE                              AUTONOMOUS
Human: idea --> AI: research --> AI: propose criteria --> [Human approves] --> AI: plan units (decompose), queue, execute, done
```

### How to escort

**When the user expresses a vague idea** ("search is too slow", "we need dark mode", "auth is broken"):

1. Create the task: `bloon add "<idea>" -p <project> --priority <inferred>`
2. Research autonomously: read relevant code, check related tasks, explore the problem. Do NOT ask the user what to investigate - figure it out.
3. Come back with proposed done_when criteria. Present them clearly:
   > "Based on my research, here's what I think done looks like:
   > - FTS5 index covers tags column
   > - Search under 100ms for 500+ results
   > - Existing tests pass with new index
   >
   > Want me to adjust anything?"
4. On approval (or after adjustments): set done_when, then decompose with coach-then-apply (`bloon decompose <id>`, write a unit plan, `--units @plan.json --execute`; see "Decomposing tasks"), queue subtasks, focus on the first ready one, begin executing. No further input needed.

**When the user has a clear feature request** ("add --limit to list"):

1. Create the task. This is clear enough to propose criteria immediately - skip research.
2. Propose done_when: "Done when --limit N truncates output on list/ready/blocked, with tests. Sound right?"
3. On approval: implement directly (simple tasks need no subtasks; `--per-item` suits a few step-shaped items).

**When the user provides a plan document or spec:**

1. Create parent task with done_when extracted directly from the document.
2. Quick confirmation: "Extracted these criteria from your plan: [list]. Planning work units now."
3. Attach the document `--primary`, decompose with coach-then-apply (slice from its Implementation Plan), queue, execute.

**When /start surfaces a captured or research-phase task:**

1. Don't just list it - recognize it needs escorting.
2. Check the phase: `bloon show <task> --json` and look at the `phase` field.
3. If captured: "This is just a title. Let me research it and propose criteria."
4. If research: "This has context but no success criteria. Let me propose what done looks like."
5. Proceed with the escort from that point.

### What NOT to do

- Do NOT ask the user "what should the done_when be?" - that's the AI's job to propose
- Do NOT leave captured tasks as-is and move on - escort them forward
- Do NOT skip the approval gate for complex tasks - the human must confirm criteria
- Do NOT require the user to run CLI commands - the AI handles all bloon operations

### Full execution: /execute skill

For complex multi-phase work (3+ done_when items), use the `/execute` skill after the definition gate. It plans work units with coach-then-apply, routes each by its kind, and delegates each to a specialized agent (research, design, implementation, audit). The bloon task tree is the state machine - no separate state files.

Use `/execute` when the task benefits from the full agent pipeline. For simple tasks, just implement directly.

## Enrichment for /execute consumption

Bloon task description, substantive comments, and text-like attachments are automatically loaded into every subagent's context when `/execute` dispatches work (see `/execute` SKILL.md Step 2b-5b). You do NOT need to write starter prompts that tell the next agent to "read the attachments before starting" — that workaround is obsolete.

### Enrichment priority (strongest to weakest)

1. **Description** — the single most durable spec surface. Survives compaction, always loaded, always first. Use for intent, constraints, non-obvious assumptions.
2. **Comments ≥100 chars** — supplemental design context. Loaded newest-first, capped at 5. Good for decisions made after filing, review findings carried forward, rationale notes.
3. **Text attachments** — longer-form spec/briefing documents. Loaded last within the effective `/execute` aggregate budget (baseline 12KB, elevated to 32KB when the task has a `--label primary` attachment or two or more text attachments — see "Effective budget" below). Use `--label primary` on the canonical attachment if the task has more than one (primary sorts first; otherwise attachments sort newest-first by `added_at`).

### What gets loaded

- Task description (always, if non-empty)
- Comments with body ≥100 chars, newest 5
- Text attachments (`.md`, `.txt`, `.json`, `.yaml`, `.toml`, `.py`, `.ts`, `.tsx`, `.sh`, etc.)
- Effective budget is chosen dynamically by `bloon attachment recommend-budget`:
  - **Baseline 12KB** when the task has at most one text-like attachment and no primary label.
  - **Elevated 32KB** when the task has a single `--label primary` attachment OR two or more text-like attachments.
  - `project-config.yaml`'s `task.execute.context_budget` (positive int) is an explicit override that wins over the dynamic policy.
  - `bloon attachment dump`'s own CLI default stays at the conservative 12KB. Only `/execute` invokes the look-ahead helper; ad-hoc dumps use the small default unless `--budget` is passed explicitly.

### What does NOT get loaded

- Binary attachments (PDFs, images, archives) — surfaced in the manifest, not read as text
- Attachments over the aggregate budget — surfaced in the manifest with a `(truncated at budget)` marker and byte count
- Comments <100 chars — treated as progress notes, not spec
- Refs — still pointers only; the target file is not auto-fetched. Promote to an attachment if the content matters.

### Best practices for enrichment

- Put durable intent/constraints in the DESCRIPTION, not the bullet list
- Put supplemental design context in COMMENTS (≥100 chars each)
- Use ATTACHMENTS for spec/briefing documents that don't fit inline
- Mark the canonical attachment with `bloon attachment add TASK FILE --primary`. The `--primary` flag enforces single-primary semantics: it atomically demotes any existing primary-labeled attachments on the same task (clears their label) before linking the new file as primary. Use it both for the first canonical attachment and for every supersession — this avoids the failure mode where stale primary content loads first into a subagent's `/execute` context (the `ab-370` scenario where a 12KB budget hit the older spec before reaching the authoritative one).
- `bloon attachment add --label primary` is accepted as a legacy equivalent and routes through the same atomic helper, but `--primary` is preferred because it makes supersession intent explicit at the call site.
- The `bloon attachment dump <task-id>` CLI produces the exact document `/execute` injects; run it to preview what the next subagent will see

## Epic Intent Recognition

When a user signals that tasks are growing beyond a single work item, recognize the intent and offer concrete structural options. This is a special case of the lifecycle escort.

### Trigger signals

**Scope overwhelm:**
- "this is too big", "this got too large", "this is more than one task"

**Grouping:**
- "group these", "these belong together", "these are related", "these go together"

**Structure declaration:**
- "umbrella issue", "umbrella task", "make this an epic", "this should be an epic"
- "parent task for these", "these should all be under X"

**Decomposition:**
- "break this down", "split this up", "this needs subtasks"

### Structured response

Do not just acknowledge the signal - respond with specific structural options:

**Option A: Create a new parent (tasks exist but lack an organizer)**

> "These look like they belong under an umbrella. I can create a parent and reparent them:
> - New parent: 'X'
> - Children: bl-NNN, bl-NNN, bl-NNN
>
> Should I set this up?"

```bash
bloon add "X" -p <project> --priority <inferred>
bloon edit bl-NNN --parent bl-NEW   # repeat for each child
```

**Option B: Decompose a single large task into subtasks**

> "bl-NNN sounds like an epic. I can break it into work units:
> - <proposed unit 1> (items 1-4)
> - <proposed unit 2> (items 5-7, after unit 1)
>
> Want me to create these under bl-NNN?"

```bash
bloon decompose bl-NNN --json                              # coaching packet
bloon decompose bl-NNN --units @/tmp/bl-NNN-plan.json --execute
bloon queue add --from-subtasks bl-NNN
```

**Option C: Reparent tasks under an existing task**

> "I can make bl-AAA, bl-BBB, and bl-CCC subtasks of bl-NNN (which already exists).
> That gives you progress rollup on bl-NNN. Sound right?"

```bash
bloon edit bl-AAA --parent bl-NNN   # repeat for each
```

### Rules

- Always offer a concrete structural option - never just say "yes, they could be grouped"
- Show the proposed outcome (name the parent, list the children) before executing
- Wait for confirmation before reparenting or creating structure
- After creating structure, set focus on the parent for progress tracking

## Workflow Guide

This is the standard cycle for working with bloon. Follow this order:

| When you need to... | Do this |
|---------------------|---------|
| **Orient** (start of session) | `/start` runs the decision tree automatically |
| **Triage** (clean up backlog) | `bloon ready` to see what's actionable, `/triage` for bulk cleanup |
| **Pick work** | `bloon suggest` ranks candidates; `bloon queue set` to lock in a sequence |
| **Decompose** | `bloon decompose bl-XXX` (coaching packet), `--units @plan.json` (validate), `--units @plan.json --execute` (create); `--refresh` after definition changes |
| **Focus** | `bloon focus bl-XXX`, only when the user asks for it (see Focus Is Explicit) |
| **Track progress** | `bloon checkpoint bl-XXX "status update"` during work |
| **Complete** | `bloon done bl-XXX --note "what happened"` (auto-advances focus) |
| **Re-sequence** (plans changed) | `bloon queue set ...` to reorder, or `bloon queue clear` + `bloon suggest` |
| **Switch focus** (interrupted) | `bloon checkpoint` on current task, then `bloon focus bl-XXX` for the new one |
| **Unblock** | `bloon unblock bl-XXX --from bl-YYY` or `/triage` to review blocked items |
| **Edit/clarify** | `bloon edit bl-XXX --priority 1 --add-tag ...` or `bloon comment bl-XXX "context"` |
| **Review** | `bloon status` for dashboard, `bloon audit` for quality checks |

**Decision tree (canonical for agents):**
- If the user explicitly asks to re-plan, explore alternatives, or switch tasks, follow their lead.
- If **queue is set** -> follow queue. Don't suggest alternatives.
- Else if **focus exists** -> operate on focused task. Don't suggest alternatives.
- Else -> `bloon suggest`, then optionally `bloon queue set` to lock in a sequence.

When a queue exists, `bloon done` advances within the queue. Otherwise, focus advances per Task completion behavior.

## Trigger Phrases

- "what should I work on?"
- "show my tasks"
- "add a task for..."
- "mark that as done"
- "what's blocking..."
- "bloon ready"
- "check my P0s"
- "attach [file] to the task/issue"
- "add screenshot to bl-xxxx"
- "link to linear" / "connect to PROJ-XXX"
- "make this a shadow of..."
- "shadow ticket for [external issue]"
- "open bl-xxx" / "open that issue" / "show me that ticket in a browser"
- "let me read that" / "what's in bl-xxx"
- "let me click around the issues" / "browse my tasks"

## Preconditions

1) Verify Bloon is installed:

```bash
command -v bloon || echo "BLOON_NOT_INSTALLED"
```

If not installed:
> Bloon CLI not found.
>
> Install: `pip install bloon` or `uv pip install bloon`
>
> Project: <bloon-repo>

2) Verify project is configured:

```bash
bloon list -p PROJECT_NAME --count 2>/dev/null || echo "PROJECT_NOT_CONFIGURED"
```

If project not found, check:
```bash
# Check global config
cat ~/.config/bloon/config.yaml

# Or check if current repo has project-config.yaml (auto-discovered)
cat project-config.yaml 2>/dev/null | grep -A2 "^repo:"
```

3) (Recommended) Install bloon hooks for automatic session tracking:

```bash
bloon hooks status   # Check installation
bloon hooks install  # Install globally (default)
bloon hooks install --project  # Install to current project only
```

This enables:
- Automatic session tracking on startup/resume
- Interrupted session reporting for the same worktree
- Context-aware status line

**Note:** Hooks run from source (no files are copied). Installation is idempotent and safe to run multiple times. Settings are backed up automatically before modification.

## Session Tracking & Focus

Bloon tracks which task you're working on across sessions. Focus is set
explicitly; naming a task in a prompt does not set it (see Focus Is Explicit).

**Check current focus:**
```bash
bloon focus          # Show current task
bloon status --json | jq -r '.current_focus // empty'  # Focused task ID
```

**Clear focus:**
```bash
bloon unfocus
```

**Session commands:**
```bash
bloon session list           # List recent sessions
bloon session list bl-75     # Sessions for a specific task
```

**Interrupted session recovery:**
On session start, if an interrupted session is detected, the hooks will output context about the previous session. Follow the recommended actions to resume work.

**Task completion behavior (hierarchy-aware):**

Bloon's focus transition after `bloon done` depends on the completed task's hierarchy depth:

1. **Leaf execution steps (depth 2+)**: Auto-advance silently to next queue item or same-parent sibling. No user interaction needed. These are mechanical steps.

2. **Substantial subissues (depth 1)**: The CLI outputs a candidate but does NOT auto-set focus. Present it to the user:
   - "bl-125 (Implement auth flow) is next. Want me to switch focus?"
   - If confirmed, run `bloon focus bl-125`. If they want something else, run `bloon suggest`.

3. **Top-level tasks (depth 0)**: Focus always clears. This is a moment of reflection:
   1. When you believe the task is done, ask the user: "I think bl-XXX is done, shall I close it?"
   2. On confirmation, run the **completion checklist** (see below), then `bloon done bl-XXX --note "..."`
   3. Run `bloon suggest --json` to get ranked candidates
   4. Present the top candidate with reasoning (why it makes sense next), plus 2-3 alternatives
   5. Wait for the user to pick one, then `bloon focus <selected>`

**Task completion checklist (run before `bloon done`):**

Before closing any task, verify and capture:

1. **Check done_when criteria:** Review each item. Were they all met? If any were descoped, note which and why.
2. **Summarize what was accomplished:** Write a concrete note, not just "done." Include what changed, key decisions made, and where artifacts live (commits, files, docs).
3. **Note follow-up work:** If the task spawned new tasks or revealed future work, ensure those are captured as bloon tasks before closing.
4. **Include session ID:** Add `Source: session ${CLAUDE_SESSION_ID}` for conversation-history search traceability.

The `--note` should combine these into a concise summary:
```bash
bloon done bl-XXX --note "Implemented X and Y. Descoped Z (moved to bl-NNN). Commits: abc123, def456. Source: session ${CLAUDE_SESSION_ID}"
```

**Suggest command:**
```bash
bloon suggest                  # Top 5 candidates for current project
bloon suggest --global         # Across all projects (mutually exclusive with -p)
bloon suggest --limit 3        # Top 3 candidates
bloon suggest --json           # JSON output for parsing
```

Candidates are ranked: queue items first (shown in "Your work queue" section), then ready tasks by priority. Each includes a reason. When no queue is set, a tip suggests `bloon queue set` with top candidates.

## Worktree Support

Bloon is worktree-aware for multi-worktree development workflows.

**View worktree status:**
```bash
bloon worktrees                    # Show all worktrees with focused tasks
bloon worktrees --json             # JSON output
```

Example output:
```
Worktrees:
  wb1      bl-107  4h stale
  wb2      bl-99   active
  primary  -       no focus
```

**Worktree-aware ready queue:**
By default, `bloon ready` excludes tasks focused in other worktrees. This prevents accidentally working on the same task in multiple worktrees.

```bash
bloon ready                         # Auto-detects project, excludes tasks focused elsewhere
bloon ready --all-worktrees         # Include tasks focused in other worktrees
```

**Focus is per-worktree:**
Each worktree maintains its own focus. When you run `bloon focus bl-99` in worktree wb2, it only affects wb2's focus.

## IN-PROGRESS DISCIPLINE (required)

When you begin active work on a task -- not just discussing it, but actually
implementing, researching, or otherwise driving it forward -- you MUST set it
in_progress:

    bloon edit <task-id> --status in_progress

**When to set in_progress:**
- Immediately after `bloon focus <id>` when starting a work session
- After `bloon queue next` when you pick up the returned task
- Before spawning any agent or tool to work on the task

**Why this matters:**
- `in_progress` is stored in the local SQLite DB and synced across machines by Valt (`bloon cloud`) at command boundaries
- Other worktrees and agents can see which tasks are actively claimed
- Without this, two agents can pick up the same task from the queue
- `started_at` timestamp is auto-recorded on first transition

**Re-opening a task:**
If a task goes back to `open` (via `bloon reopen`), the `started_at`
timestamp is preserved (records first start, not current start).
Setting it `in_progress` again does NOT update `started_at`.

## Focus Is Explicit

Do not set focus on your own. Run `bloon focus <id>` only when the user asks for
it, or when a skill step that the user invoked (such as `/start` or
`/bloon-resume`) does it. In particular:

- Mentioning a task ID, in a prompt or in your own text, is not a reason to focus it.
- `bloon comment`, `bloon edit`, `bloon attach`, `bloon done` and `bloon context`
  take the task ID as an argument. Do not focus a task first to run them, and
  do not save and restore focus around them.
- Creating a task or shadow does not focus it.
- To show you are working on a task, set it `in_progress` (below).

## Quick Reference

**List available projects:**
```bash
bloon project list    # canonical form
bloon projects        # alias (also works)
```

**Project path management:**
```bash
bloon project set-path PROJECT /path/to/directory   # Set filesystem path
bloon project detect-path PROJECT        # Auto-detect from common locations
bloon project detect-path PROJECT --set  # Detect and set automatically
bloon project rename OLD_NAME NEW_NAME   # Rename project and migrate task IDs
bloon project rename OLD NEW --prefix xx # Rename with custom prefix
```

**Changing a project's prefix (task numbers stay the same):**
```bash
bloon project rename alpha beta --prefix be --reserve-alias     # al-12 -> be-12; al-12 keeps working
bloon project rename alpha alpha --prefix be --reserve-alias    # prefix-only change
bloon project rename alpha beta --prefix be --no-reserve-alias  # frees 'al'; old ids stop resolving
bloon project rename alpha beta --prefix be --reserve-alias --rewrite-text  # also fix ids in text
bloon project reserve-alias beta    # apply a past --no-reserve-alias rename after the fact
```
- A project with tasks must be given `--reserve-alias` or `--no-reserve-alias` when its prefix
  changes; without one the rename is refused, nothing changes, and the message (a structured
  error under `--json`) gives the task count. Use `--reserve-alias` for any project already in
  use: git history, transcripts and docs keep the old ids forever. A project with no tasks
  renames without a flag and reserves nothing.
- **Old-id lookups:** with `--reserve-alias`, any command given an old id (show, edit, comment,
  done, link, attach, context, focus) acts on the new id and prints a stderr note such as
  `al-12 redirected to be-12 (renamed: prefix al- is now be-)`. `--json` output carries the
  resolved id (and `show --json` adds `redirected_from`). Move aliases print `(moved)`.
- **Reserved prefixes:** the old prefix stays reserved. `project add`, `add --prefix` and
  renaming another project to it are refused, naming the project that held it.
- `--rewrite-text` rewrites old ids in descriptions, done_when and comments (every project) and
  reports the count. Attachment contents are never rewritten.
- Every rename is recorded (old prefix, new prefix, highest task number); `project
  reserve-alias` uses that record, and refuses if another project has taken the prefix since.

**Add a task:**
```bash
bloon add "Task title" --priority 1                # project auto-detected from cwd
bloon add "Task title" -p projectname --priority 1 # explicit project
bloon add "Task title" --priority p1               # also valid
bloon add "Task title" --priority high             # also valid
```

**Priority formats (all equivalent):**
- `0`, `p0`, `P0`, `urgent` → P0 (highest)
- `1`, `p1`, `P1`, `high` → P1
- `2`, `p2`, `P2`, `medium`, `normal` → P2
- `3`, `p3`, `P3`, `low`, `lowest` → P3

**Command aliases:**
- `bloon projects` → `bloon project list`
- `bloon tasks` → `bloon list`
- `bloon ls` → `bloon list`
- `bloon comments` → `bloon comment` (defaults to listing)
- `bloon note` / `bloon notes` → `bloon comment`
- `bloon roadmap` → `bloon tree` (with refs shown by default)
- `bloon open` / `web` / `browse` / `preview` → `bloon view`
- `bloon cat` → `bloon read`
- `bloon undo` → `bloon revert`; `bloon changes` → `bloon history`
- `bloon serve` has no alias: starting a server is an explicit act

**Complete example with project, priority, and note:**
```bash
bloon add "Fix login button alignment" -p orchestrator --priority p1 --description "Noticed during QA review"
```

## Reading a Task: read / view / serve

`bloon show` is a terminal dump for machines. When a **human** wants to read a task,
these are the surfaces. All three are read-only by construction (`mode=ro` plus
`PRAGMA query_only=ON`), so none of them can touch the shared database.

```bash
bloon read bl-152              # rich terminal render: comments, criteria, primary attachment
bloon read bl-152 --markdown   # the whole task as one document, pipeable
bloon view bl-152              # self-contained HTML file, opened in the browser
bloon view bl-152 --no-open    # write it, print the path
bloon view bl-152 --link       # print a markdown link (see below)
bloon serve                    # foreground server on 127.0.0.1, Ctrl-C to stop
```

**Targets are spoken, not just typed.** `latest`, `focus`, `parent`/`umbrella`, and
`root` all resolve, so "open the one we just made" is `bloon view latest` and "open its
umbrella" is `bloon view umbrella`. Do not make the user look up an ID you can resolve.

**Which surface to reach for:**

| The user says | Run |
|---|---|
| "show me bl-152", "what's in that ticket" | `bloon read bl-152` |
| "open it", "open that in a browser", "let me look at it" | `bloon view bl-152` |
| "I want to click around", "let me browse the issues" | `bloon serve`, then tell them the URL |
| you need the whole task as context in your own reply | `bloon read bl-152 --markdown` |

**`bloon serve` is foreground and must be started by the user.** It holds the terminal
until Ctrl-C. Never background it, never leave one running after a task, and never write
a wrapper that detaches it. If a live server would help, say so and let the user start
it. `bloon view` needs no server at all and is the default answer.

### Always link the task IDs you mention

When a reply names a task, make it clickable rather than leaving the reader to retype an
ID. `bloon view <id> --link` prints a markdown link whose destination is guaranteed to
resolve:

```bash
$ bloon view bl-152 --link
[bl-152](file:///path/to/state/bloon/view/bl-152.html)
```

Paste that verbatim into your reply. The flag renders the artifact first, so the link
resolves when clicked. Never hand-assemble the URL or guess the path: a link to a file
that was never written is worse than a plain ID.

It emits a file, not a server URL, even when a server is running. `bloon serve` is
foreground and stops when its terminal does, so a served link is live but outlives
nothing, and the link you are writing gets clicked later. `--link --served` opts into the
live URL explicitly when you want it.

Markdown link syntax is the right output here, verified rather than assumed: Claude Code
renders `[bl-152](file:///…)` as a real OSC 8 terminal hyperlink, and cmd-click opens the
page. Do not downgrade it to a bare URL on the theory that the label will not survive.

**A `file:` link is a snapshot, and says so.** Clicked hours later from a scrolled-back
transcript it shows the task as it was when written, not as it is. The page handles this
itself: past 15 minutes old it opens with a banner giving its age and the refresh
command, so a reader with scripting enabled is not silently misled. It cannot regenerate
itself, because a `file:` page has no way to run a command. If the user wants a link that
is current at the moment they click it, `bloon serve` plus `--link --served` is that, at
the cost of dying with the server.

Use it when the task is the subject of what you are saying: the task you just created,
finished, or focused; a blocker you are reporting; the two or three tasks in a short
list. Do not link every ID in a twenty-row table, and do not re-link the same task in
every paragraph. One `--link` call per task, reused.

### Reachability, so you can say what is true

Inside a page, the parent, children, and directly-linked tasks are navigable, and bare
task IDs appearing in comment bodies become links. The boundary differs by surface, and
it is worth knowing before you promise a user they can click around:

- **`bloon view`** materializes the task plus its parent, children, and linked tasks,
  capped at 64 pages. Anything beyond that renders as inert grey text rather than a
  broken link. The ancestor chain above the immediate parent is deliberately not
  written, so clicking "up" repeatedly stops at the parent. `bloon view root` still
  resolves and renders the topmost ancestor directly.
- **`bloon serve`** has no boundary: every task is a URL, plus an index and search.

### What it cannot do

The viewer **cannot edit anything**. No inline field editing, no status changes, no
commenting, no creating. Mutations stay on the CLI (`bloon edit`, `bloon comment`,
`bloon done`). This is not a missing feature to work around: the reading surface is
read-only by construction so it never mutates the database and never enqueues a Valt
sync push. All writes go through the CLI, which owns cross-machine sync (see
`docs/cloud-sync.md`).

Artifacts land in `~/.local/state/bloon/view/` at mode 0600 because a page carries a
whole task brief. They are regenerable, so `bloon view --cleanup` drops anything older
than 14 days and `--cleanup --older-than 0` drops all of them.

## Core Commands

### View ready tasks

```bash
bloon ready                         # Auto-detects project from cwd
bloon ready -p PROJECT              # Explicit project
bloon ready --global                # All projects
bloon ready --json                  # JSON output for parsing
bloon ready --all-worktrees         # Include tasks focused in other worktrees
```

By default, `bloon ready` auto-detects the project from cwd and excludes tasks focused in other worktrees. Use `--global` for all projects, `--all-worktrees` to include tasks focused elsewhere.

### List by priority

```bash
bloon list                          # Auto-detects project from cwd
bloon list --global                 # All projects
bloon list -p PROJECT --priority 0  # P0 - critical
bloon list -p PROJECT --priority 1  # P1 - high
bloon list -p PROJECT --all         # Include done/archived
bloon list --has-attachments        # Only tasks with attachments
bloon list --ref-type pr            # Tasks with PR refs
bloon list --no-ref-type branch     # Tasks WITHOUT branch refs
```

### Sorting

Default sort is `newest` (most recently created first).

```bash
bloon list --sort newest           # Most recently created first (default)
bloon list --sort created:desc     # Same as newest
bloon list --sort due              # By due date (soonest first, nulls last)
bloon list --sort priority:desc    # Lowest priority first (P3 -> P0)
bloon list --sort status           # By workflow: open -> in_progress -> done
bloon list --sort title            # Alphabetical
```

**Sort aliases:** `newest` (created:desc), `oldest` (created:asc), `recent` (updated:desc)

### Add a task

```bash
bloon add "Task title" --priority 1 --tags feature,urgent    # project from cwd
bloon add "Task title" -p PROJECT --priority 1               # explicit project
```

**Flag reference:**
- `-p/--project` - Project name (auto-detected from cwd if omitted)
- `--priority 0-3` - Priority level (0=critical, 3=low)
- `--tags tag1,tag2` (or `--tag`) - Comma-separated tags for the new task
- `--due 2026-01-20` - Due date (ISO format or relative: +7d, tomorrow)
- `--parent bl-xxxx` - Parent task ID for subtasks
- `--description "Details"` - Task description

### Session attribution (conversation-history search integration)

When creating tasks, include the session ID for future context retrieval:

```bash
bloon add "Task title" --priority 1 --description "Source: session ${CLAUDE_SESSION_ID}"
```

This enables:
- Finding the conversation where a task was created via `conversation-history search`
- Understanding original context when working on a task later
- Auditing which sessions created which tasks

**Note:** `${CLAUDE_SESSION_ID}` is automatically substituted by Claude Code with the current session ID.

### Complete a task

```bash
# Single task
bloon done bl-xxxx --note "Merged in PR #123"

# Multiple tasks in one call — the shared --note applies to all of them.
# Use this when one atomic commit or one batched impl-agent call closes
# a contiguous run of acceptance-criterion subtasks.
bloon done bl-a bl-b bl-c --note "Batch: Artifact: /tmp/bl-a-impl-report.json. Commit: abc123"
```

### Search tasks

```bash
bloon search "keyword"              # Auto-detects project from cwd
bloon search "keyword" --global     # Search all projects
bloon search "keyword" -p PROJECT   # Explicit project
bloon search --has-attachments      # All tasks with attachments
bloon search "keyword" --has-attachments  # Search + filter by attachments

# Option-looking queries: search treats unknown options as query text.
bloon search "--primary" -p PROJECT     # Searches for the literal text "--primary"
bloon search --primary -p PROJECT       # Same — bare option-looking tokens are accepted
bloon search --primary --label          # Two tokens coalesce into "--primary --label"
bloon search -p PROJECT -- "--primary"  # Canonical Click-safe form still works
# Note: a typo of a real option (e.g. `--jsom` for `--json`) will be searched
# for as text rather than erroring. Use the `--` form when you want to be sure
# Click is not interpreting your query.
```

### Show task details

```bash
bloon show bl-xxxx              # Task details with comment preview
bloon show bl-xxxx --full       # Full comment bodies (not truncated)
bloon show bl-xxxx --json       # JSON output (always includes full comments)
```

### Edit a task

```bash
bloon edit bl-xxxx --priority 0 --add-tag urgent
bloon edit bl-xxxx --add-tag release-1.2,triaged   # add tags (comma list or repeat)
bloon edit bl-xxxx --rm-tag stale                  # remove tags
bloon edit bl-xxxx --replace-tags cli,ux           # rare: overwrite the whole tag set
bloon edit bl-xxxx --description "Updated context"
bloon edit bl-xxxx --parent bl-yyyy    # Make subtask of bl-yyyy
bloon edit bl-xxxx --parent ""         # Remove parent (make top-level)
bloon move bl-xxxx otherproject        # Move to different project (ID changes)
```

**Tags: use `--add-tag` / `--rm-tag`.** They change only the tags you name.
`--replace-tags` is the explicit overwrite. A bare `--tags X` is add-only: if
it would drop a tag the task already has, bloon refuses (exit 1), names the
tags it would lose, and prints the `--add-tag` and `--replace-tags` commands to
run instead. Pick the one you meant; do not retry with `--replace-tags` unless
you really mean to delete the other tags.

**Every edit prints a diff.** Each changed field gets a `field: before -> after`
line (long description/done_when values are truncated); unchanged fields are
not shown. `--json` adds a `changes` array of `{field, before, after}`. Read it:
if a line shows a value disappearing that you meant to keep, undo it at once.

```text
Updated bl-xxxx
  tags: cli, ux -> cli, ux, release-1.2  (+release-1.2)
```

### History and revert

```bash
bloon history bl-xxxx                     # every recorded field change, newest first
bloon history bl-xxxx --field done-when --full
bloon revert bl-xxxx --field tags         # restore tags from before the latest change
bloon revert bl-xxxx --field done_when --event 418   # undo a specific history event
```

`--description`, `--done-when`, `--title`, `--parent`, `--owner` and the other
value flags replace their field; that is their job. They are safe because every
change made through bloon (edit, revert, `decompose --define`, done, block, ...)
is recorded with its before and after value. `revert` writes the old value
back through the normal edit path, so it syncs and prints a diff, and reverting
twice redoes. It refuses (unless `--force`) when the field changed after the
event, e.g. through sync. History is **per machine**: it holds edits made on
this machine, not edits that arrived from another machine through cloud sync.

### Keeping descriptions current (description vs comments)

Session start reads the task with `bloon read --markdown` and loads any primary brief. Comments may be lost during context compaction. This has a critical implication:

**When the intent or approach of a task fundamentally changes, update the description, not just add a comment.**

Comments are appropriate for incremental progress notes, checkpoints, and context that supplements the description. But if the core understanding of what a task is about has shifted, the description must reflect that, because the next session (or a new agent) will read the description to understand the task and may never see buried comments.

**Update the description when:**
- The task's goal or scope has changed ("build regex classifier" becomes "build AI-driven classifier")
- The approach was rejected and a new one chosen
- Key constraints or requirements were discovered that redefine the work
- The original description is now misleading about what needs to happen

**Use comments when:**
- Logging progress checkpoints ("completed phase 1, starting phase 2")
- Adding supplementary context that doesn't change the core intent
- Recording decisions that inform but don't redefine the task
- Noting blockers or dependencies discovered during work

**Example:**
```bash
# Task was "Build regex-based file classifier"
# User explicitly redirected to AI-driven approach

# WRONG: comment gets lost in compaction
bloon comment bl-xxx "User wants AI classification, not regex scripts"

# RIGHT: description survives across sessions
bloon edit bl-xxx --description "Build AI-driven file classifier that reads each document individually and makes classification decisions using LLM. Do NOT use regex/heuristic scripts. Each file should be reviewed for domain, type, owner, and proper filename."
```

### Task hierarchy (roadmap/tree)

Display tasks in a hierarchical tree with status icons and external references.

```bash
bloon roadmap                          # Show all open tasks as tree (with refs)
bloon roadmap -p PROJECT               # Filter to one project
bloon roadmap --from bl-75             # Show subtree starting at bl-75
bloon roadmap --depth 1                # Show only top-level tasks
bloon roadmap --no-refs                # Hide external references
bloon roadmap --json                   # JSON output for scripting
bloon tree                             # Same as roadmap (alias)
bloon tree --no-refs                   # Tree without external references
```

**Status icons:**
- `V` done (green)
- `>` in progress (cyan)
- `x` blocked (red)
- `o` open (dim)

**Example output:**
```
project
├── x bl-98 Phase 6: Smart Assistance
│   ├── o bl-99 Design: Drift pattern detection
│   └── o bl-101 Implement accountability modes
├── o bl-180 Implement roadmap command (PROJ-1234/#7890)
└── V bl-45 File attachments
```

Refs display in compact format: `(PROJ-XXX/#PR)` - Linear ID and PR number.

### Blocking/dependencies

```bash
bloon block bl-xxxx --by bl-yyyy       # Block by another task
bloon block bl-xxxx --by "PR review"   # Block by external dependency
bloon unblock bl-xxxx --from bl-yyyy   # Remove blocker
bloon blocked                              # Auto-detects project from cwd
bloon blocked --global                     # All projects
bloon blocked -p PROJECT                   # Explicit project
```

**IMPORTANT: Use the `blocked_by` field correctly**

AI agents often write blocker information incorrectly in notes/status text instead of using the `blocked_by` field. This breaks dependency tracking.

**Incorrect (don't do this):**
```bash
# This stores the blocker as text, not as a trackable dependency
bloon comment pd-10 "BLOCKED - waiting for pd-9"
bloon edit bl-a1b2 --add-tag blocked --description "Can't proceed until API is ready"
```

**Correct (do this):**
```bash
# This creates a proper dependency that Bloon can track
bloon block pd-10 --by pd-9              # pd-10 is blocked by pd-9
bloon block bl-a1b2 --by "API endpoint"  # Block by external dependency

# Then optionally add context in notes
bloon comment pd-10 "Waiting for auth refactor in pd-9 before proceeding"
```

**When to use `blocked_by` vs notes:**
- **Use `blocked_by`** for hard dependencies - task literally cannot start until blocker is resolved
- **Use notes/comments** for soft context - background info, related work, recommendations
- **Use both** when you need trackable blocking + additional context

**Benefits of using `blocked_by` correctly:**
- `bloon blocked` shows all blocked tasks automatically
- `bloon ready` excludes blocked tasks from ready queue
- Dependency chains are visible and trackable
- Unblocking is automatic when blocker task is completed

### References (external links)

```bash
# Add ref with description (helps AI understand without fetching)
bloon ref bl-xxxx --add "url:https://chatgpt.com/c/123|ChatGPT research on auth approaches"
bloon ref bl-xxxx --add "linear:PROJ-123|Parent epic for auth refactor"

# Add ref without description
bloon ref bl-xxxx --add github:owner/repo#45
bloon ref bl-xxxx --add markdown:docs/spec.md

# Remove reference
bloon ref bl-xxxx --rm linear:PROJ-123
```

### Attachments (stored files)

Attachments are files bloon stores directly (unlike refs which are pointers).

```bash
bloon attachment add bl-xxxx ./screenshot.png
bloon attachment add bl-xxxx ./receipt.pdf --label "Q4 expense"
bloon attachment list bl-xxxx              # List attachments for task
bloon attachment list bl-xxxx --json       # JSON output
bloon attachment list --all                # List all attachments
bloon attachment remove bl-xxxx a1b2c3d4   # Remove by hash prefix
bloon attachment export a1b2 ~/Desktop/    # Export to file
bloon attachment show a1b2                 # Output content to stdout
```

**Storage behavior:**
- Files < 512KB: Stored in SQLite database
- Files >= 512KB: Stored in `~/.local/share/bloon/files/`
- Duplicate files are deduplicated by content hash

**Natural language triggers:**
- "attach this file to the task"
- "add screenshot to bl-xxxx"
- "attach receipt.pdf to the issue"

When attaching, the CLI reports where the file was stored:
```
Attached receipt.pdf to bl-a1b2 (stored in database, 128KB)
Attached large-doc.pdf to bl-a1b2 (stored in ~/.local/share/bloon/files/, 2.3MB)
```

**Cleanup orphaned attachments:**
```bash
bloon gc --attachments           # Remove unreferenced files
bloon gc --attachments --dry-run # Preview what would be removed
```

## Workflows

### Periodic task review

During long sessions, the AI should occasionally suggest a quick task review to prevent pile-up. This is a suggestion, not a hard interrupt.

**When to prompt (breakpoints only, never mid-task):**
- After `bloon done` completes, if **3+ tasks** have been completed since the last review.
- At a task switch or "what next?" moment, if **~45-60 minutes** have passed since the last review (when timestamps are available). If elapsed time cannot be measured reliably, rely on the 3+ tasks trigger only.

Suggested prompt: "It's been a bit since we reviewed the backlog. Want a quick triage?"

**If the user agrees, run (current project by default):**
```bash
bloon ready                    # What's actionable?
bloon blocked                  # What's stuck?
```

Then summarize: N ready, M blocked, any overdue items. Suggest re-prioritizing or clearing stale items. Run `bloon audit` only when the session has seen heavy churn (many creates/done/blocks).

**If the user declines:**
- Do not ask again until 3 more tasks are completed or ~60 minutes pass.
- If the user declines twice in the same session, suppress periodic review prompts for the rest of the session unless they explicitly ask for triage.

### Daily standup

```bash
# What's ready to work on? (auto-detects project from cwd)
bloon ready

# What's blocked?
bloon blocked
```

### After completing work

```bash
# Mark task done with context
bloon done bl-xxxx --note "Completed in commit abc123"

# If task spawned follow-up work
bloon add "Follow-up: address edge case" --priority 2 --tags followup
```

### Decomposing tasks

`bloon decompose` is coach-then-apply. bloon gives every `done_when` item a stable ID and
validates your plan; you decide how the items group into work units.

```bash
bloon decompose bl-xxxx --json                      # 1. coaching packet
# 2. write the plan JSON to /tmp/bl-xxxx-plan.json (schema is in the packet)
bloon decompose bl-xxxx --units @/tmp/bl-xxxx-plan.json            # 3. validate + preview
bloon decompose bl-xxxx --units @/tmp/bl-xxxx-plan.json --execute  # 4. create
```

The packet lists the items with their IDs and tags, the primary brief and its Implementation
Plan heading, existing subtasks and which items each owns, the last applied plan, the unit
rules, the kinds, the schema and the exact submit commands. Read the brief before planning.

**Unit rules** (the packet repeats them; follow them):
- **One concern per unit.** Items about the same problem belong together: its new behavior,
  what must be preserved, its manual check, its recon. Two independently fixable problems never
  share a unit, even on the same surface, so a hard or poorly defined one stays visible.
- **Not finer than a deliverable.** A unit is one session's work that a fresh agent can land
  and verify. No unit for a single check, a heading, a constraint or a non-goal.
- **Cover every item exactly once**, copied verbatim: each item ID goes in one unit, or in
  `parent_items` for integration and close-out criteria no unit can satisfy.
- **Wire every real dependency** (`blocked_by`, including issues outside the tree) and order
  units that touch the same files. Slice from the brief's Implementation Plan.
- **Decisions the operator owns are gate units** (`kind: operator`); work waiting on an
  unmade decision is `conditional`. Landed work starts `done` or `in_progress` with `evidence`.
  A unit that needs its own brief is `needs_brief`.

bloon refuses a plan with an uncovered item, an item covered twice, a dependency cycle or
dangling link, a unit without done_when, or a stale item set (the `basis.items_hash` no
longer matches). It warns on fragmented plans, units over 12 items, more than 12 units,
unordered units sharing a file and untagged items. Fix refusals; treat warnings as review
prompts. `--execute` creates the subtasks, wires `blocks` links, adds the closing subtasks once
at the parent (blocked by every unit, skipped when a unit has the same kind) and attaches the
plan as `decompose-plan-vN.json`.

**Re-plan with refresh.** When subtasks exist, run `bloon decompose bl-xxxx --refresh --json`.
Its packet shows each item's owner, new and removed items, and likely rewordings. Keep unit keys
(or set `existing`) so landed work stays on its subtask, then submit with
`--units @plan.json --refresh --execute`. Refresh never deletes manually added subtasks. It
rewrites or deletes an in-progress or done subtask only with `--confirm`; get the operator's
agreement before passing it.

**Gate units** close only with `bloon done <id> --operator`, which only the operator runs.
Prepare what the operator needs, then stop.

**Small, step-shaped tasks** (a few items that are already steps): `bloon decompose bl-xxxx
--per-item --execute` makes one subtask per item, or skip subtasks and implement directly.
A bare `--execute` without `--units` or `--per-item` is refused.

#### When to decompose (the trigger rule)

Run coach-then-apply, or `--refresh` when subtasks exist, whenever:
- a task is **substantively defined**: `done_when` is first set, or the description first
  becomes a real definition;
- a **definition brief is attached**: a primary attachment is added or replaced;
- the **substance changes**: `done_when` items are added, removed or materially reworded, the
  description is materially rewritten, or the primary brief is revised;
- a **decision is recorded** (a gate unit closes): refresh the units it blocked, changing only
  what the decision changes;
- a **comment adds a new, different problem** to a defined task: propose a new unit or a
  separate task, never fold it in silently;
- a **review rewrites or enriches the tree**: re-run the coach so coverage and links are
  re-validated.

bloon prints a one-line nudge for the first three ("Definition changed (...): run `bloon
decompose <id>` ..."), from item hashes, the primary-attachment hash and a description diff
over about 20% of lines. It never decomposes by itself. Act on the nudge before moving on.

**Materiality.** Typo fixes, formatting changes and status-only edits do not count, and bloon
stays quiet on them. For a description edit under the threshold, judge it yourself: does it
change what is built, what is preserved, or how it is proven? If yes, refresh. If a change only
touches items owned by a done unit, the nudge names that unit; update it rather than re-planning
everything.

### Briefing to Execution Pipeline

This is the end-to-end workflow for turning a plan document, technical briefing, or spec into executing bloon tasks. This is the most powerful bloon workflow.

**Step 1: Create the epic from the document**

Read the briefing/plan document and create a parent task with `done_when` extracted from the document's success criteria, deliverables, or requirements:

```bash
bloon add "Implement document ingestion CLI" -p myproject --priority 1 \
  --done-when "- CLI accepts PDF/DOCX/TXT files
- Files classified by domain
- Metadata stored in SQLite
- Full text indexed for search
- Audit command shows history
- Doctor command validates setup"
```

For bulk task creation from structured JSON (when the briefing defines multiple independent tasks):

```bash
# Create JSON with full task definitions including done_when
cat > /tmp/tasks.json << 'EOF'
[
  {"title": "Build auth system", "priority": 1, "done_when": "- JWT tokens work\n- Refresh flow works\n- Tests pass"},
  {"title": "Add search API", "priority": 2, "done_when": "- FTS5 index built\n- REST endpoint works"}
]
EOF
bloon bootstrap --file /tmp/tasks.json --yes
```

**Step 2: Plan work units and apply them**

```bash
bloon decompose bl-100 --json                             # Coaching packet
bloon decompose bl-100 --units @/tmp/bl-100-plan.json     # Validate + preview
bloon decompose bl-100 --units @/tmp/bl-100-plan.json --execute
```

See "Decomposing tasks" above for the unit rules. If the task has no `done_when` yet (captured or research phase), decompose will tell you what phase it's in and what to do next instead of hard-stopping.

**Step 3: Queue and start**

```bash
bloon queue add --from-subtasks bl-100  # Queue all subtasks
# OR set a specific order:
bloon queue set bl-101 bl-103 bl-102    # Custom sequence
bloon focus bl-101                      # Start on first task
```

**Step 4: Execute with auto-advance**

Work on each task. When done:
```bash
bloon done bl-101 --note "Schema migration working"
# Focus auto-advances to next queued task (bl-103)
```

The parent (bl-100) tracks progress automatically. `/bloon-resume` picks up wherever you left off across sessions. `bloon show bl-100` shows subtask completion percentage.

**One-shot version** (AI does it all in sequence):
1. AI reads the briefing document
2. `bloon add` with done_when extracted from the doc
3. `bloon decompose <id> --json`, write the unit plan, `--units @plan.json --execute`
4. `bloon queue add --from-subtasks` to queue them
5. `bloon focus` on first subtask
6. Begin implementation

### Querying by lifecycle phase

Tasks can be filtered by their inferred lifecycle phase:

```bash
bloon list --phase captured       # Just titles, need research
bloon list --phase research       # Have context, need done_when
bloon list --phase defined        # Have done_when, ready to decompose
bloon list --phase decomposed     # Broken into subtasks
bloon list --phase in_progress    # Currently active
```

Phase is computed from task state (not stored). Useful for finding neglected ideas, tasks ready to work on, or tasks that need definition. See `docs/task-lifecycle.md` for the full philosophy.

### Triaging new work

```bash
# Add with appropriate priority
bloon add "Bug: login fails on Safari" --priority 1 --tags bug,auth

# If blocked by something
bloon block bl-NEW --by "waiting for API team"
```

### Bulk operations

**PREFER bulk-add when creating multiple tasks** - it's faster and cleaner than sequential calls.

```bash
# Add multiple tasks at once (preferred)
echo '[
  {"title": "Task 1", "priority": 1, "tags": "tag1,tag2"},
  {"title": "Task 2", "priority": 2, "parent": "bl-xxxx"},
  {"title": "Task 3", "note": "Details here"}
]' | bloon bulk-add -p PROJECT

# Supported fields: title (required), priority, due, defer, owner, tags, parent, note, done_when
```

**Use bulk-add for:**
- Creating umbrella issues with subtasks
- Breaking down epics into multiple tasks
- Migrating from other systems

**Fallback to loops** only for operations that need per-task notes. Most bulk closures should just use multi-ID `bloon done`:

```bash
# Preferred: multi-ID close with a shared note
bloon done bl-a1b2 bl-c3d4 bl-e5f6 --note "Artifact: /tmp/bl-a1b2-impl-report.json. Commit: abc123"

# Loop only when each subtask needs a distinct note
for id in bl-a1b2 bl-c3d4; do
  bloon done $id --note "Specific note for $id"
done
```

## Output Formats

Use `--format` or `--json` for different output formats:

```bash
# Human-readable table (default, auto-detects project from cwd)
bloon list

# Markdown (for documentation, reports)
bloon list --format markdown > tasks.md
bloon list --format md          # alias

# CSV (for spreadsheets, data analysis)
bloon list --format csv > tasks.csv

# JSON for AI/scripting
bloon list --json
bloon list --format json        # equivalent

# Get task IDs for scripting
bloon ready --json | jq -r '.[].id'

# Get P0 count
bloon list --priority 0 --json | jq 'length'

# Find tasks by tag
bloon list --json | jq '[.[] | select(.tags | contains(["linux"]))]'
```

**Note:** `--format` and `--json` are mutually exclusive. Use `--json` for backward compatibility or `--format json` explicitly.

## Error Handling

| Error | Cause | Resolution |
|-------|-------|------------|
| "No such project" | Project not in config | Add to `~/.config/bloon/config.yaml` or `project-config.yaml` |
| "Task not found" | Invalid task ID | Use `bloon search` to find correct ID |
| "Refusing to replace tags on ..." | Bare `--tags` would drop existing tags | Use the `--add-tag` command it prints; `--replace-tags` only to overwrite |
| "No such option: --X" | Missing CLI feature | See "Suggesting Missing Features" below |

### Suggesting Missing Features

When a Bloon command fails due to a missing option that seems like a reasonable feature (common CLI patterns like `--limit`, `--format`, `--verbose`), suggest creating a Bloon task for it:

```bash
# If you tried: bloon list --limit 5
# And got: Error: No such option: --limit
# Suggest:
bloon add "Add --limit option to list command" -p bloon --priority 2 --tags "ux,cli" \
  --description "Common CLI pattern. AI tried to use this option. Session: ${CLAUDE_SESSION_ID}"
```

**When to suggest:**
- The option follows common CLI conventions (--limit, --format, --dry-run, etc.)
- The feature would be genuinely useful
- No existing task covers it: `bloon search "option-name"`

**When NOT to suggest:**
- Typos or user error
- Already exists in backlog
- Niche or one-off needs

### Logging Failed Invocations (bl-53)

**Every failed bloon invocation by the AI should be logged as a comment on bl-53** with context. This accumulates real-world examples of what aliases/options users naturally try.

```bash
# After a failed invocation, add context to bl-53
bloon comment bl-53 "Tried: bloon add 'Task' --priority medium
Error: Invalid value for '--priority': 'medium' is not a valid integer
Context: Natural language priority felt intuitive"
```

This helps prioritize which aliases to implement based on actual usage patterns rather than guessing.

## Project Configuration

Projects can be configured in two ways:

### Option A: Global config (traditional)

Edit `~/.config/bloon/config.yaml`:

```yaml
projects:
  example-app:
    path: /path/to/projects/example-app
    description: macOS SwiftUI HUD
  orchestrator:
    path: /path/to/orchestrator
    description: Consulting project

defaults:
  priority: 2
  owner: username
```

### Option B: Per-repo config (recommended)

Add to your repo's `project-config.yaml`:

```yaml
repo: my-project
description: Brief description

task:
  type: bloon
  default_priority: 1
  onboarding: auto    # auto (default) | true | false
```

When both exist, `project-config.yaml` settings take priority.

### Onboarding mode

Controls whether the AI provides extra workflow guidance after key operations.

**Values:** `auto` (default when absent), `true`, `false`

- `auto`: enabled for newly registered projects. Disabled when the user demonstrates fluency in-session (uses `queue set`, `focus`, `done --note` without prompting, or says "stop explaining" / "be concise").
- `true`: always show hints.
- `false`: never show hints.

**When enabled, append a single "Next:" line after these commands (max one hint per assistant turn, never repeat the same hint consecutively):**

- After `bloon done` -> "Next: run `bloon suggest` or check your queue with `bloon queue list`."
- After `bloon add` -> "Next: use `--parent bl-XXX` for subtasks, or `bloon queue set` to plan a sequence."
- On session start (if no queue and no focus) -> "Tip: `bloon suggest` ranks candidates, or `bloon queue set` to lock in a work sequence."

Respect `task.onboarding: false` in project-config.yaml; do not override it automatically. Only re-enable if the user changes the config or explicitly asks.

## Setting Up a New Project

### Method 1: Add project-config.yaml to repo (preferred)

```yaml
# project-config.yaml
repo: my-new-project
description: Brief description of the project

task:
  type: bloon
```

Then register the path in `~/.config/bloon/config.yaml`:

```yaml
projects:
  my-new-project:
    path: /path/to/projects/my-new-project
```

### Method 2: Config-only (no repo file)

Edit `~/.config/bloon/config.yaml`:

```yaml
projects:
  my-new-project:
    path: /path/to/projects/my-new-project
    description: Brief description of the project
```

### Verify setup

```bash
bloon list -p my-new-project --count
# Should return: 0
```

### Add initial tasks

```bash
bloon add "First task" -p my-new-project --priority 1
```

## Migrating from TODOS.md

When migrating an existing project from markdown-based task tracking:

### Step 1: Analyze existing format

Common patterns in TODOS.md:
```markdown
- [ ] #TASK-ID: Description
- [x] #DONE-TASK: Completed item

**Priority:** P0/P1/P2/P3
```

### Step 2: Identify changes since last sync

If partially migrated, check git history:
```bash
git log --format="%h %ad %s" --date=short --after="YYYY-MM-DD" -- TODOS.md
```

### Step 3: Extract task changes

Look for patterns in diffs:
```bash
git diff COMMIT..HEAD -- TODOS.md | grep -E "^[+-].*#[A-Z]"
```

This shows:
- `+` lines = tasks added or changed
- `-` lines = tasks removed or completed

### Step 4: Reconcile with Bloon

**For completed tasks:**
```bash
bloon search "TASK-ID" -p project
bloon done bl-xxxx --note "Completed per TODOS.md"
```

**For new tasks:**
```bash
bloon add "#TASK-ID: Description" --priority N --tags relevant,tags
```

**For priority changes:**
```bash
bloon edit bl-xxxx --priority N
```

### Step 5: Archive TODOS.md

Once fully migrated:
```bash
mkdir -p build/notes/archive
cp TODOS.md build/notes/archive/TODOS-archived-$(date +%Y-%m-%d).md
```

Replace TODOS.md with a stub pointing to Bloon (see example-app's TODOS.md for example).

### Step 6: Update project docs

Update AGENTS.md/CLAUDE.md to reference Bloon instead of TODOS.md.

## Status & Observability

### Bird's-eye view

```bash
bloon status                       # Dashboard for current project (auto-detected)
bloon status --global              # Show all projects
bloon status -p PROJECT            # Specific project
bloon status --hours 48            # Show 48h of activity (default: 24)
```

Shows: current focus, P0/P1 tasks, work queue, recent activity, interrupted sessions.

### Task activity log

```bash
bloon log bl-xxxx                  # Show activity history for task
bloon log bl-xxxx --limit 20       # Limit to 20 items
bloon log bl-xxxx --since 2026-01-15  # Filter by date
bloon log bl-xxxx --all            # Show all items
```

### Project statistics

```bash
bloon stats                        # Health metrics for all projects
bloon stats -p PROJECT             # Specific project
bloon stats --json                 # JSON output
```

### Audit tasks for quality

```bash
bloon audit -p PROJECT             # Check for issues (missing done_when, stale tasks)
bloon audit -p PROJECT --json      # JSON for CI integration
```

Returns exit code 1 if issues found.

## Checkpoints & Progress

Log progress checkpoints during work to preserve context across sessions:

```bash
bloon checkpoint bl-xxxx "Completed API implementation, starting tests"
bloon checkpoint bl-xxxx "Found root cause in auth.py:234"
```

Checkpoints are visible in:
- `bloon log bl-xxxx` (activity history)
- `bloon summary` (session summaries)
- Session recovery on interrupted sessions

### Session summaries

Generate summaries for context preservation:

```bash
bloon summary                      # Summary for current focus
bloon summary bl-xxxx              # Summary for specific task
bloon summary --context-pct 85     # Include context usage warning
bloon summary --attach             # Also attach to task
```

Output is written to `/tmp/` with YAML frontmatter for artifact collection.

### Commit tracking

View commits associated with a task (requires git post-commit hook):

```bash
bloon commits bl-xxxx              # Show commit history
bloon commits bl-xxxx --limit 10   # Limit results
bloon commits bl-xxxx --json       # JSON output
```

## Alignment Checks

### Pulse (per-task alignment)

Check alignment status for a specific task:

```bash
bloon pulse                        # Check current focus
bloon pulse bl-xxxx                # Check specific task
bloon pulse --days 3               # Analyze 3 days of activity (default: 1)
bloon pulse --json                 # Machine-readable output
```

Uses Example App to search conversation history and analyze task progress.

### Drift (focus drift detection)

Check if work has drifted away from the focused task:

```bash
bloon drift                        # Check drift status
bloon drift --update               # Check and update session state
bloon drift --json                 # Machine-readable output
```

Detects drift using:
- Time since last checkpoint
- Activity on other tasks
- Git commits not referencing focused task

## Work Queue

The work queue is the authoritative "what to work on next" list. It persists across context exhaustion and drives auto-advance when tasks are completed.

### Queue commands

```bash
# Populate the queue
bloon queue set bl-125 bl-127 bl-130   # Replace queue with ordered sequence (primary way)
bloon queue add bl-xxxx                # Append task to queue
bloon queue add bl-125 bl-127          # Add multiple tasks in order
bloon queue add bl-xxxx --top          # Add at front of queue
bloon queue add --from-subtasks bl-120 # Add all open subtasks of a parent

# View and manage
bloon queue list                       # Show queue
bloon queue next                       # Get next actionable task
bloon queue move bl-125 --to 0         # Move to front
bloon queue remove bl-xxxx             # Remove from queue
bloon queue clear                      # Clear entire queue
```

### Queue-driven workflow

The queue is **authoritative** for focus advancement:

1. **Plan the sequence**: `bloon queue set bl-125 bl-127 bl-130`
2. **Focus on first item**: `bloon focus bl-125`
3. **Work and complete**: `bloon done bl-125`
4. **Auto-advance**: Focus automatically moves to bl-127 (next in queue)
5. **Repeat** until queue is empty

When a focused task is completed:
- If the task is in the queue: focus advances to `queue_next()` (queue is authoritative)
- If the task is NOT in the queue: normal sibling logic applies (leaf subtask to next sibling)
- If no next target: focus clears, run `bloon suggest` for candidates

### Queue at session start

`bloon init` displays the queue status. `bloon suggest` shows queue items first, separated from other ready tasks. A fresh session can always answer "what's my line?" by checking the queue.

### When to use the queue

- **Starting a work block**: Set up 3-5 tasks you plan to complete in order
- **Breaking down an epic**: `bloon queue add --from-subtasks bl-120` to work through subtasks
- **Multi-session work**: Queue survives context exhaustion, so the next session knows what's next

### Task links

Create semantic links between tasks:

```bash
bloon link bl-source blocks bl-target     # Source blocks target
bloon link bl-a duplicates bl-b           # Mark as duplicate
bloon link bl-a relates-to bl-b           # General relation
bloon link bl-child spawned-from bl-parent  # Origin tracking
bloon unlink bl-a blocks bl-b             # Remove link
```

Link types: `blocks`, `duplicates`, `relates-to`, `spawned-from`

## Focus History

View focus transition history for debugging:

```bash
bloon focus-history                # Show recent focus changes
bloon focus-history --json         # Machine-readable output
```

## Project Initialization

Initialize work alignment for a new or existing project:

```bash
bloon init                         # Auto-detect project type and initialize
bloon init --yes                   # Skip confirmation prompts
bloon init --no-focus              # Don't auto-set focus
```

For projects with external PM (Linear/GitHub):
```bash
bloon init --status in_progress    # Sync issues assigned to you
```

After initialization, tasks follow the lifecycle: **Captured** (just a title) -> **Research** (has context) -> **Defined** (has done_when criteria) -> **Decomposed** (subtasks created) -> **In Progress** -> **Done**. The AI escorts ideas through this lifecycle, with the only required human input being approval of done_when criteria at the definition gate. See the "Lifecycle Escort" section above and `docs/task-lifecycle.md` for details.

## Linear/External PM Sync

Sync shadows with external PM systems:

```bash
bloon sync -p PROJECT              # Check sync status
bloon sync -p PROJECT --create     # Auto-create missing shadows
bloon sync --status all            # Include todo items (default: in_progress)
```

Use at session start to see what needs attention.

## Artifact Watcher Daemon

Background daemon that collects markdown files from `/tmp/` and attaches them to relevant tasks:

```bash
bloon daemon status                # Check if running
bloon daemon start                 # Start daemon (via launchd)
bloon daemon stop                  # Stop daemon
bloon daemon logs                  # View daemon logs
```

## Database Location

- Default: `~/.local/share/bloon/bloon.db`
- Custom: Set in config.yaml

## Integration with /autopilot and /mission

When using Bloon with workflow skills:

### For /autopilot

Pass Bloon task ID:
```
/autopilot bl-83ca
```

The autopilot skill reads task context via:
```bash
bloon show bl-83ca --json
```

### For /mission

Add tasks to mission queue:
```
/mission queue add bl-83ca
```

Mark complete when merged:
```
/mission done bl-83ca
```

## Shadow Tickets for External Issue Trackers

Shadow tickets let you maintain a private notes layer for issues that live in external systems (Linear, GitHub Issues, Jira). The external system remains the source of truth for the issue itself, while Bloon holds your private context.

### When to Use Shadow Tickets

- **Private research notes** - Investigation findings you don't want in the public issue
- **Internal tooling references** - Links to internal docs, runbooks, or related Bloon tasks
- **AI session context** - Notes from Claude sessions working on the issue
- **Implementation recommendations** - Approaches to discuss before committing to the issue

### Creating Shadow Tickets

```bash
# Create shadow for a Linear issue
bloon shadow PROJ-XXX -p product

# Shadow with description
bloon shadow PROJ-XXX -p product --description "Initial investigation context"

# Shadow a GitHub issue
bloon shadow owner/repo#123 -p project-name
```

Creating a shadow does not focus it. Use the task ID printed by the shadow command
(e.g., "Created pd-42: Shadow: ...") in later commands.

### Linking an Existing Task to Linear

If you already have a bloon task and want to link it to a Linear issue (making it a shadow):

```bash
# Link existing task to Linear issue
bloon ref pd-38 --add "linear:PROJ-9011|Meeting automation builder"

# Verify the link
bloon show pd-38  # Shows refs including linear:PROJ-9011
```

This is how shadow association works under the hood - `bloon shadow` just creates a task and adds the ref in one step. Use `bloon ref --add` when you need to link after the fact.

### Working with Shadow Tickets

```bash
# Find shadow by external reference
bloon search --ref linear:PROJ-XXX

# Get combined context (Bloon notes + external issue data)
bloon context pd-1 --json

# Add private notes to shadow
bloon comment pd-1 "Found root cause in auth.py:234"

# Link additional references
bloon ref pd-1 --add markdown:docs/auth-notes.md
```

### Workflow for /autopilot Handoff

When given an external issue (e.g., Linear PROJ-XXX) to work on:

```bash
# 1. Check for existing shadow ticket
bloon search --ref linear:PROJ-XXX

# 2. If none exists, create one (use the task ID from the output)
bloon shadow PROJ-XXX -p product

# 3. Load full context (combines Bloon + external)
bloon context gh-N --json

# 4. Use combined context for implementation
# The JSON includes both Bloon notes and Linear issue details
```

### Shadow Ticket vs Regular Task

| Aspect | Shadow Ticket | Regular Task |
|--------|--------------|--------------|
| Source of truth | External system | Bloon |
| Completion | Mark done in external system | `bloon done` |
| Visibility | Private to you | Private to you |
| Use case | Augment external issues | Track independent work |

### Tips

1. **Don't duplicate** - Shadow tickets augment, not replace external issues
2. **Session attribution** - Include `${CLAUDE_SESSION_ID}` in notes for conversation-history search
3. **Search by ref** - Use `--ref` to quickly find shadows for external issues
4. **Context command** - `bloon context` merges Bloon + external for full picture

## Comment Numbering

Comments use **per-task sequential numbers** (#1, #2, #3), not global database IDs. This applies to display, `--edit`, and `--delete`:

```bash
bloon comment bl-xxx "First note"        # Added comment #1
bloon comment bl-xxx "Second note"       # Added comment #2
bloon comment bl-xxx --edit 1 "Updated"  # Edit comment #1
bloon comment bl-xxx --delete 2          # Delete comment #2
```

JSON output includes both `number` (per-task) and `id` (global) fields.

## Comments in Show Output

Comments now appear in `bloon show` output:
- **Console mode:** Shows first 3 comments, bodies truncated to 100 chars
- **Console with `--full`:** Shows all comments with full bodies
- **JSON mode:** Always includes all comments with full bodies

For formatted comment history, use `bloon comment TASK --list`.

## Priority Levels

| Priority | Meaning | When to use |
|----------|---------|-------------|
| P0 | Critical | Release blockers, production issues |
| P1 | High | Important for quality, ship soon |
| P2 | Medium | Nice to have, can defer |
| P3 | Low | Future enhancements |

## Tips for AI Sessions

1. **Project auto-detects from cwd** - Most commands infer project from `project-config.yaml`. Use `-p` to override or `--global` to show all.
2. **Use --json for parsing** - Structured data is easier to process
3. **Note completions** - Add context with `done --note` or `bloon comment` for future reference
4. **Check blocked first** - `bloon blocked` before starting new work
5. **Tags over search** - Filter by tags is more reliable than keyword search

## Related Skills

### /triage - AI-assisted backlog cleanup

Use `/triage` or `/triage PROJECT` to review and clean up task backlogs:

```
/triage bloon
```

Analyzes open tasks and recommends: DELETE, MERGE, REPRIORITIZE, DEFER, CLARIFY, or KEEP.

Trigger phrases: "clean up tasks", "review my backlog", "too many open issues", "groom the backlog"

## Task State Operations

```bash
bloon archive bl-xxxx              # Hide from normal queries (still in DB)
bloon reopen bl-xxxx               # Reopen a completed task
bloon delete bl-xxxx --force       # Permanently delete (requires --force)
bloon delete bl-xxxx --dry-run     # Preview deletion
bloon verify --attachments         # Check data integrity
bloon verify --attachments --json  # JSON output
bloon phases bl-xxxx               # List phase subtasks (alias for subtasks --phases-only)
```

## Version Info

```bash
bloon --version
```

Current: v0.1.0 (core functionality complete)

## See Also

- Improvements backlog: `<bloon-repo>/docs/CLI-IMPROVEMENTS.md`
- Project README and docs: `<bloon-repo>/README.md`, `<bloon-repo>/docs/commands.md`
