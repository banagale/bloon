# Load and plan the selected task

Pass the selected ID and the current worktree root to Bloon Resume's
[Load a selected task](../../bloon-resume/SKILL.md#load-a-selected-task). Pass the already
gathered queue and any known task metadata. Skip explicit-switch queue warnings because
Start has already selected the task and reported the reason.

Carry the user's `--no-focus` opt-out and the checkout's `task.autofocus: false` setting
into the shared loader. Either suppresses automatic focus writes, including `bloon unfocus`.
Still load the task and verify its runtime work list. Do not edit the queue, execute the
task, or silently prepare work units as part of orientation.

Include the shared load result in the checkout summary. If a selected task is only a title
or lacks criteria, report the state and next available action. For explicitly requested task
preparation use [Ready](../../ready/SKILL.md) and follow its definition gate.
