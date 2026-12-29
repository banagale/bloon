# Writing a good task

Capture a commitment, follow-up, open investigation or handoff that needs to
survive the session. Keep incidental observations with the work they came from.

## Search before filing

Search the selected project, for example `bloon search "empty export" -p product`.
Try another distinctive phrase, such as `"export header"`, and inspect matching
tasks, including completed ones. With permission, add new evidence or context
to an open task with the same outcome. For a recurrence or distinct outcome,
link to the earlier task and explain what changed. Leave closure and reopening
to an explicit decision.

## Describe the result

Give the title an action, the affected surface and the result. In the
description, state what triggers the problem, what happens now, what should
happen, any constraints, what should still work and how to check it. Label
hypotheses as such. An early idea can be brief. Add [success criteria](task-lifecycle.md#3-defined)
when the outcome is clear, and [split the work](decompose.md#unit-rules) when
results are useful independently or need separate owners, approvals or ordered
landings. Use criteria for checks that prove the same result.

## Choose a priority

- **P0 critical** for immediate disruption, such as a service outage.
- **P1 high** for an important blocker, such as a broken release check.
- **P2 normal** for ordinary planned work, such as the export fix below.
- **P3 low** for work that can wait, such as polishing an optional label.

Use a number or a P-prefixed value, such as `2` or `P2`. If you omit priority,
Bloon uses the configured default, which starts at 2.

## Example

“Fix export” leaves the problem and the result open. If `product` is an
existing project, file the same work with a reproducible case and two checks.

```bash
bloon add "Keep the header when exporting an empty result" -p product --priority 2 \
  --description "Filter a table with id and name columns until zero rows match.
Exporting to CSV currently produces an empty file. Check that the export contains
only the id,name header. Then export the same table without the filter and compare
it with the previous populated CSV to confirm the header and rows are unchanged."
```

The builder can reproduce the missing header and check both the fix and the
populated export.
