# Bloon Task Lifecycle

Each task can have one responsible owner. Use tags, links and subtasks
to coordinate work across people or agents.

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

Someone (human or AI) is exploring the problem. The task has a description and has no approved success criteria yet. Add the research context to its description so the CLI infers the Research phase.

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

For complex tasks, the success criteria get grouped into work units, each a subtask. This is a fork, not a sequential stage: the parent becomes an organizer, and each child starts its own lifecycle. The agent plans the units (bloon coaches it and validates the plan); bloon creates them. See [decompose.md](decompose.md).

```bash
bloon decompose bl-42 --json                              # coaching packet
bloon decompose bl-42 --units @/tmp/bl-42-plan.json --execute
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

## Who Does What: AI and Human Roles

The lifecycle has a clear division of labor. The human provides intent and approval. The AI handles research, structuring, and execution.

```
INTERACTIVE (human approval required)          AUTONOMOUS (AI drives to completion)
┌─────────────────────────────────────┐       ┌──────────────────────────────────┐
│ Captured --> Research --> Defined  --+------>│ Decomposed --> In Progress --> Done │
│                                     │       └──────────────────────────────────┘
│ Human: expresses idea               │       AI: decomposes, queues, executes,
│ AI: researches, proposes criteria   │       completes, advances to next task.
│ Human: approves/adjusts criteria    │       No further input needed.
└─────────────────────────────────────┘
                 ▲
           DEFINITION GATE
      (approval of success criteria)
```

### The Definition Gate

The single most important moment in the lifecycle is when done_when criteria are approved. Everything before it is exploration. Everything after it is execution. The human's job is to say "yes, that's what done looks like" or "no, also need X" or "drop Y."

Definition approval sets the criteria for the task. A work-unit plan can
also contain [operator gates](decompose.md#gate-units) for decisions or
manual acceptance during execution. Only the operator closes those units.

### Phase-by-phase roles

| Phase | Human role | AI role |
|-------|-----------|---------|
| **Captured** | Express an idea in plain language ("search is too slow") | Create the task, recognize it needs research |
| **Research** | Answer clarifying questions if needed | Explore the codebase, read related code, check existing tasks, build understanding |
| **Defined** | Approve or adjust proposed done_when criteria | Propose concrete, verifiable success criteria based on research |
| **Decomposed** | None (autonomous) | Break criteria into subtasks, set queue order |
| **In Progress** | None (autonomous) | Implement each subtask, update status, advance through queue |
| **Done** | None (autonomous) | Mark complete with context, advance to next task |

### The Escort Pattern

Users never run bloon CLI commands directly. The AI operates bloon on their behalf. When a user expresses an idea, the AI should escort it through the lifecycle:

**Vague idea (captured phase):**
> User: "search is too slow on large projects"
>
> AI: Creates task. Investigates the search code, profiles the queries, checks the schema. Reports back: "Found the issue - FTS5 doesn't cover tags, and there's a LIKE fallback hitting 3s. Here's what I think done looks like:
> - FTS5 index covers tags column
> - Search under 100ms for 500+ results
> - Migration added for schema change
> - Existing tests pass
>
> Want me to adjust anything?"
>
> User: "looks good" (or "also add a benchmark test")
>
> AI: Sets done_when, decomposes into subtasks, queues them, starts executing. No further input needed.

**Clear idea (skips research):**
> User: "add a --limit flag to the list command"
>
> AI: Creates task. This is clear enough to define immediately: "Done when --limit N on list/ready/blocked truncates output. I'll implement and test. Sound right?"
>
> User: "yep"
>
> AI: Decomposes (or just starts directly if simple enough), implements, done.

**Plan document (skips to defined):**
> User: [pastes briefing or spec]
>
> AI: Creates parent task, extracts done_when from the document. "I've extracted these success criteria from your plan: [list]. Creating subtasks and starting execution."
>
> User: (nothing needed unless they want to adjust)

The common thread: the AI drives toward the definition gate as fast as possible, gets approval, then executes autonomously.

## Phase Transitions

Each transition maps to AI behavior, not CLI commands. The CLI commands are implementation details the AI handles internally.

| Transition | What happens |
|-----------|-------------|
| Captured --> Research | AI explores the problem: reads code, checks related tasks, builds understanding |
| Research --> Defined | AI proposes done_when criteria. **Human approves at the definition gate.** |
| Defined --> Decomposed | AI plans work units (`bloon decompose`, then `--units @plan.json --execute`) |
| Defined --> In Progress | AI starts working directly (simple tasks that don't need decomposition) |
| Decomposed --> In Progress | AI queues subtasks and begins executing through the queue |
| In Progress --> Done | AI completes work, marks done, auto-advances to next task |

## The Briefing-to-Execution Pipeline

When a plan document or spec already exists, the lifecycle compresses. The research phase is replaced by the document itself.

**From a conversation or idea:**
1. Human expresses intent
2. AI creates task (captured), researches (research), proposes criteria
3. Human approves (definition gate)
4. AI decomposes, queues, executes to completion

**From a plan document:**
1. Human provides document
2. AI creates parent task, extracts done_when directly from the document
3. Human confirms (quick definition gate)
4. AI decomposes, queues, executes to completion

**From structured JSON (bulk import):**
For pre-structured task definitions with done_when already set, `bloon bootstrap --file` creates everything at once. This skips the definition gate because the criteria are already explicit in the input.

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

**The definition gate approves the success criteria.** The AI drives
research, decomposition and implementation, with any operator-owned
execution decisions represented by gate units.

**Humans never run bloon commands.** The AI operates bloon. When designing features, the question isn't "what CLI flags does the user need" but "what does the AI need to understand about the lifecycle to escort the user's idea to completion."

**Decompose is planning, not design.** It takes known criteria (done_when) and breaks them into actionable subtasks. It assumes someone (human or AI) already decided WHAT to build. If you run decompose on a task without done_when, bloon tells you what phase the task is in and what to do next.

**Ideas enter at different points.** A vague thought enters at captured. A clear feature request might enter at defined. A plan document might create a task already at defined with enough criteria to decompose immediately. The AI should recognize where an idea enters and escort from there, not force every idea through every phase.
