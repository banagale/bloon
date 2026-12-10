---
name: bloon-resume
description: 'Use for "switch to a task" or "load pd-12". Resume a named Bloon task, read its complete brief, build its work list and set focus.'
---

# Bloon Resume

First check `command -v bloon` and resolve the supplied ID. Task IDs work from another checkout. For an explicit `/bloon-resume` without an ID, read this worktree's `current_focus` from `BLOON_AUTO_SYNC=0 bloon status --json`. If there is no focus, ask which ID to resume. If Bloon is unavailable, report that and offer `uv tool install bloon`.

Generic “pick up where I left off” goes to [Start](../start/SKILL.md). A bare read such as “show pd-12” goes to the [general Bloon skill](../bloon/SKILL.md).

## Load a selected task

Use this route for an explicit switch or an already selected task from Start. Resolve skill links from the physical installed `SKILL.md` path (see [the loading reference](references/load-task.md)).

1. Open the selected task with `BLOON_AUTO_SYNC=0 bloon show "$TASK_ID" --json` for preflight or use a matching record from Start. Use the canonical returned ID. If the task is missing or terminal (done or archived), report that outcome before changing focus. Use scoped search for a missing ID or scoped ready work if the user wants alternatives.
2. For an explicit switch, use `BLOON_AUTO_SYNC=0 bloon queue list --json` and, when it has rows, `BLOON_AUTO_SYNC=0 bloon queue next --json` in the invoking worktree. Report any mismatch, a queue with no runnable item, and any open blockers on the requested task. Check legacy `blocked_by` and incoming `blocks` links in `show` metadata, checking linked source status before calling it an open blocker. Preserve queue order and proceed with the requested nonterminal task. Subsequent completion follows [Focus after completion](../../docs/focus-continuity.md#focus-after-completion).
3. Follow [complete task loading](references/load-task.md). Verify that you read the complete task and any selected primary brief or report the precise retrieval problem. Build the actionable runtime list and verify it, including the first incomplete item. Report unavailable task-tool capability accurately.
4. Set focus with `bloon focus "$TASK_ID" --json` from the invoking worktree when authorized. An explicit switch authorizes per-worktree focus unless the user opts out. When called by Start, keep its automatic focus policy. Verify the returned task and worktree and report a failure instead of claiming a switch. Summarize the task, project, priority, status, parent if any, brief provenance or missing/failed material, progress, blockers, references, and next action. Cite tasks using [the citation guidance](../../docs/ai-integration.md#citing-tickets-to-people).

Finish when that summary reflects verified focus and runtime-list results, or reports the exact point where either could not be completed. Loading a task does not start execution.
