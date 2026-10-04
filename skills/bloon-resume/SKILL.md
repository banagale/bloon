---
name: bloon-resume
description: Load a specific bloon task with full context and create a task list. Use for mid-session task switching when user says "/bloon-resume bl-XXX", "switch to bl-XXX", "load bl-XXX". For session-start task selection, /start handles this automatically via its decision tree.
---

# Bloon Resume

**Role: Mid-session task switching utility.** Load a specific task's full context and create an actionable task list from its completion criteria.

**When to use this vs /start:**
- **/start** handles session-start task selection (queue > focus > suggest decision tree). Use at the beginning of a session.
- **/bloon-resume** loads a specific task on demand during a session. Use when switching to a different task mid-work.

## Trigger Phrases

All triggers require a task ID. Generic "resume" or "pick up where I left off" without an ID should go to /start instead.

- "/bloon-resume bl-XXX"
- "switch to bl-XXX"
- "load bl-XXX"
- "work on bl-XXX instead"

## Preconditions

```bash
command -v bloon || echo "BLOON_NOT_INSTALLED"
```

If not installed:
> Bloon CLI not found.
>
> Install: `pip install bloon` or `uv pip install bloon`

## Execution

### Step 1: Resolve Task ID

If a task ID was provided as argument (e.g., `/bloon-resume bl-216`), use that.

Otherwise, read the current worktree's database focus:

```bash
TASK_ID=$(bloon status --json 2>/dev/null | jq -r '.current_focus // empty')
if [ -z "$TASK_ID" ]; then
    echo "NO_TASK"
fi
```

If NO_TASK: stop and ask the user which task to resume. Suggest:
```bash
bloon ready -p PROJECT
bloon worktrees
```

### Step 1.5: Pre-flight Checks

Before loading full context, run quick checks:

**Queue awareness:** If a queue is active (`bloon queue list --json` returns non-empty), check if the requested task is the queue's next item. If not, warn:
> "Note: Your queue's next task is {queue_next_id}. You're loading {TASK_ID} instead. The queue will not auto-advance from this task."

**Blocker check:** Run `bloon show $TASK_ID --json` and check `blocked_by`. If the task has open blockers, warn:
> "Warning: {TASK_ID} is blocked by {blocker_ids}. Consider working on a blocker first, or proceed if you're unblocking it."

Continue regardless of warnings (they're informational, not blocking). This skill will proceed and set focus to TASK_ID; it will not change your queue.

### Step 2: Load Full Context

Use `bloon context` as the primary data source (richer than `bloon show`):

```bash
bloon context $TASK_ID --json
```

If `bloon context` fails, fall back to:
```bash
bloon show $TASK_ID --json
```

If both fail, report the error and stop.

### Step 2.5: Auto-Load Skills

After loading the task data, check whether this task benefits from execution orchestration:

```bash
# Check: does the task have subtasks, a parent, or appear in the queue?
HAS_SUBTASKS=$(echo "$TASK_JSON" | jq '.subtasks | length > 0')
HAS_PARENT=$(echo "$TASK_JSON" | jq '.parent_id != null')
IN_QUEUE=$(bloon queue list --json 2>/dev/null | jq --arg id "$TASK_ID" 'map(.id) | index($id) != null')
```

If **any** of those conditions are true (subtasks exist, task has a parent, or task is queued), silently load these skills by reading their SKILL.md files into context:

- `~/.claude/skills/bloon/SKILL.md` (task management during work)
- `~/.claude/skills/execute/SKILL.md` (driving multi-step work to completion)

Do this automatically. Do not ask the user or mention the loading unless they ask. Track which skills were loaded for the summary in Step 7.

If none of the conditions are met (simple standalone task), skip skill loading. Simple tasks do not need the overhead.

### Step 3: Load Parent Context (if applicable)

If the task has a `parent_id`, also load the parent for broader context:

```bash
bloon show $PARENT_ID --json
```

Note the parent's title, done_when, and status. This helps understand where the current task fits in the bigger picture.

### Step 4: Parse Task Data

Extract and organize:

1. **Completion criteria** from `done_when` field - split into individual items
2. **Current state** from latest `comments` - what was done last, any progress notes
3. **Blockers** from `blocked_by` array - are any blocking tasks still open?
4. **External refs** from `refs` - Linear issues, GitHub PRs, docs
5. **Implementation notes** from `notes` field - strategy, context, decisions
6. **External issue data** from `external` object - Linear/GitHub issue details if fetched

### Step 5: Assess Progress

Using comments, notes, and any checkpoint data, determine:
- Which `done_when` items appear to be completed (mentioned as done in comments/notes)
- Which are still outstanding
- Which is the logical next item to work on

### Step 6: FORCE Task List Creation (CRITICAL)

**This is the most important step.** You MUST call the TaskCreate tool for each actionable item derived from `done_when`. Do NOT just display the tasks as text. Do NOT skip this step.

For each incomplete item from `done_when`:
- Create a task using the TaskCreate tool
- Use the `done_when` item text as the task description
- Mark items that appear completed (based on comments/progress) as already done

If `done_when` is empty or null, synthesize tasks from:
- The task title and notes
- The parent task's done_when (if available)
- Any implementation plan mentioned in comments

**Minimum: always create at least one task.** If the task has no done_when and no clear subtasks, create a single task: "Complete: {task title}"

### Step 7: Set Focus and Orient

Set bloon focus on the task:

```bash
bloon focus $TASK_ID
```

Then present a concise summary:

```markdown
## Resuming: {task title} ({task ID})

**Project:** {project}
**Priority:** P{priority}
**Status:** {status}
{if parent: **Parent:** {parent title} ({parent ID})}
{if skills loaded: **Skills loaded:** /bloon, /execute}

### Progress
{Brief assessment: what's done, percentage estimate}

### Blockers
{List blockers, or "None"}

### External References
{Linear issues, PRs, docs - with clickable links}

### Next Action
{First incomplete task from the list - what to do right now}

---
Task list created. First item is in progress.
```

Mark the first incomplete task as `in_progress` in your task tracking.

## Error Handling

| Scenario | Response |
|----------|----------|
| Bloon not installed | "Bloon CLI not found. Install: `uv pip install bloon`" |
| No task ID and no focus | "No task to resume. Specify: `/bloon-resume bl-XXX` or set focus with `bloon focus bl-XXX`" |
| Task not found | "Task {ID} not found. Check ID with `bloon search`" |
| `bloon context` fails | Fall back to `bloon show --json`, note degraded context |
| Task already done | "Task {ID} is already completed. Use `bloon ready -p PROJECT` to find next task." |

## Example Session

```
User: /bloon-resume bl-216

AI: [runs bloon context bl-216 --json]
    [parses done_when: "1) skill exists and loads via bloon context; 2) creates TaskCreate items; 3) /start checks focus"]
    [runs bloon focus bl-216]

    ## Resuming: Create /bloon-resume skill (bl-216)

    **Project:** bloon
    **Priority:** P2
    **Status:** open

    ### Progress
    Fresh start - no comments or checkpoints found.

    ### Blockers
    None

    ### External References
    - bl-186 (related: resume-prompt skill for ending sessions)

    ### Next Action
    Create the SKILL.md file with context loading and TaskCreate forcing logic.

    ---
    Task list created. First item is in progress.

    [TaskCreate: "Create SKILL.md that loads task via bloon context --json" - in_progress]
    [TaskCreate: "Implement automatic TaskCreate from done_when items" - pending]
    [TaskCreate: "Add database focus check to /start skill" - pending]
```

## Key Design Decisions

1. **Mid-session utility, not session-start** - /start handles session-start task selection via its decision tree. /bloon-resume is for switching tasks during a session.
2. **`bloon context` over `bloon show`** - context aggregates comments, refs, and external issue data in one call
3. **TaskCreate is mandatory** - the whole point of this skill is bridging "here is metadata" to "here is your work plan"
4. **Queue-aware warnings** - warns when loading a task that's not the queue's next item, but doesn't block
5. **Works globally** - bloon uses a global SQLite database, so `bloon show bl-XXX --json` works from any directory. No `project-config.yaml` required (unlike /start's decision tree which is project-scoped)
6. **Graceful degradation** - works even with minimal data (no done_when, no comments, no parent)
