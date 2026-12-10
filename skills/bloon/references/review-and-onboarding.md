# Review, command errors and onboarding

## Periodic review

Offer a quick review at a breakpoint after at least three tasks have been completed since the last review, or at a task switch after about 45–60 minutes. If timing is unreliable, use the completed-task count. Never interrupt an active task for this.

If the user agrees, check `bloon ready` and `bloon blocked` for the selected project. Report how many are ready and blocked, and call out overdue items. Suggest changes for stale work. Use `bloon audit` only after heavy task churn. Hand a backlog cleanup request to [triage](../../triage/SKILL.md).

After a decline, wait for three more completions or about an hour and offer it only at a breakpoint. After two declines in a session, suppress further prompts unless the user asks for triage.

## Command errors and genuine gaps

Check the command's `--help` and the [command reference](../../../docs/commands.md) before suggesting a missing feature. For example, `bloon list --limit 5` already bounds the list. Correct typos and use documented equivalents. For a missing task, search for the intended task. For an unknown project, verify project selection before proposing setup. If an edit refuses to replace tags, use its suggested additive edit or get authorization for replacement.

For a genuine, generally useful gap, search the relevant project backlog with `bloon search "option-name" -p project` before suggesting it. Explain the observed behavior, desired operation and reason using neutral examples. Skip one-off needs and duplicates. Create a suggestion task only if requested.

## Onboarding hints

Read `task.onboarding` from the project configuration. Honor `false` until the user changes it or explicitly asks to re-enable hints. `true` enables hints. `auto`, the default, enables them for newly registered projects until the user demonstrates fluency in the session or asks for less explanation. Unprompted use of `queue set`, `focus` or `done --note` demonstrates fluency.

If enabled, give at most one next-step hint per assistant turn and never repeat the same hint consecutively. After creating a task, suggest a subtask or queue when useful. After closing one, suggest checking the queue or ranked options. At session start without focus or a queue, suggest ranked candidates or setting an ordered queue.
