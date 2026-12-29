# Decompose: coach, then validate and apply a work-unit plan

`bloon decompose` turns a task's `done_when` into subtasks. It works like a skill activation
followed by deterministic checks: bloon coaches the calling agent, the agent decides how the
items group into work units, and bloon validates the plan, previews it and applies it.

The split follows bloon's core rule: bloon stores intent (`done_when`), AI generates execution
(subtasks). Grouping items into units is a judgment call, so the agent makes it. Coverage,
dependencies and size are mechanical, so bloon checks them.

## The flow

```bash
bloon decompose pd-1 --json                                   # 1. coaching packet
# 2. the agent writes /tmp/pd-1-plan.json from the packet
bloon decompose pd-1 --units @/tmp/pd-1-plan.json             # 3. validate and preview
bloon decompose pd-1 --units @/tmp/pd-1-plan.json --execute   # 4. apply
```

| Invocation | What it does |
|---|---|
| `bloon decompose ID` | Coaching packet (text; `--json` for agents). Creates nothing. |
| `--refresh` (no plan) | The packet in refresh mode: who owns each item, what changed since the last applied plan. |
| `--units @plan.json` | Validates the plan and previews it. Refusals exit 1 and change nothing. |
| `--units @plan.json --execute` | Creates the subtasks, links and closing subtasks, and attaches the plan. |
| `--units @plan.json --refresh --execute` | Re-plans onto existing subtasks. |
| `--confirm` | Lets a refresh rewrite or delete in-progress or done subtasks. |
| `--per-item [--execute] [--refresh]` | One subtask per item, as before. For small, step-shaped tasks. |
| `--define '- A\n- B'` | Sets `done_when` first, then continues in the chosen mode. |

A bare `--execute`, with neither `--units` nor `--per-item`, is refused. Creating subtasks takes
an explicit plan or an explicit per-item choice, never a default.

A task with no `done_when` still gets the needs-definition guidance (captured or research
phase, with the next steps).

## The coaching packet

The packet holds everything the agent needs to plan, in text or `--json`:

- **Items**, each with a stable ID (`i-` plus six hex characters), its index, its
  verification-mode tag, and hints (`heading-like`, `non-work`, `vague`) for lines that are
  probably not work. `items_hash` identifies the whole item set.
- **The brief**: the primary attachment, the line of its `Implementation Plan` (or
  `Diagnostic Plan`) heading, and the command to read it.
- **Existing subtasks** with status, origin (`plan`, `closing` or `manual`), unit key and the
  items each owns.
- **The last applied plan** and, in refresh mode, the changes since: new items, removed items,
  likely rewordings with their previous owner, and items no unit covers.
- **The unit rules**, the kinds, the closing subtask candidates, the plan schema, a worked
  example and the submit commands.

### Stable item IDs

An item's ID is a hash of its text after normalization. Bullet style (`-`, `*`, `1.`),
checkbox state, emphasis markers, whitespace, case and trailing punctuation do not change it;
words do. Identical items get `-2`, `-3` suffixes. The stable ID is what refresh matches on,
so a reformatted `done_when` keeps its plan.

## Unit rules

The packet repeats these; the bloon, execute and ready skills tell agents to follow them.

1. **One deliverable per unit**, which a fresh agent session can pick up, land and verify: a few
   hours to a day of work for a strong implementer.
2. **One concern per unit.** Items about the same problem belong together: its new behavior,
   what must be preserved, its manual check, its recon. Two independently fixable problems never
   share a unit, even on the same surface, so a hard or poorly defined one stays visible and its
   cost can be seen.
3. **Not finer than a deliverable.** No unit for a single check that only makes sense beside its
   neighbor, or for a heading, a constraint, a non-goal or a follow-up note.
4. **Slice from the brief's Implementation Plan** when there is one.
5. **Cover every item exactly once.** Each item goes in one unit, or in `parent_items` when it is
   an integration or close-out criterion that no single unit can satisfy. The parent's
   `done_when` keeps every item; it remains the acceptance contract.
6. **Copy items verbatim.** Unit-only criteria (`extra_done_when`, tagged) cover work the brief
   implies but does not list: rollout per host, end-to-end proof, cleanup, sibling-repo pointers.
7. **Name units by outcome.** Prefixes like `Recon:` and `Rollout:` are fine; an acceptance
   sentence is not a title.
8. **Wire every real dependency** so the ready set is exactly what can start in parallel, and
   order units that touch the same files.
9. **A decision the operator owns is a gate unit**; work waiting on an unmade decision is
   `conditional`.
10. **Recon gets a unit only for an open question** the brief did not settle.
11. **Record reality**: landed or running work starts `done` or `in_progress` with evidence.
12. **Re-plan without throwing out work**: keep unit keys so landed work stays on its subtask.
13. **Small, step-shaped tasks** use `--per-item`, or no subtasks.
14. **One-unit plans** can often stay as one task with its `done_when` criteria. Applying a
    one-unit plan adds new closing subtasks only when the project config sets a closing list.

## Plan schema

```json
{
  "task": "pd-1",
  "basis": {"items_hash": "<from the packet>"},
  "parent_items": ["i-7c1e0a"],
  "units": [
    {
      "key": "store",
      "title": "Record store: schema and ordered replay",
      "kind": "implementation",
      "items": ["i-91b0aa", "i-a442bc"],
      "extra_done_when": ["[manual] The store runs on a fresh host"],
      "blocked_by": ["recon", "pd-40"],
      "blocks": ["pd-77"],
      "files": ["src/example/store.py"],
      "sections": ["Implementation Plan"],
      "commands": ["uv run pytest tests/test_store.py"],
      "proof": "tests/test_store.py passes",
      "gate": false,
      "needs_brief": false,
      "conditional": null,
      "status": "open",
      "evidence": [],
      "existing": null,
      "description": null
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `basis.items_hash` | Required. The `items_hash` from the packet the plan was built on. |
| `parent_items` | Item IDs the parent keeps. |
| `key` | Required. Plan-local handle that `blocked_by` refers to; refresh matches on it. |
| `title` | Required. The outcome. |
| `kind` | Required. `research`, `design`, `implementation`, `rollout`, `verification`, `docs`, `operator` or `review`. Aliases: `recon`, `build`, `proof`, `decision`, `gate` and a few more. |
| `items` | Item IDs (or 1-based item numbers) the unit delivers. |
| `extra_done_when` | Unit-only criteria, each with a verification-mode tag. |
| `blocked_by` | Unit keys or task IDs, inside or outside the tree. |
| `blocks` | Task IDs outside the tree that wait on this unit. |
| `files` | Files the unit touches. Used for the shared-file check and the start context. |
| `sections`, `commands`, `proof` | Start context and proof, written into the subtask description. |
| `gate` | Only the operator closes the unit. Defaults to true for kind `operator`. |
| `needs_brief` | The unit becomes a child issue that gets its own brief and its own decomposition. |
| `conditional` | Why the unit waits on a decision not yet made. |
| `status`, `evidence` | Existing progress: `open`, `in_progress` or `done`, with commits or report paths. |
| `existing` | The subtask this unit maps to (refresh, or adopting hand-made subtasks). |
| `description` | Optional summary placed above the generated description. |

Unknown fields are reported as warnings and ignored.

## Validation

### Refusals

A refused plan exits 1, prints every problem, and changes nothing. Under `--json` the error
document on stderr carries `errors` and `warnings` lists with a `code` each.

| Code | When |
|---|---|
| `uncovered_item` | An item is in no unit and not in `parent_items`. |
| `item_covered_twice` | An item is in two units, or in a unit and `parent_items`. |
| `dependency_cycle` | Units block each other in a cycle, including through existing `blocks` links between outside tasks. |
| `dangling_link` | A `blocked_by`, `blocks` or `existing` names no unit key and no task (or `existing` is not a subtask). |
| `unit_without_done_when` | A unit has no items and no `extra_done_when`. |
| `stale_items` | `basis.items_hash` is missing or does not match, or the plan names an item that no longer exists. |
| `schema` | The plan is malformed: a missing key or title, an unknown kind or status, a duplicate key. |

### Warnings

Warnings show in the preview; `--execute` still applies. The thresholds come from regroupings the
operator accepted, which ran at 0.12 to 0.31 units per item; rejected per-bullet splits ran at
about 1.0.

| Code | Threshold |
|---|---|
| `single_unit` | The plan has exactly one unit. Consider keeping one task with its `done_when` criteria. |
| `fragmented` | 10 or more items and more than 0.5 units per item, or more than half the units hold exactly one item. |
| `oversized_unit` | A unit holds more than 12 items. |
| `wide_fanout` | More than 12 units directly under the parent. |
| `unordered_shared_file` | Two units list the same file and neither blocks the other, directly or transitively. |
| `untagged_item` | An item or unit-only criterion has no verification-mode tag. |
| `research_blocks_nothing`, `gate_blocks_nothing` | A research or gate unit holds nothing back. |
| `status_without_evidence` | A unit starts `in_progress` or `done` without evidence. |

No check can tell that one unit mixes two concerns. The unit rule and the agent's judgment carry
that, and the preview lists each unit's items so a reviewer can see the mix.

## Applying a plan

With `--execute`, bloon:

- creates one subtask per unit, with the unit's items copied verbatim as its `done_when`, then
  its unit-only criteria;
- writes a description naming the unit, its kind, the brief, its start context (brief sections,
  files, commands), its proof, and any gate, conditional or needs-brief note;
- tags each subtask with the parent's tags plus `unit`, its kind, and `gate`, `needs-brief` or
  `conditional` where they apply;
- wires `blocks` links from `blocked_by` and `blocks`, including to issues outside the tree;
- records `in_progress` and `done` units with an evidence comment (a unit created done releases
  its dependents, as any completed blocker does);
- adds eligible closing subtasks once at the parent, blocked by every unit;
- attaches the submitted plan plus an `applied` record (version, item set, unit-to-subtask map,
  closers, links) as `decompose-plan-vN.json` with label `decompose-plan`;
- adds a comment on the parent summarizing the apply.

It prints a table of id, unit, kind, title, items, blockers, wave and readiness, followed by the
parallel waves. `--json` carries the same per unit (`subtask`, `action`, `wave`, `ready_now`).

The duplicate guard stays: `--execute` without `--refresh` is refused when the parent already
has pending subtasks other than closing subtasks.

### Closing subtasks

Multi-unit plans can add closing subtasks from project settings, user settings or the built-in
defaults. A one-unit plan adds new closing subtasks only when `project-config.yaml` supplies a
valid `task.decompose.closing_subtasks` list. An empty list adds none. See
[configuration](configuration.md).

Every unit blocks the applicable closers. Each closer uses its optional `kind` field or a kind
inferred from its ID or title prefix (`review`, `documentation` or `docs`). A closer is skipped
when a planned unit has the same kind, so a planned `docs` unit replaces the documentation
closer. The plan reuses an existing closer with the same title prefix and links it to new units.

### Gate units

A gate unit (`gate: true`, the default for kind `operator`) carries the `gate` tag. `bloon done`
refuses to close it without `--operator`, which only the operator passes. Agents prepare what
the operator needs and stop; the units it blocks wait.

### needs-brief and conditional units

A `needs_brief` unit is a child issue that gets its own brief: write it with /tech-briefing or
/ready, attach it `--primary` to that subtask, and decompose it on its own. A `conditional`
unit gets a comment naming the decision it waits on, and agents do not dispatch it until that
decision is made.

## Refresh

Refresh re-plans onto existing subtasks. Run `bloon decompose ID --refresh --json` for the
packet (ownership and changes), update the plan, and submit it with `--units @plan.json
--refresh`.

- Units map onto subtasks by `existing`, or by the same `key` in the last applied plan.
- A mapped open subtask whose title, `done_when` or description changes is updated in place.
- A unit with no mapping creates a new subtask.
- A plan-created open subtask whose unit left the plan is deleted.
- **Manually added subtasks** (in no applied plan and not a closer) are reported and never
  deleted.
- **In-progress or done subtasks** are never rewritten or deleted without `--confirm`. Without
  it, an `--execute` that would touch them is refused and nothing changes. Their status is never
  moved backwards.
- `blocks` links the previous plan created and the new plan dropped are removed.
- Growing from one unit to several creates missing eligible closers and reuses matches.
  Shrinking to one unit keeps applicable existing closers with their IDs, statuses and surviving
  unit links. Missing closers are added only if the project config supplies a valid list.
- The new plan is attached as the next version.

A refresh with nothing to change previews every unit as `keep`.

## Definition-change nudges

bloon prints a one-line nudge when a task's definition changes in a way that should trigger a
re-plan, and never decomposes by itself:

```
Definition changed (done_when items changed (1 added, 1 removed)): run `bloon decompose pd-1 --refresh` to plan or refresh subtasks; changed items are owned by pd-3 (in_progress)
```

| Event | Detected by | Where |
|---|---|---|
| `done_when` first set | no items before, items after | `add`, `edit` |
| Items added, removed or reworded | the stable item IDs differ | `edit` |
| Description first becomes a real definition | 30 or more words where there were fewer | `add`, `edit` |
| Description materially rewritten | more than 20% of lines changed | `edit` |
| Primary attachment added or replaced | a primary hash that was not primary before | `attachment add --primary` |

It stays quiet on typo fixes (an item or line at least 90% or 85% similar to the one it
replaces), formatting changes (bullet style, emphasis, whitespace, case) and status-only edits.
When subtasks exist the nudge suggests `--refresh` and names the units that own the changed
items. For a small task without a brief it adds that `--per-item`, or no subtasks, is fine.
Under `--json` the nudge is a `decompose_nudge` object in the command's output.

The skills add triggers bloon cannot see: a decision recorded (a gate unit closes), a comment
that adds a new problem, and a review that rewrites the tree. They also own the judgment on
description edits below the threshold.

## Per-item mode

`--per-item` creates one subtask per item with clarity markers and appends missing closing
subtasks. Use it for a few items that are already steps. A closing subtask counts as present
when a child has the same normalized title, or, for a title with a colon, the same text before
the colon.

`--per-item --refresh` matches criteria to existing subtasks by normalized title. It adds
missing work and keeps every existing child and its descendants. Both preview and execution
list the preserved child IDs in `preserved` under `--json`. Preview reports predicted IDs in
`will_create`, including IDs for missing closing subtasks. Execution reports the actual IDs
in `created`. Preview leaves the IDs available for other tasks, so intervening task creation
can change the IDs assigned during execution.

## Storage

Decompose adds no tables. Plans are attachments (label `decompose-plan`), unit metadata lives
in subtask tags and descriptions, evidence is comments, and dependencies are `blocks` links, so
all of it syncs through the existing attachment, task, comment and link sync. `bloon attachment
dump` lists plan versions in its manifest but never inlines them.
