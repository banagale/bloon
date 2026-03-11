---
name: triage
description: AI-assisted task review and cleanup for bloon.
---

# Triage Skill

AI-assisted task review and cleanup for bloon.

## Trigger Phrases

- "/triage"
- "/triage bloon" (specific project)
- "clean up tasks"
- "review my backlog"
- "too many open issues"
- "triage the tasks"
- "groom the backlog"

## Preconditions

```bash
command -v bloon || echo "BLOON_NOT_INSTALLED"
```

## Execution

### Step 1: Gather Open Tasks

```bash
# Get project from argument or current focus
PROJECT="${1:-$(bloon show $(cat .claude/current-task 2>/dev/null) --json 2>/dev/null | jq -r '.project')}"

# Get all open tasks for project
bloon list -p "$PROJECT" --json 2>/dev/null
```

### Step 2: Analyze Each Task

For each task, evaluate:

1. **Staleness** - When was it last updated? Use priority-aware thresholds: P0 stale after 24h, P1 after 48h, P2 after 7 days, P3 after 14 days
2. **Clarity** - Does it have clear done_when criteria?
3. **Priority fit** - Is priority appropriate for actual urgency?
4. **Duplicates** - Does it overlap with another task?
5. **Relevance** - Is it still needed given current project state?

### Step 3: Generate Recommendations

Categorize into actions:

**CLOSE** - Obsolete, completed, superseded, or one-time events that have passed
```bash
bloon done <task-id> --note "<reason>"
```

**MERGE** - Duplicate of another task (close the duplicate, note the target)
```bash
bloon note <target> "Absorbed: <source> - <reason>"
bloon done <source> --note "Merged into <target>"
```

**REPRIORITIZE** - Wrong priority level
```bash
bloon edit <task-id> --priority <0-3>
```

**DEFER** - Not actionable now, add to backlog
```bash
bloon edit <task-id> --priority 3 --tags "backlog"
```

**CLARIFY** - Needs better definition
```bash
bloon edit <task-id> --done-when "<clear criteria>"
```

**KEEP** - No changes needed

### Step 4: Present Batch Recommendations

Format output as:

```
## Triage: <project> (<count> open tasks)

### CLOSE (X tasks)
- <task-id>: <title> - <reason>
- ...

### MERGE (X tasks)
- <source> -> <target>: <reason>
- ...

### REPRIORITIZE (X tasks)
- <task-id>: P<old> -> P<new> - <reason>
- ...

### DEFER (X tasks)
- <task-id>: <reason>
- ...

### KEEP (X tasks)
- <task-id>: <title>
- ...

---
Approve all recommendations? [y/n/edit]
```

### Step 5: Execute Approved Changes

On approval, run the bloon commands for each recommendation.

After execution, show summary:
```
Triage complete:
  X closed
  X merged
  X reprioritized
  X deferred
  X kept

Remaining open tasks: Y
```

## Filters

Support optional filters:

- `/triage bloon --stale` - Only tasks exceeding their priority-based staleness threshold
- `/triage bloon --untagged` - Only tasks with no tags
- `/triage bloon --p2-plus` - Only P2 and lower priority

## Example Session

```
User: /triage bloon

AI: Analyzing 19 open tasks in bloon...

## Triage: bloon (19 open tasks)

### CLOSE (2 tasks)
- bl-131: Test task for audit - stale test artifact, no longer needed
- bl-154: Review loop for bl-152 - parent bl-152 is done, obsolete

### MERGE (1 task)
- bl-171 -> bl-150: Both cover "project onboarding workflow", consolidate

### REPRIORITIZE (2 tasks)
- bl-188: P2 -> P1 - worktree awareness is blocking daily work
- bl-74: P2 -> P3 - ASCII celebrations are nice-to-have

### DEFER (1 task)
- bl-170: auto-bump version - low urgency, add to backlog

### KEEP (13 tasks)
- bl-193, bl-189, bl-188, bl-133, bl-134, bl-150, bl-169,
  bl-98 (with subtasks), bl-3

---
Approve all recommendations? [y/n/edit]

User: y

AI: Executing triage...
  Closed bl-131
  Closed bl-154
  Merged bl-171 into bl-150
  Reprioritized bl-188 to P1
  Reprioritized bl-74 to P3
  Deferred bl-170 (tagged backlog)

Triage complete:
  2 closed
  1 merged
  2 reprioritized
  1 deferred
  13 kept

Remaining open tasks: 16
```

## Integration

- Pairs with bl-189 (30-min cadence) - triage runs at review time
- Uses bloon CLI for all mutations
- Outputs summary for artifact collection if needed

## Error Handling

| Scenario | Response |
|----------|----------|
| No bloon CLI | "bloon not installed. Run: uv tool install bloon" |
| No project specified and no focus | "Specify project: /triage <project>" |
| Empty project | "No open tasks in <project>" |
| User declines | "Triage cancelled. No changes made." |
