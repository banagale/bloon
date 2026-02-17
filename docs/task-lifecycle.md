# Bloon Task Lifecycle

## Core Principle

**Bloon stores intent, AI generates execution.** A task's `done_when` is the stable artifact that captures what success looks like. The subtasks to get there change based on what tools exist, what's already configured, and what the project looks like today.

This means humans (or AIs acting on human guidance) define *what* needs to happen. AIs figure out *how* to get there. Bloon is the connective tissue between the two.

## The Six Phases

Every task moves through a lifecycle. Not every task passes through every phase, but every task is always in exactly one phase. Bloon infers the phase from task state rather than storing it explicitly.

```
Captured --> Research --> Defined --+--> In Progress --> Done
                                   |
                                   +--> Decomposed (fork)
                                        |
                                        +--> children start their own lifecycle
```

### 1. Captured

The task is just a title, maybe from a passing thought, a conversation, or an AI suggestion.

```bash
bloon add "Look into why search is slow"
```

**State:** No description, no done_when, no subtasks.
**Inferred when:** Task has a title but nothing else.

### 2. Research

Someone (human or AI) is exploring the problem. The task has context, notes, or a description, but nobody has defined what "done" looks like yet.

```bash
bloon edit bl-42 --desc "Search latency spikes to 3s on queries with >100 results. \
Possibly the FTS5 index isn't covering the tags column."
```

**State:** Has description or comments, but no done_when.
**Inferred when:** Description is present, done_when is absent.

### 3. Defined

Success criteria exist. Someone decided what "done" means. The task is now clear enough to act on.

```bash
bloon edit bl-42 --done-when "- FTS5 index covers tags column
- Search <100ms for queries up to 500 results
- Existing tests pass with new index"
```

**State:** Has done_when criteria.
**Inferred when:** done_when is present, no subtasks exist.

### 4. Decomposed (optional fork)

For complex tasks, the success criteria get broken into individual subtasks. This is a fork, not a sequential stage: the parent becomes an organizer, and each child starts its own lifecycle from Captured.

```bash
bloon decompose bl-42 --execute
```

**State:** Has subtasks.
**Inferred when:** Task has child tasks.
**Key insight:** Decompose is planning, not design. It takes known criteria and breaks them into actionable work. It assumes someone already decided what to build.

### 5. In Progress

The task (or its subtasks) are being actively worked on.

**State:** Status is `in_progress`.
**Inferred when:** Task status field equals "in_progress".

### 6. Done

The task is complete.

**State:** Status is `done` or `archived`.
**Inferred when:** Task status field equals "done" or "archived".

## Phase Transitions

Each transition from one phase to the next maps to a bloon command or AI skill:

| Transition | Mechanism |
|-----------|-----------|
| Captured --> Research | AI explores the problem, adds description/notes via `bloon edit --desc` or `bloon comment` |
| Research --> Defined | AI (with human guidance) produces done_when criteria via `bloon edit --done-when` |
| Defined --> Decomposed | `bloon decompose --execute` creates subtasks from done_when |
| Defined --> In Progress | `bloon focus` + start working (simple tasks skip decomposition) |
| Decomposed --> In Progress | Work begins on subtasks via `bloon focus` on children |
| In Progress --> Done | `bloon done` with optional note and git context capture |

## The Briefing-to-Execution Pipeline

The most powerful bloon workflow takes a plan document through the full lifecycle in one session:

### Step 1: Create the Epic

Start with a high-level task. This can come from a conversation, a plan document, or an AI-generated spec.

```bash
bloon add "Implement document ingestion CLI" --priority 1
```

### Step 2: Define Success Criteria

Set done_when from a plan document or briefing. The criteria should be concrete and independently verifiable.

```bash
bloon edit bl-100 --done-when "- CLI accepts PDF/DOCX/TXT files via positional arg
- Files are classified by domain (health, finance, legal, etc.)
- Metadata extracted and stored in SQLite
- Full text indexed for search
- Audit command shows ingestion history
- Doctor command validates setup"
```

### Step 3: Decompose into Subtasks

```bash
bloon decompose bl-100           # Preview what would be created
bloon decompose bl-100 --execute # Create the subtasks
```

### Step 4: Queue for Execution

```bash
bloon queue set bl-101 bl-102 bl-103 bl-104 bl-105 bl-106
```

### Step 5: Execute

Each subtask gets worked on via `/bloon-resume` or `bloon focus`:

```bash
bloon focus bl-101               # Set focus to first subtask
# ... work happens ...
bloon done bl-101 --note "Schema migration system working"
# Focus auto-advances to next queued task
```

The parent task's progress updates automatically as children complete. When all subtasks are done, the parent can be marked done.

### Bulk Import from a Document

For structured briefing documents, use `bloon bootstrap` to create multiple tasks at once:

```bash
# From a JSON file with full task definitions
bloon bootstrap --file /tmp/tasks.json --yes

# Scan project docs for task candidates
bloon bootstrap --scan
```

The JSON format supports all task fields including `done_when`, `parent`, `priority`, `tags`, and `description`. This is the bridge between "here's a plan document" and "here are bloon tasks."

## Why Decomposition is a Fork

When a task is decomposed, the parent doesn't proceed linearly to "in progress." Instead:

1. The parent becomes an **organizer** that tracks progress across children
2. Each child starts its own lifecycle from **Captured**
3. Children can be independently researched, defined, and worked on
4. The parent's done_when is the stable intent; children are the dynamic execution plan

This matters because the same done_when criteria might produce different subtasks depending on context. If you decompose today and the project uses SQLite, you get SQLite subtasks. If you decompose next month after migrating to Postgres, the subtasks would differ. The intent (done_when) stays the same.

## Querying by Phase

```bash
bloon list --phase captured       # Tasks that are just titles (need research)
bloon list --phase research       # Tasks with context but no criteria
bloon list --phase defined        # Tasks with done_when, ready to decompose or work on
bloon list --phase decomposed     # Tasks broken into subtasks
bloon list --phase in_progress    # Currently active work
```

This enables workflows like:
- "Show me everything that's been captured but not researched" to identify neglected ideas
- "Show me defined tasks" to find work that's ready for decomposition
- "Show me captured tasks" to find vague tasks that need attention

## Design Decisions

**Phase is computed, not stored.** Bloon infers phase from task state (status, done_when, subtasks, description) rather than adding a "phase" column. This means phase is always consistent with reality and can't drift from actual state.

**Humans rarely write done_when directly.** The realistic flow is:
1. Human says what they want in plain language
2. AI does research/design and produces done_when criteria
3. Human reviews and approves (or adjusts)
4. `bloon decompose` breaks approved criteria into subtasks
5. AI executes

**Decompose is planning, not design.** It takes known criteria (done_when) and breaks them into actionable subtasks. It assumes someone (human or AI) already decided WHAT to build. If you run decompose on a task without done_when, bloon tells you what phase the task is in and what to do next, rather than hard-stopping with an opaque error.
