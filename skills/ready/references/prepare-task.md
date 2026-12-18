# Prepare and verify a Bloon task

Complete target resolution and any required brief review before making task changes. Reuse sound existing inputs. Use the canonical task ID on every command.

## Create or enrich

An existing task keeps its project. For a new task, prefer a project explicitly named by the user. Otherwise use cwd detection via `project-config.yaml` by leaving off `-p`, unless the repo's AGENTS.md routes this domain to another project. Confirm the destination with `bloon project list --json` before passing `-p`. Never pass an unknown project to `bloon add`; it would register it. If the domain is genuinely ambiguous and the choice is safe to make, report the chosen project and why.

- Mode A without a task: `bloon add "<short problem title>"`.
- Mode B after successful exact-ref lookup finds no shadow: `bloon add "Shadow: TEAM-123 <short title>" --ref linear:TEAM-123`.
- Mode C or a unique exact shadow: enrich the existing task. Do not create a duplicate.

Capture the resulting ID. For a new or replacement brief, explicitly select it with `bloon attachment add <task-id> /tmp/<slug>-briefing.md --primary`. Report a replacement. The older attachment is demoted and stays attached.

For a new definition, copy the brief's tagged behavior list, classifying untagged older bullets by the canonical modes linked from [Ready](../SKILL.md#brief-review-and-prepare). For an existing definition, preserve accepted wording and order. Only add missing tags or necessary in-scope bullets and show a before/after. Obtain agreement before dropping or rewording any accepted bullet. If a material decision is still pending, pause before changing the task. For a new or changed definition, write the tagged block to a file and run `bloon edit <task-id> --done-when @/tmp/<slug>-done-when.md` to preserve multiline text.

## Plan the work units

Read `bloon decompose <task-id> --json`, with `--refresh` when subtasks exist. If the brief and criteria still fit and the applied plan covers them, keep it and proceed to verification.

For a new or changed plan, write `/tmp/<slug>-plan.json` from the coaching packet and the selected brief's plan section. Use the packet's current `items_hash` as `basis.items_hash`. When a design seat proposed the plan, keep its units and only fill that hash. Group by deliverable, assign each item exactly once to a unit or `parent_items`, name each unit's `kind`, wire real dependencies and include `sections`, `files`, `commands` and `proof`. Use gate units for operator decisions and `conditional` for units waiting on an unmade decision. See [unit rules](../../../docs/decompose.md#unit-rules) and [gate units](../../../docs/decompose.md#gate-units).

1. Preview with `bloon decompose <task-id> --units @/tmp/<slug>-plan.json --json`. Fix refusals and address warnings.
2. With existing subtasks, add `--refresh` to preview and apply. Preserve stable unit keys or explicitly map existing subtasks in the plan. Report the previewed changes before applying. If `needs_confirm` lists protected changes, pause and obtain user approval before applying with `--confirm`. If the plan changes after preview, preview again before applying. See [refresh](../../../docs/decompose.md#refresh).
3. Re-run the validated plan command with `--execute` to persist it.

A standalone Mode A or B request for a new small task with a few criteria that are already steps on one edit surface can omit units. Record the reason with `bloon comment <task-id> "No work units: <reason>"`. Make this scope judgment directly. The coaching packet's `small_task` flag also requires no primary, and Ready always attaches one.

## Verify from persisted state

- Run `bloon attachment dump <task-id>`. Check the manifest and confirm a non-empty definition with exactly one verification-mode tag per bullet. From `bloon show <task-id> --json` or the coaching packet, check that the intended attachment is the primary. Read `bloon attachment show <hash>` and verify the complete brief, including its plan and final tagged behavior list. If the dump abbreviates the primary, use the exact attachment read for content and the manifest for its load status. Compare the saved criteria to the expected block, including any agreed changes or preserved existing bullets.
- Run `bloon decompose <task-id> --refresh --json`. Check the persisted `last_plan.version`, that every current item is assigned exactly once across applied units and `parent_items`, that the unit kinds fit, and that each planned unit still has its subtask. Use `bloon subtasks <task-id> --json` or the packet's `subtasks` to check live children and identify the ready set and gates. A successful preview alone is insufficient.
- For the standalone exception, verify the recorded reason instead of requiring plan coverage. Fix failed checks before declaring preparation complete or starting a requested Execute handoff.
