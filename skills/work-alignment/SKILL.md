---
name: work-alignment
description: LLM-powered project state analysis that synthesizes multiple data sources into a workflow roadmap.
---

# Work Alignment Skill

LLM-powered project state analysis that synthesizes multiple data sources into a workflow roadmap.

## Trigger Phrases

- `/work-alignment`
- "where are we at"
- "what's the state of this project"
- "help me get oriented"
- "workflow roadmap"

## When to Use

Use this skill when:
- Starting work on a project after time away
- Feeling lost or unclear on priorities
- Need to understand project state holistically
- Want AI-synthesized recommendations (not just raw data)

For quick structured data without analysis, use `bloon init --json` directly.

## Execution

When this skill is invoked, gather data from these sources then synthesize into a workflow roadmap.

### Step 1: Get Project State (Required)

```bash
bloon init --json 2>/dev/null
```

This returns structured data including:
- Project type (new, bloon_only, external_pm)
- Open task counts by priority
- Current/suggested focus
- External PM sync status (if applicable)
- Git branch and commit

If this fails, report the error and stop - bloon init is required.

### Step 2: Get Git History (Required)

```bash
git log --oneline -15 2>/dev/null
git branch --list 2>/dev/null | head -10
```

Note recent commit themes and active branches. If git fails (not a repo), note this and continue.

### Step 3: Query conversation history (Optional)

```bash
history-search search --limit 5 --json 2>/dev/null
```

If conversation-history search is available, note recent session topics. If unavailable or empty, note "conversation-history search not available" and continue gracefully.

### Step 4: Get Current Task Details (If Focused)

If `bloon init` returned a focus task:

```bash
bloon show <task-id> --full --json 2>/dev/null
```

Get full task description, done_when criteria, comments, and blockers.

### Step 5: Synthesize Workflow Roadmap

Produce a markdown report with these sections:

#### Project State Summary
- Project name and type
- Task counts: "X open (Y P1, Z P2)"
- External PM status if applicable
- Git activity summary

#### Recent Context
- Commit themes from last ~10 commits
- Recent conversation-history search sessions (if available)
- Any patterns (e.g., "focused on feature X")

#### Current Focus Analysis
If there's a current task:
- Task title and ID
- Progress assessment based on description/done_when
- Blockers or dependencies
- What's needed to complete it

#### Recommended Next Steps
Prioritized list:
1. **Immediate** - P0/P1 tasks, unblock dependencies
2. **Continue** - current focus if mid-work
3. **Pick up** - next priority task if fresh start
4. **Housekeeping** - stale shadows, blocked tasks needing attention

#### Context Gaps
Note anything you couldn't determine:
- "conversation-history search not installed"
- "No done_when criteria on current task"
- "External PM not configured"

## Example Output

```markdown
## Workflow Roadmap: bloon

### Project State
- **Type:** Bloon-native
- **Open:** 26 tasks (5 P1, 17 P2, 4 P3)
- **Branch:** main-wb1 (last commit: 2h ago)

### Recent Context
Last 10 commits focused on:
- bl-158: Unified init command
- bl-156: SessionStart hook validation
- bl-152: External PM adapter

No recent conversation-history search sessions found.

### Current Focus
**bl-174: Implement /work-alignment skill** (P1)
- Part of bl-153 (LLM-powered analysis)
- Depends on: bl-173 (done)
- Blocks: bl-175, bl-176, bl-177

Progress: Implementing skill based on spec.

### Recommended Next Steps
1. Complete bl-174 (current focus)
2. Then bl-175-177 in parallel (docs, installation, testing)
3. Mark bl-153 done when subtasks complete

### Notes
- conversation-history search not queried (command not found)
```

## Important Notes

- **Be concise** - This is a roadmap, not a novel
- **Prioritize actionable insights** - What should happen next?
- **Graceful degradation** - Always produce useful output even with missing data
- **Don't repeat raw data** - Synthesize and summarize
- **Time budget** - Keep total execution under 30 seconds
