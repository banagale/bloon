# Focus Continuity: Auto-Advance on Task Completion

## Problem Statement

When an AI agent completes a focused task via `bloon done`, focus clears and the agent stops working. If the queue has a next item, the agent should advance to it automatically rather than asking the user "want me to continue?"

This was discovered during a search audit execution where `/execute or-11` completed all 5 subtasks successfully, then cleared focus instead of advancing to the queued sibling `or-12`. The user had explicitly said "continue autonomously" and had queued or-12 before execution began.

## Root Cause

The auto-advance logic in `bloon done` only checked the queue when the completed task was itself in the queue:

```python
if was_in_queue:
    next_queued = db_queue_next(conn)
    ...
else:
    # leaf sibling logic only
```

In the failing case:
- or-11 was the focused task (a parent with subtasks)
- or-11 was NOT in the queue (its subtasks and sibling or-12 were)
- `was_in_queue` was False, so queue was never consulted
- or-11 had subtasks, so `is_leaf` was False, so sibling logic was skipped
- Result: focus cleared, agent stopped

## Fix

Always check the queue as the first fallback, regardless of whether the completed task was itself queued:

```python
# Always check queue first (authoritative source for what's next)
next_queued = db_queue_next(conn)
if next_queued:
    advance_target = next_queued["id"]
    advance_source = "queue"
else:
    # No queue items - try leaf sibling logic
    ...
```

Priority order remains: queue (authoritative) > leaf sibling > clear focus.

## Investigation: The UserPromptSubmit Hook

> **Retired.** The hook described here was removed in bl-662. A 90-day review found it
> wrote focus about 1,600 times, about 92% of them triggered by background-agent
> notifications rather than anything typed, and its writes misattributed checkpoints,
> sessions and claims. This section is kept as history.

Before finding the root cause in `bloon done`, we investigated the `bloon-prompt-detect.sh` hook which auto-sets focus when task IDs appear in user prompts.

### Hook Behavior

The hook uses regex `[a-zA-Z]{2,4}-[0-9]{1,4}` to detect task IDs in user messages, validates them against `bloon show`, and calls `bloon focus` directly when exactly one valid ID is found.

### Accuracy Analysis (conversation-history search, 90-day window)

We analyzed 65 single-task-ID user messages from conversation history:

| Classification | Count | Rate |
|---------------|-------|------|
| Work intent (auto-focus correct) | 43 | 66% |
| Reference/question (auto-focus wrong) | 22 | 34% |

**The hook misfires 1 in 3 times.** Common false-positive categories:
- Questions: "what is or-60?", "is or-47 closed?", "can or-1 be closed?"
- References to other worktrees: "wb2 is working on or-47"
- Admin/meta operations: "move or-42 to product project"
- Pasted system output containing task IDs
- Task listings and status reports

### Considered Fix: Suggest-Don't-Act

We considered changing the hook from calling `bloon focus` directly to emitting detection context via `additionalContext`, letting the AI decide:

```
Detected bloon task: or-12 (Validate audit outputs) [status: open]
```

**Key insight:** For the 43 work-intent cases, most have explicit instructions (/execute, /resume, "read or-55") that would cause the AI to set focus regardless of the hook. The hook is redundant for these. For the 22 reference cases, the hook is actively harmful.

**Conclusion on prompt design:** A minimal factual prompt is sufficient. The AI's semantic understanding already distinguishes "execute or-123" from "what is or-60?" The hook's main value becomes providing task title and status so the AI doesn't need to run `bloon show`.

### Status: Hook change deferred

The hook change was not implemented in this session. The `bloon done` fix addresses the primary failure (continuity after task completion). The hook change remains a valid improvement for a separate session.

## Design Principles

1. **Queue is authoritative.** If items are queued, that's the user's declared intent for what comes next. Always check it.

2. **Focus should advance, not clear.** Clearing focus breaks autonomous workflows. Advance to the next item whenever one exists. Only clear when there's genuinely nothing next.

3. **Bloon owns the state machine.** Focus continuity logic belongs in `bloon done`, not in hooks, skills, or AI instructions. Every consumer of `bloon done` (AI agents, manual CLI, scripts) should get the same behavior.

4. **The AI decides, hooks inform.** Side-effecting hooks (calling `bloon focus` directly) bypass the AI's semantic understanding. Hooks should detect and report; the AI should decide and act.

## Open Questions

- **Queue ordering vs context:** The queue advances to the globally-next item, not necessarily a contextually-related sibling. In the or-11 case this was fine (or-12 was both next-in-queue and the relevant sibling). In other cases, the queue's global ordering might skip to unrelated work. Is this desirable?

- **Session start with no focus:** When a session starts with no focus and items exist in the queue, should bloon auto-set focus? Current thinking: no, this is a discovery/prompt moment for the user. The `/start` skill handles this.

- **Hook false-positive rate:** Resolved by removing the UserPromptSubmit hook (bl-662).

## Session Reference

- **Discovery session:** example session (`orchestrator-wb2`)
- **Date:** 2026-02-26
- **Task context:** or-10 (TEAM-123 search audit), or-11 (execute audit), or-12 (validate outputs)
