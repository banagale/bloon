---
name: bloon
description: 'Use for "show my tasks", "add a task", "mark it done" or "open that ticket". Query and change tasks, attachments, dependencies and tracker references. For external issues, distinguish “shadow this issue” from “find its shadow”.'
---

# Bloon task management

Run `command -v bloon` first. If the CLI is missing, report it and point to CLI setup in the project's README. Otherwise identify the requested operation and target. A named task ID resolves independently of the current checkout. For lists and searches, use the requested project with `-p`, or let the current checkout supply it. Use `--global` when the user wants cross-project results. If the target or project is ambiguous, ask before acting. See [project selection](../../docs/commands.md#project-selection).

Finish when the requested read returns the intended task or list, or when the write is verified on the intended task. Prefer JSON when parsing. Bound long lists and report how many entries were omitted.

**Assume the operator remembers no task IDs.** Lead every task reference with a short, concrete description, even in follow-ups. Add a [linked ID](../../docs/reading-surface.md#linking-task-pages) in parentheses when it helps the operator act. Omit it otherwise. Use `bloon label` for batch title lookup and `bloon view TASK --link` for links. See [Citing tickets to people](../../docs/ai-integration.md#citing-tickets-to-people).

## Choose the route

Resolve bundled links from the physical directory of this skill, following any installation symlink.

| Request | Lead |
|---|---|
| Show a task, open a ticket, list tasks, show the queue, or see what is ready to work on | This skill. Use `bloon read` for terminal reading, `bloon view` to open a local snapshot, `bloon queue list` for queue order, or `bloon ready` to list actionable tasks. `ready` normally excludes tasks focused in other worktrees. |
| Add or edit a task, record a dependency, mark it done, attach a file, or look up a tracker shadow | This skill. Use the task or project selected above. For add or edit, see [Writing a good task](../../docs/writing-a-good-task.md). |
| Start a session or pick up where I left off | [start](../start/SKILL.md) |
| Switch to or load a specific task mid-session | [bloon-resume](../bloon-resume/SKILL.md) |
| Review or clean up the backlog | [triage](../triage/SKILL.md) |
| “Shadow TEAM-123” or “create a shadow for this external issue and prepare a technical brief” | [ready](../ready/SKILL.md), Mode B. A request to find or show an existing shadow stays here and is read-only. |
| Ready, brief and decompose an issue | [ready](../ready/SKILL.md). A combined request hands the verified task to execute in the same turn. For builder handoffs, see [Plan with a strong model and build with a cheaper one](../../docs/workflows.md#plan-with-a-strong-model-and-build-with-a-cheaper-one). |
| Write a technical brief only | [tech-briefing](../tech-briefing/SKILL.md) |
| Execute a task | [execute](../execute/SKILL.md) |

For work that needs success criteria or an epic structure, read [Escorting and structuring work](references/escort-and-epics.md). For a review breakpoint, a possible CLI gap, or an onboarding hint, read [Review and onboarding](references/review-and-onboarding.md). For a requested import from a Markdown task list, read [Migrating a TODO list](references/migrate-todos.md).

## Guard task writes

- When authorized active work begins, run `bloon edit TASK --status in_progress` before working or delegating, including when picking up a queued task. Bloon records the first start time and preserves it through reopen.
- Set worktree focus only on an explicit request or as part of an invoked workflow that authorizes it. Mentions, reads, creation, and task-scoped writes do not authorize focus changes. Pass the ID directly to the command without setting or temporarily swapping focus.
- **Close verified work without asking again, including top-level tasks.** For work the operator authorized, verify each accepted criterion, check required subtasks and confirm that all decisions and sign-offs are resolved. Follow [completion checks and flags](../../docs/commands.md#closing-tasks). Use `bloon done TASK --note "Outcome and evidence" --json` and verify the result. Include session provenance when available and capture authorized follow-ups. Check each task separately before a batch close. A shared note must apply to every task.
- Pause for operator approval if criteria are unmet or unverified, scope was reduced without approval, sign-off is outstanding, or closing would abandon or defer work. Explain the remaining work and decision. Only the operator closes a gate. Closing a shadow leaves the external issue unchanged.
- Closing changes focus only if the completed task owned it. At depth two or deeper, focus can advance to an eligible queue item or sibling, or clear. A substantial child can offer a candidate without activating it. A top-level close clears focus. If choosing what comes next, explain the top suggestion and give up to three alternatives after a top-level close. Wait for the user's choice before focusing a suggested task. See [focus after completion](../../docs/focus-continuity.md#focus-after-completion).
- For epic changes, show the proposed parent, affected children and proposed dependencies. Wait for approval before creating or changing the structure.
- Use a task blocking link or `bloon block` for a hard dependency. Check both links and freeform blockers when deciding if work can start. A tag, description, or comment alone does not block a task. Use comments for progress and context. Update the description when the core intent, approach or constraints change.

## Use the command owner

- [Command reference](../../docs/commands.md) covers task commands, hierarchy, dependencies, queues, comments, hooks and recovery. Use command help for exact flags. See [edit safety](../../docs/edit-safety.md) for tag changes, history and revert. Keep session attribution with captured tasks and completion evidence when the runtime provides it.
- [Reading a task](../../docs/reading-surface.md) covers read, view and explicitly invoked foreground serve. These commands are read-only and never sync. Preserve the distinction between a snapshot and a live page when sharing a link.
- [Attachments](../../docs/commands.md#attachments) covers stored files and their management. Use `bloon attachment add TASK FILE --primary` for the first canonical brief or its replacement. It atomically demotes any prior primary on that task and links the new primary. Use [execute](../execute/SKILL.md) for worker context, the recommended budget and truncation. A raw `bloon attachment dump TASK` uses its CLI default unless the caller passes a budget explicitly.
- **Keep Bloon invisible in external trackers.** Unless the operator explicitly requests disclosure, omit Bloon’s name, task IDs, links and any mention of shadows from external titles, descriptions, comments, attachments and metadata, including drafts. Permission to update an issue alone does not authorize disclosure.
- For external issues, follow [the paired issue example](../../docs/tracker-shadows.md). Enrich the linked Bloon task with technical briefs, data attachments, investigation comments and local subtasks. Keep raw agent output and working notes out of the shared tracker. When asked for a tracker update, summarize verified outcomes and remaining blockers briefly. For separately reviewed changes, propose a checklist with PR links or external subissues when separate ownership or status matters. Keep detailed notes and attachments in Bloon. Stop at a draft unless the operator authorized the specific tracker changes. A PR or a local task change never grants that authorization.
- A tracker shadow lookup only searches. Use [External PM Quick Start](../../docs/external-pm-integration.md#quick-start) for assigned-issue configuration, preview and explicitly authorized creation. [Linking an existing local task](../../docs/commands.md#references) changes its Bloon reference. A write to the tracker requires separate authorization. The tracker remains authoritative for its issue. To attach a reference to an existing local task, use `bloon ref TASK --add "linear:TEAM-123|Meeting automation builder"`.
- For skill installation and source edits, use the [Skills command reference](../../docs/commands.md#skills).
