---
session_id: 00000000-0000-4000-8000-000000000001
date: 2026-02-02
project: bloon
task_id: bl-166
status: ready-for-review
supersedes: bloon-work-alignment-overview.md (c3a558cf)
---

# What is Work Alignment?

Work alignment is Bloon's answer to a simple problem: working with AI coding assistants creates valuable artifacts and context that vanish when sessions end.

## The Problem

### Context Exhaustion and Loss

AI coding sessions generate immense value, then evaporate:

- Conversations end with no persistent summary
- Implementation plans live only in the session that created them
- Research notes and audits written to `/tmp/` disappear on reboot
- "I finished the migration" exists only in chat history
- Why you chose approach A over B is lost

### Work Drift

Even with clear task definitions, work drifts:

- A tangent appears and two hours vanish
- The hard or boring task gets avoided
- "While I'm here, let me also..." leads to scope creep
- After an interruption, you return confused about state

### Cold Start Friction

Starting a new session with no context is jarring:

- What was I doing? Archaeological dig through files and commits required.
- What should I do? No guidance on priorities.
- What's blocking? Critical issues hidden in backlog noise.
- What's the status? Progress scattered across issues, files, and memory.

## The Solution

Work alignment is a work awareness layer that sits between you and your tasks. The system tracks what you're working on, measures it against your stated goals, and provides ambient feedback.

The AI tracks your work alignment, not you. You just work. The system infers what you're doing.

### Automatic Focus Detection

When you mention a task ID in conversation ("let's work on bl-73"), Bloon automatically sets focus. No manual commands needed.

```bash
# Focus is tracked automatically via hooks
# Check current focus:
bloon focus
# => bl-73 - Add project root path tracking

# View focus transition history:
bloon focus-history
```

### Session State Persistence

Bloon maintains session state in `.claude/session-state.json`, tracking the current focused task, time on task, alignment status, and checkpoint history. This state survives session restarts.

### Status Bar

Claude Code's status line shows your current work state at a glance: the focused task and title, context usage percentage, session duration, and cost. The hooks configure this automatically.

```
🟢 [bl-166] Create docs/work-alignment-guide.md │ 52% │ 9min │ $2.55
```

The alignment icon (🟢/🟡/🔴/⚪) shows whether you're on track or drifting. Context usage is color-coded: green under 70%, yellow from 70-85%, red above 85%. When context gets dangerously high, it's time to checkpoint your progress before the session ends abruptly.

### Cold Start Flow

When you start a new Claude Code session, Bloon's SessionStart hook provides immediate context:

```
⚠️ CRITICAL: P0 issue needs attention
  pd-45 - Linux release blocker (contextify)

⚠️ INTERRUPTED SESSION DETECTED
Previous: 00000000-0000-4000-8000-000000000001... on bl-125 - Complete Work Alignment RFC v2
Recent progress:
  - Completed bl-128 status dashboard
  - Started bl-135 cold start enhancements

📎 Uncommitted artifacts:
  - bl-125-research-notes.md

📍 Current focus: bl-125 - Complete Work Alignment RFC v2
  Part of: bl-75 - Session Tracking System
```

The system detects P0 critical issues, interrupted sessions with recovery guidance, uncommitted artifacts in `/tmp/`, work queue state, and current focus from previous sessions.

### Status Dashboard

A bird's-eye view of work across all projects:

```bash
bloon status
```

Shows current focus and time invested, umbrella issue progress, critical and high-priority tasks across projects, work queue state, recent activity, and sessions needing recovery.

### Drift Detection

Bloon monitors for work drift and provides gentle nudges:

```bash
bloon drift
# => ⚠️ Drift detected: 45min since last checkpoint on bl-73
#    Recent activity suggests work on unrelated topics.
#
#    Recommendation: Either checkpoint progress or explicitly switch focus.
```

Drift detection uses time since last checkpoint, activity on other tasks, git commits not referencing the focused task, and file writes outside the focused project.

### Session Summaries

Before context exhaustion, the system prompts for session summaries:

```bash
bloon session summary bl-125 "Completed status dashboard, started cold start flow"
```

Summaries are attached to tasks and surfaced on session resume.

### Artifact Collection

When Claude writes markdown or text files to `/tmp/`, a hook automatically injects YAML frontmatter with the session ID, date, and current task (if one is focused). A background daemon then scans `/tmp/` periodically and attaches these files to the relevant tasks.

```bash
bloon daemon start    # Start the artifact watcher
bloon daemon status   # Check if running
bloon daemon logs     # View collection activity
```

Files are associated with tasks by task ID in filename (`/tmp/bl-125-research.md`), `task_id:` in the injected frontmatter, or `session_id:` in frontmatter (attaches to the session's focused task). The frontmatter injection and daemon are both set up by `bloon hooks install`.

### Work Queue

The work queue persists "what to work on next" across context loss:

```bash
bloon queue add bl-127        # Add task to queue
bloon queue add bl-128 --top  # Add at front
bloon queue list              # Show queue
bloon queue next              # Get next actionable task
```

The SessionStart hook surfaces queue state automatically.

### Pulse Analysis

Check alignment status for a task using conversation history:

```bash
bloon pulse bl-75
# => Alignment: ON_TRACK
#    Recent activity shows focused work on bl-75 subtasks.
#    3 checkpoints logged in past 24h.
```

### Shadow Tickets for External Issue Trackers

When you work on issues that live in external systems like Linear, GitHub Issues, or Jira, you often accumulate private context that doesn't belong in the public issue: research notes, investigation findings, questions for yourself, links to internal docs. Shadow tickets give you a private notes layer while keeping the external system as the source of truth.

```bash
# Create a shadow for a Linear ticket
bloon shadow PROJ-9008 -p product

# Add private research notes
bloon comment pd-1 "Found root cause in auth.py:234"
bloon comment pd-1 "Rate limit concern: check batch endpoint limits"

# When switching sessions, get combined context
bloon context pd-1 --json
# Returns bloon notes + external issue data merged
```

The shadow ticket tracks your private work while `linear:PROJ-9008` remains the reference back to the real issue. You mark work done in the external system, not in bloon. The shadow is just for your notes.

At session start, the hook can check for unshadowed issues (external tickets assigned to you without bloon shadows) and stale shadows (external issues marked done but shadow still open).

## How It Works Together

A typical session flow:

```
SESSION START (10:00 AM)
─────────────────────────────────────────────────────
Hook surfaces: "📍 Last session worked on bl-73"
Status bar: ⚪ bl-73 | 0min

USER: "let's finish bl-73"
─────────────────────────────────────────────────────
Focus auto-detected: bl-73
Status bar: 🟢 bl-73 | 0min

... 30 minutes of implementation ...
─────────────────────────────────────────────────────
Status bar: 🟢 bl-73 | 30min
Artifact collected: /tmp/bl-73-impl-notes.md → attached to bl-73

USER: "oh wait, let's add ASCII art celebrations"
─────────────────────────────────────────────────────
Focus shift detected (bl-74 mentioned)
Status bar: 🟡 bl-73 | 32min | tangent: bl-74
Drift logged

... 15 minutes later ...
─────────────────────────────────────────────────────
Gentle nudge: "You've drifted from bl-73 for 15min. Resume or switch focus?"

USER: "ok back to bl-73"
─────────────────────────────────────────────────────
Focus resumed: bl-73
Status bar: 🟢 bl-73 | 47min

... work completes ...
─────────────────────────────────────────────────────
AI: "bl-73 looks complete. Mark as done?"
USER: "yes"
bloon done bl-73 --note "Completed in PR #123"

Status bar: ⚪ No focus | 0min
AI: "bl-73 done! Next from queue: bl-74 (ASCII art)"
```

### Alignment Icons

The status bar can show an alignment icon based on session state:

| Icon | State | Meaning |
|------|-------|---------|
| 🟢 | on_track | Working on the focused task |
| 🟡 | drifting | Activity suggests tangent from focused task |
| 🔴 | blocked | Long time with no progress signals |
| ⚪ | unknown | No alignment data or no focus set |
| ⚠️ | p0_critical | P0 issue needs attention |

These icons appear at the start of the status line when alignment tracking is active.

## Design Principles

### Zero Manual Overhead

The user never runs commands like `bloon focus`. The system infers focus from conversation (task IDs mentioned, work being done).

### Ambient Over Intrusive

Feedback is noticed, not interrupting. Status bar shows state at a glance. Gentle inline notes, not modal interruptions. Escalation only when configured.

### Drift is Signal, Not Failure

Repeated drift from a task indicates something. Maybe the task is too big and should be broken into subtasks. Maybe it's blocked and the blocker should be surfaced explicitly. Maybe it's an avoidance pattern and the task should be delegated or deprioritized.

### Context Survives Sessions

Everything learnable persists: session summaries, artifacts attached to issues, decision rationale captured in checkpoints, "where I left off" always available.

## Configuration

Work alignment is enabled via Claude Code hooks:

```bash
bloon hooks install          # Install to current project
bloon hooks install --global # Install globally
bloon hooks status           # Check installation
```

The artifact watcher daemon runs via launchd:

```bash
bloon daemon start   # Start background collection
bloon daemon status  # Verify running
```

## Relationship to Bloon and Contextify

```
┌─────────────────────────────────────────────────────────────────┐
│                         BLOON                                   │
│  OWNS:                                                          │
│  • Task definitions (issues, subtasks, hierarchy)               │
│  • Done criteria (done_when field)                              │
│  • Session state (current focus, time tracking)                 │
│  • Artifacts (attached files, collected /tmp/ docs)             │
│  • Progress tracking (against done_when)                        │
│  • Alignment feedback (status bar, nudges)                      │
│  • Work queue (what to do next)                                 │
└─────────────────────────────────────────────────────────────────┘
                            │
                            │ session_id linkage
                            │
┌─────────────────────────────────────────────────────────────────┐
│                       CONTEXTIFY                                │
│  OWNS:                                                          │
│  • Transcript storage (conversation history)                    │
│  • Historical search ("find conversations about X")             │
│  • Cross-session analysis (patterns over time)                  │
│  PROVIDES TO BLOON:                                             │
│  • Recent conversation content (for pulse analysis)             │
│  • Historical context ("last time you worked on bl-73...")      │
└─────────────────────────────────────────────────────────────────┘
```

Bloon is the task authority (what should be done). Contextify is the conversation authority (what was discussed). They collaborate via session_id to answer: "Is what's being discussed aligned with what should be done?"

## What's Next

Potential enhancements: pattern detection ("you always drift when working on database tasks"), task breakdown suggestions when drift patterns suggest task overwhelm, opt-in accountability modes that block tangents without acknowledgment, and cross-project insights into work patterns.

---

For implementation details, see the bl-125 umbrella issue and its completed subtasks. This document supersedes the original RFC v2 (c3a558cf).
