# Working with an external issue tracker

If your team tracks work in Linear, one issue can cover several days of
investigation, implementation and review. A **shadow** is the Bloon task
linked to that issue. It gives you and the next agent a place to resume
the work without asking everyone following the issue to read a work log.

Keep the shared outcome, owner and status in Linear. Keep the brief,
decisions, evidence and smaller steps in Bloon. One external issue can
have one shadow and several Bloon subtasks. Those subtasks stay in Bloon.

## One issue and its shadow

A team wants empty CSV exports to work with an importer that expects
column names. Here is the pair halfway through the fix.

### Linear issue

| Field | Example |
|---|---|
| Identifier | `TEAM-123` |
| Title | Keep column headers in empty CSV exports |
| Description | When a filter matches no rows, the CSV is empty and the importer rejects it. Include the selected column names in order for both downloads and scheduled exports. Keep exports with data unchanged. |
| Assignee | Export maintainer |
| Status | In Progress |

### Linked Bloon task

| Field | Example |
|---|---|
| ID | `pd-1` |
| Title | Fix empty CSV downloads and scheduled exports |
| Reference | `linear:TEAM-123` |
| Status | `in_progress` |
| Description | Select the columns name and id, in that order. Apply a filter that matches nothing. Download the CSV and run the same saved export on a schedule. Both files started at zero bytes. The download now contains one line, `name,id`. The scheduled file is still empty. |
| Primary attachment | Engineering brief covering the two export paths and sample files for comparison |
| Comment | The download uses the selected columns. The scheduler still infers them from the first row. Next, pass the saved column order to the scheduled writer. |

**Completion criteria** (`done_when`)

- [behavioral:new] An empty download contains exactly the selected header row in selection order.
- [behavioral:new] An empty scheduled export contains exactly the selected header row in selection order.
- [behavioral:preserve] Exports with matching rows retain their previous headers and data.

**Subtasks in Bloon**

| ID | Task | Status |
|---|---|---|
| `pd-2` | Write the selected columns before streaming download rows | `done` |
| `pd-3` | Pass the saved column order to the scheduled export writer | `in_progress` |

The reference on `pd-1` connects the two records. A returning agent can
read the brief and latest comment, see which path still fails and pick up
`pd-3` without repeating the investigation.

### What goes back to Linear

When the team needs an update, summarize the result and any remaining
blocker or decision. Here is a progress comment for the example above.

> Empty downloads now include the selected headers. Scheduled exports still
> produce an empty file. That fix is in progress.

After both paths pass verification, the closing comment can be just as short.

> Verified that empty downloads and scheduled exports keep the selected
> headers in order. Exports with data are unchanged.

Keep investigation logs, local IDs, draft designs and intermediate checks
in Bloon. Review the summary for details that should stay local. Posting
a comment or changing the external status requires separate authorization.
Completing the Bloon task does neither.

## Ask an agent to work with the pair

- **Find it.** “Find the shadow for TEAM-123” only looks up the linked task.
- **Prepare it.** “Shadow TEAM-123 and prepare a technical brief” uses
  `/ready --ref linear:TEAM-123` to reuse or create the linked task, prepare
  the brief and define the work. It leaves Linear unchanged.
- **Draft an update.** “Draft a two-sentence Linear update for TEAM-123
  from the verified work on its shadow” produces text for review.

See [External PM integration](external-pm-integration.md#quick-start) for
tracker setup, lookup and creation commands.
