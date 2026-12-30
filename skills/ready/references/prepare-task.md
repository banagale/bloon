# Prepare and verify a Bloon task

Complete target resolution and any required brief review before making task changes. Reuse sound existing inputs. Use the canonical task ID on every command.

## Changes to accepted work

Compare the proposed changes with the current task, accepted brief and supporting evidence before writing. Apply the same checks to each affected subtask.

- **Fill a missing verification tag** when the accepted material already establishes that exact obligation. For example, an explicit requirement to check a layout visually can take `[manual]`. If the check could be manual or automated and the choice is unresolved, ask. Preserve existing tags, bullet text and order.
- **Fill a missing canonical task reference** when an existing relationship or a resolved alias identifies one task. Use the canonical ID from `bloon show <id> --json`. Keep the reference in Bloon, outside the accepted wording. Do not infer a new relationship from similar titles or replace a conflicting reference.
- **Get confirmation** for any addition, removal, reordering or rewording of accepted criteria, even within scope. Also ask before changing how a result must be proved, removing evidence, reopening work or deleting any task. Show the proposed difference and its effect. If a batch mixes corrections with these changes, pause before writing the batch.

For automatic corrections, update only the missing information, read it back and report what changed. Verify that status, evidence and accepted text are intact. On a completed task, stop here even if nothing needed correction. A preparation or execution request alone does not authorize reopening.

## Create or enrich

An existing task keeps its project. For a new task, prefer a project explicitly named by the user. Otherwise use cwd detection via `project-config.yaml` by leaving off `-p`, unless the repo's AGENTS.md routes this domain to another project. Confirm the destination with `bloon project list --json` before passing `-p`. Never pass an unknown project to `bloon add`; it would register it. If the domain is genuinely ambiguous and the choice is safe to make, report the chosen project and why.

- Mode A without a task: `bloon add "<short problem title>"`.
- Mode B after successful exact-ref lookup finds no shadow: `bloon add "Shadow: TEAM-123 <short title>" --ref linear:TEAM-123`.
- Mode C or a unique exact shadow: enrich the existing task. Do not create a duplicate.

Capture the resulting ID. For a new or replacement brief, explicitly select it with `bloon attachment add <task-id> /tmp/<slug>-briefing.md --primary`. Report a replacement. The older attachment is demoted and stays attached.

For a new definition, copy the brief's tagged behavior list, classifying untagged older bullets by the canonical modes linked from [Ready](../SKILL.md#brief-review-and-prepare). For an existing definition, apply [the accepted-work checks](#changes-to-accepted-work). If a material decision is still pending, pause before changing the task. For a new or changed definition, write the tagged block to a file and run `bloon edit <task-id> --done-when @/tmp/<slug>-done-when.md` to preserve multiline text.

## Plan the work units

Read `bloon decompose <task-id> --json`, with `--refresh` when subtasks exist. If the brief and criteria still fit and the applied plan covers them, keep it and proceed to verification.

For a new or changed plan, write `/tmp/<slug>-plan.json` from the coaching packet and the selected brief's plan section. Use the packet's current `items_hash` as `basis.items_hash`. When a design seat proposed the plan, keep its units and only fill that hash. Group by deliverable, assign each item exactly once to a unit or `parent_items`, name each unit's `kind`, wire real dependencies and include `sections`, `files`, `commands` and `proof`. Use gate units for operator decisions and `conditional` for units waiting on an unmade decision. See [unit rules](../../../docs/decompose.md#unit-rules) and [gate units](../../../docs/decompose.md#gate-units).

1. Preview with `bloon decompose <task-id> --units @/tmp/<slug>-plan.json --json`. Fix refusals and address warnings.
2. With existing subtasks, add `--refresh` to preview and apply. Preserve stable unit keys or explicitly map existing subtasks. Follow [refresh confirmation](#refresh-confirmation) before applying.
3. Run the validated plan command with `--execute`. Read back affected tasks and report the changes. Verify that automatic corrections preserved status, accepted wording, scope, verification obligations and evidence.

A standalone Mode A or B request for a new small task with a few criteria that are already steps on one edit surface can omit units. Record the reason with `bloon comment <task-id> "No work units: <reason>"`. Make this scope judgment directly. The coaching packet's `small_task` flag also requires no primary, and Ready always attaches one.

## Refresh confirmation

`--confirm` covers the entire [refresh](../../../docs/decompose.md#refresh). Compare the proposed plan and preview with the current tasks and their accepted evidence. Check every entry in `needs_confirm` and every entry in `deleted`, including open tasks the CLI does not flag. Check the rest of the batch for changes to accepted work.

- **Automatic confirmation.** If `needs_confirm` is nonempty and every protected change passes the [missing tag or reference checks](#changes-to-accepted-work), Ready may add `--confirm` to the verified `--execute` command without asking the operator. For example, two protected rewrites that only add already-established verification tags qualify.
- **Operator confirmation.** If any change is substantive, ambiguous or unverifiable, stop before applying the batch. Show the differences and obtain approval for that exact refresh. One changed proof obligation or one deletion rules out automatic confirmation, even alongside permitted corrections.

A label such as `rewrite done_when` alone is insufficient. Compare the actual before and after values. Check generated descriptions and task tags too, since the preview omits them. If the plan or underlying tasks change, preview and assess again. Omit `--confirm` when the CLI does not require it.

## Verify from persisted state

- Run `bloon attachment dump <task-id>`. Check the manifest and confirm a non-empty definition with exactly one verification-mode tag per bullet. From `bloon show <task-id> --json` or the coaching packet, check that the intended attachment is the primary. Read `bloon attachment show <hash>` and verify the complete brief, including its plan and final tagged behavior list. If the dump abbreviates the primary, use the exact attachment read for content and the manifest for its load status. Compare the saved criteria to the expected block, including any agreed changes or preserved existing bullets.
- Run `bloon decompose <task-id> --refresh --json`. Check the persisted `last_plan.version`, that every current item is assigned exactly once across applied units and `parent_items`, that the unit kinds fit, and that each planned unit still has its subtask. Use `bloon subtasks <task-id> --json` or the packet's `subtasks` to check live children and identify the ready set and gates. A successful preview alone is insufficient.
- For the standalone exception, verify the recorded reason instead of requiring plan coverage. Fix failed checks before declaring preparation complete or starting a requested Execute handoff.
