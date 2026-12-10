# Load and verify a selected task

## Read task metadata and full Markdown

Use `BLOON_AUTO_SYNC=0 bloon context "$TASK_ID" --json` when linked tracker lookups
are authorized. Otherwise, or if context fails, use
`BLOON_AUTO_SYNC=0 bloon show "$TASK_ID" --json` or the validated show data from preflight.
With `context`, read the fields under `task`, and `comments` and `external` at the top
level. With `show`, read flat task metadata including top-level comments and refs.
Use show or preflight data for subtasks and typed blocker links, which context omits. If metadata cannot be
loaded, report the error and stop before setting focus. Report degraded context when
an attempted lookup fails.

```bash
TASK_DIR=$(mktemp -d "${TMPDIR:-/tmp}/bloon-resume.XXXXXX") &&
    bloon read "$TASK_ID" --markdown > "$TASK_DIR/task.md"
```

Read the saved file in bounded chunks through EOF, beyond the first tool response.
Report a failed task read. Inspect `BLOON_AUTO_SYNC=0 bloon attachment list "$TASK_ID" --json`
for `label: "primary"`. Check that the Markdown contains actual content before counting
a primary as loaded. A heading or availability notice is insufficient.

- If a primary is listed but its content is absent from the Markdown, set
  `PRIMARY_HASH` to its listed hash. Save it with
  `BLOON_AUTO_SYNC=0 bloon attachment show "$PRIMARY_HASH" > "$TASK_DIR/primary"`
  and read the saved file through EOF using the reader appropriate to its file type.
  If loading fails, report the filename, owner and error.
- If attachments exist and none is primary, include the notice below in the summary
  even if an ancestor's brief loads. `FILE` can be the original file or a copy
  recovered with `bloon attachment export HASH DEST`.

  > {task ID} has attachments ({filenames}) but no primary brief. Mark one primary with `bloon attachment add {task ID} FILE --primary`.

- If the attachment list is empty, skip the notice.

Record the filename and owning task ID when a brief loads. Report a failed
task read or attachment lookup explicitly. A failed list or retrieval cannot
establish that there is no primary. If retrieval fails for a known primary, stop
the search at its owner and report the gap.

## Parent and nearest ancestor brief

If the task has a `parent_id`, use `BLOON_AUTO_SYNC=0 bloon show "$PARENT_ID" --json`.
Note the parent's title, done_when, and status. This helps understand where the current task fits in the bigger picture.

If the opened task has no primary, check the immediate parent's attachments
with `BLOON_AUTO_SYNC=0 bloon attachment list "$PARENT_ID" --json`. If there is no primary, follow
the parent's `parent_id` using the same two commands until you find the nearest
primary or reach the root. Load that primary by hash using the saved-file procedure.
Report when there is no local or ancestor primary. Report an incomplete search as
such if a parent or attachment lookup fails.

## Related instructions

If there are subtasks, a parent, or queue membership, read the general Bloon and
Execute entries for context. Reuse the queue rows from preflight or Start, and
check the selected project's queue if an explicit switch crosses projects. Use
`bloon skills list --json` and resolve each matching `skills[].path` directory, then open its physical
`SKILL.md` before following relative links. The sibling entries are
[general Bloon](../../bloon/SKILL.md) and [Execute](../../execute/SKILL.md). Skip
additional skill reads for a simple standalone task. Record which instructions
you loaded in the summary. Reading Execute grants no consent to run it.

## Build and verify a runtime work list

Extract completion criteria, latest comments and checkpoints, blockers, references,
implementation notes, and available external issue data. Split criteria at
zero-indent `- `, `* `, or numbered list markers. Keep indented sub-bullets with their
parent item and ignore fenced code when splitting.

- Use the runtime's actual task or plan tool. In Claude Code use `TaskCreate` for each
  item, then `TaskUpdate` for status. In Codex, use the native task or plan tool if
  exposed. A displayed Markdown list alone does not fulfill the runtime-list step.
- Mark an item completed only with explicit evidence, such as a checked box, a
  `DONE:` marker, or a comment explicitly recording its completion. Leave other
  items pending. Report completed/total when supported by evidence and report
  progress unknown when evidence is absent.
- If criteria are absent, synthesize actionable items from the title and notes,
  available parent criteria, or a plan recorded in comments. Always create at
  least one item. As a last resort use “Complete: {task title}”.
- Mark the first incomplete item in progress and use it as the next action. If
  none remains, report that without marking the Bloon task done. Verify the list
  with the tool's readback or returned state. If the runtime lacks the capability
  or the tool fails, report that outcome and present the available next action as
  text. Do not claim a runtime list was created.
