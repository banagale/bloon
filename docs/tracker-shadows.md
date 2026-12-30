# Working with an external issue tracker

A **shadow** is a Bloon task linked to an external issue. Use it to enrich
the issue with the technical detail you need to solve the problem. Attach
an engineering brief, sample data and verification results. Record what you
tried, which explanations you ruled out and why you chose a particular fix.
Decompose the work into local subtasks as the investigation develops.

Someone following the Linear issue may need just the outcome, a blocker
or an important decision.

Pasting a whole brief, raw agent output or a stream of progress notes into
the issue can look like AI slop and bury the updates your colleagues and
their agents need.

Context can get lost between conversations or buried in a long thread.
Like a standalone Bloon task, a well-kept shadow lets a fresh agent pick up
the work midway without having to find and interpret past conversations.

**Important: Keep Bloon invisible in the external tracker unless the operator explicitly requests disclosure.**

Omit Bloon’s name, task IDs, links and any indication that a shadow exists from issue titles, descriptions, comments, attachments and metadata. Authorization to update an issue does not authorize disclosure of Bloon or its shadow issues.

Keep the link in Bloon. Before sharing a draft or posting an update, check link text, URLs, filenames, labels and hidden fields for local references.

## One issue and its shadow

A team wants empty CSV exports to work with an importer that expects
column names. Here is the pair halfway through the fix.

### Linear issue

| Field | Example |
| ----- | ------- |
| Identifier | `TEAM-123` |
| Title | Keep column headers in empty CSV exports |
| Description | When a filter matches no rows, the CSV is empty and the importer rejects it. Include the selected column names in order for both downloads and scheduled exports. Keep exports with data unchanged. |
| Assignee | Export maintainer |
| Status | In Progress |

### Linked Bloon task

| Field | Example |
| ----- | ------- |
| ID | `pd-1` |
| Title | Fix empty CSV downloads and scheduled exports |
| Reference | `linear:TEAM-123` |
| Status | `in_progress` |
| Description | Select the columns name and id, in that order. Apply a filter that matches nothing. Download the CSV and run the same saved export on a schedule. Both files started at zero bytes. The download now contains one line, `name,id`. The scheduled file is still empty. |
| Primary attachment | Engineering brief comparing where the download and scheduler get their column names, with the proposed fix and verification plan |
| Other attachments | A sample table, the saved filter, both CSV outputs and a populated export for comparison |
| Investigation comment | Both paths return zero rows for the same filter. Removing the filter restores the expected columns. The saved selection still contains both names, so the filter did not erase it. |
| Implementation comment | The download uses the selected columns. The scheduler still infers them from the first row. Next, pass the saved column order to the scheduled writer. |

**Completion criteria** (`done_when`)

- [behavioral:new] An empty download contains exactly the selected header row in selection order.
- [behavioral:new] An empty scheduled export contains exactly the selected header row in selection order.
- [behavioral:preserve] Exports with matching rows retain their previous headers and data.

**Subtasks in Bloon**

| ID | Task | Status |
| --- | ---- | ------ |
| `pd-2` | Write the selected columns before streaming download rows | `done` |
| `pd-3` | Pass the saved column order to the scheduled export writer | `in_progress` |

The reference on `pd-1` connects the two records. A returning agent can
read the brief and latest comment, see which path still fails and pick up
`pd-3` without repeating the investigation.

### What goes back to Linear

Every change to the external tracker requires operator authorization.
This includes posting a comment, editing a description, checking a box,
adding a PR link, changing status and creating or updating a subissue.
Preparing a shadow or publishing a PR grants no tracker permissions.
Without authorization for the proposed change, stop at a draft.

When the team needs an update, summarize the result and any remaining
blocker or decision. Here is a progress comment for the example above.

> Empty downloads now include the selected headers. Scheduled exports still
> produce an empty file. That fix is in progress.

After both paths pass verification, the closing comment can be just as short.

> Verified that empty downloads and scheduled exports keep the selected
> headers in order. Exports with data are unchanged.

Keep investigation logs, local IDs, draft designs and intermediate checks
in Bloon. Review the summary for details that should stay local. Completing
the Bloon task leaves the external issue unchanged.

### When each subtask has its own pull request

If the team needs to review or coordinate separate changes, share the
breakdown too. Choose the smallest update that answers their question.

**Use a checklist in the issue description** when one person owns the
outcome and reviewers need to find each PR. Keep the original description
and add a section like this to `TEAM-123`.

```markdown
**Pull requests published**

- [x] Empty downloads keep their headers — [PR 41](https://example.test/repo/pull/41)
- [ ] Scheduled exports keep their headers
```

With operator approval, link the second PR and check its box when it opens.
Here a check means the PR is available for review. If the team's checklist
tracks merged work, add the link when the PR opens and wait for the merge
to check the box.

**Use Linear subissues** when each change needs its own owner, status or
dependency. For the same work, the team could use these children of
`TEAM-123` instead of a checklist.

| Linear subissue | Status | Review |
| --------------- | ------ | ------ |
| `TEAM-124` Keep headers in empty downloads | Done | PR 41 (merged) |
| `TEAM-125` Keep headers in scheduled exports | In Progress | Awaiting PR |

In Bloon, add the external reference to each corresponding subtask.
Leave the reverse link out of Linear.
Check for existing entries before adding any. Share only the outcome,
coordination details and PR links. Leave the briefs, sample files,
investigation comments and other attachments on the Bloon subtasks.

Draft the proposed checklist or subissues for review unless the operator
has authorized those specific tracker changes. Permission to post a
progress comment alone does not cover editing the description or creating
subissues.

## Ask an agent to work with the pair

- **Find it.** “Find the shadow for TEAM-123” only looks up the linked task.
- **Prepare it.** “Shadow TEAM-123 and prepare a technical brief” uses
  `/ready --ref linear:TEAM-123` to reuse or create the linked task, prepare
  the brief and define the work. It leaves Linear unchanged.
- **Draft an update.** “Draft a two-sentence Linear update for TEAM-123
  from the verified work on its shadow” produces text for review.
- **Share the breakdown.** “Draft a PR checklist for TEAM-123 from its
  Bloon subtasks” prepares a description edit for review.

See [External PM integration](external-pm-integration.md#quick-start) for
tracker setup, lookup and creation commands.
