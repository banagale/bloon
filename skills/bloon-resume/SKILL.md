---
name: bloon-resume
description: Resume a bloon task with full context loading and automatic task list creation. Use when user says "/bloon-resume", "resume task", "pick up where I left off", or when /start detects .claude/current-task.
---

# Bloon Resume

Resume work on a bloon task by loading full context and creating an actionable task list from completion criteria.

## Trigger Phrases

- "/bloon-resume"
- "/bloon-resume bl-XXX"
- "resume task"
- "pick up where I left off"
- "continue working on bl-XXX"
- "load bl-XXX and get started"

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

Otherwise, read from `.claude/current-task`:

```bash
TASK_ID=$(cat .claude/current-task 2>/dev/null)
if [ -z "$TASK_ID" ]; then
    echo "NO_TASK"
fi
```

If NO_TASK: stop and ask the user which task to resume. Suggest:
```bash
bloon ready -p PROJECT
bloon worktrees
```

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
| No task ID and no current-task file | "No task to resume. Specify: `/bloon-resume bl-XXX` or set focus with `bloon focus bl-XXX`" |
| Task not found | "Task {ID} not found. Check ID with `bloon search`" |
| `bloon context` fails | Fall back to `bloon show --json`, note degraded context |
| Task already done | "Task {ID} is already completed. Use `bloon ready -p PROJECT` to find next task." |

## Example Session

```
User: /bloon-resume bl-216

AI: [runs bloon context bl-216 --json]
    [parses done_when: "1) skill exists and loads via bloon context; 2) creates TaskCreate items; 3) /start checks current-task"]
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
    [TaskCreate: "Add .claude/current-task check to /start skill" - pending]
```

## Key Design Decisions

1. **`bloon context` over `bloon show`** - context aggregates comments, refs, and external issue data in one call
2. **TaskCreate is mandatory** - the whole point of this skill is bridging "here is metadata" to "here is your work plan"
3. **Separate from /bloon skill** - keeps the main bloon skill focused on CLI operations; this skill is about session workflow
4. **Works cross-project** - uses task ID, not project-specific assumptions
5. **Graceful degradation** - works even with minimal data (no done_when, no comments, no parent)
