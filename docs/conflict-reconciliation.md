# Reconciliation

Use this guide to repair display ID collisions in [Valt sync](cloud-sync.md)
or to [recover legacy conflict copies](#recover-legacy-conflict-copies)
from a Dropbox-shared database.

## Identity: UUID is canonical, the friendly id is a label

Each task row carries a `uuid`, and that UUID is the sync key. The friendly id
`{prefix}-{seq}` (for example `pd-142`) is a display label attached to that row.
Valt matches rows across machines by UUID, so two rows are "the same task" only
when their UUIDs match, regardless of what friendly id each machine shows.

## How display-id collisions arise

A display-id collision is one friendly id naming two different tasks (two
different UUIDs). It happens when two machines mint the same `{prefix}-{seq}`
independently. Both start from the same local counter, both allocate `pd-142` for
unrelated work, then sync brings the second row down and the label `pd-142` now
points at two distinct UUIDs.

The UUIDs stay distinct and correct through all of this. Only the human-readable
label is ambiguous.

Local transactions serialize allocation within one SQLite database. See
[Friendly ID allocation and display ID collisions](cloud-sync.md#friendly-id-allocation-and-display-id-collisions)
for the local counter and sync behavior.

## How a running client survives a collision

An automatic pull that meets an incoming friendly id already naming a different
local task (same label, different UUID) skips that row, records the collision,
and continues. It no longer raises, so a single collision cannot wedge automatic
push for the whole fleet. Recorded collisions surface in `bloon cloud status`
under "Display-ID Collisions".

Skip-and-record keeps sync flowing but leaves the ambiguous label in place. Heal
it with `bloon cloud reconcile`.

## Healing collisions: `bloon cloud reconcile`

`bloon cloud reconcile` lists the recorded display-id collisions and renumbers
the local side of each to a free friendly id, then inserts the incoming task at
the contested id. The UUID stays canonical, so the task keeps its identity.

After `bloon cloud status` reports collisions, run
`bloon cloud reconcile` to preview both tasks and the proposed remapping.
Use `--json` for structured results. `--rescan` checks the full remote
corpus for unrecorded collisions and supplies missing incoming payloads
when needed.

After reviewing the preview, run `bloon cloud reconcile --apply` and confirm.
The command makes a consistent SQLite backup before renumbering. Use
`--apply --yes` only after approving noninteractive application.
Run `bloon cloud pull` afterward to pick up newer remote changes and
unblock push.

### Which references follow the renumber

Renumbering the local task from X to Y does not rewrite every X on every row.
A reference to X written on this machine means the local task and moves to Y.
A reference that arrived from the colliding machine means the incoming task,
which is about to hold X, so it stays at X. Rewriting both kinds is how
children pulled from the other machine once ended up under the wrong parent.

The command checks references in `parent_id`, `blocked_by`, descriptions,
`done_when` and comment bodies. Its evidence is `cloud_remote_applied`, the
record of each task row a pull wrote:

| Referencing row | Verdict |
|---|---|
| The renumbered task itself | follows to Y |
| No pull record: written on this machine | follows to Y |
| Still exactly as pulled, and the sender gave the parent's UUID (`parent_id` only) | that UUID decides |
| Still exactly as pulled, with no parent UUID | stays at X |
| Pulled, then edited on this machine | ambiguous |
| Pulled, but the local task also arrived by pull | ambiguous |

A comment follows its task's verdict unless it is still waiting to be pushed
from this machine, which makes it local.

An ambiguous reference stays at X, so it points at the incoming task. The dry
run lists every ambiguous reference with its reason, and so does `--apply`.
Check each one and point it at Y if it meant the local task. `--json` reports
all three groups per collision under `references`.

A `parent_id` that stays at X is moved into the pending-parent journal, keyed
by the incoming task's UUID, before the renumber. Once the incoming task is
inserted, the link resolves to it, and the child keeps its pulled timestamp so
it is not pushed back as a local edit.

Known limits:

- Pull records older than this rule were pruned after each push, so a row
  pulled before then looks local and follows the renumber. Rows pulled after
  this change keep their record.
- A third machine that had the local task can send a reference to X that
  means the local task. A row from it without a parent UUID looks like it came
  from the colliding machine. Rows from current clients carry the parent UUID.
  The "local task also arrived by pull" check catches the common case.
- Aliases are not classified. An alias pointing at X follows the renumber.

### Pulling while a collision is unresolved

The same mix-up can happen before reconcile runs. A pulled child names its
parent by the sender's friendly id, and that id may name a different task
here. Task payloads therefore carry the parent's UUID (`parent_uuid`) beside
`parent_id`, and a pull resolves the parent by UUID first. An older payload
has no `parent_uuid`. When its `parent_id` is a recorded collision, the pull
does not link the child to the local task holding that id. It defers the link
to the remote task skipped at that id. Deferred links wait in
`cloud_pending_parents` and resolve when that task reaches this machine.
Older clients ignore `parent_uuid` and keep resolving by friendly id.

A child whose link is deferred still publishes that parent when it is pushed,
so editing it on this machine never erases the link for its peers.

## Recover legacy conflict copies

Use `bloon merge-conflicts` to recover from a deprecated Dropbox-shared
database. It scans beside the configured database for conflict copies.

1. Pause Dropbox on every machine sharing those files. Stop Bloon writes
   and disable Valt auto-sync with `BLOON_AUTO_SYNC=0` for the recovery
   commands. Confirm the canonical database path and inventory its conflict
   files before proceeding.
2. Keep independent copies of the conflict inputs. Take a complete
   [backup of the canonical database and sibling `files/` directory](design-spec.md#backup-considerations).
3. Run `bloon merge-conflicts` to preview. `--dry-run` makes the default
   explicit and `--json` emits a structured report. Review proposed task
   recovery, friendly ID remapping, status repairs, session recovery,
   suspected duplicates and attachment warnings. The tool reports suspected
   duplicates and keeps them by default. Use `--drop-similar` only after
   reviewing the flagged tasks and choosing to omit them. A newer or wider
   conflict schema can cause a refusal. Resolve the reported mismatch
   before applying.
4. When the preview is acceptable, run `bloon merge-conflicts --apply`.
   It makes a database backup before writing recovered records. By default
   it verifies an archive of the conflict files before removing originals.
   An archive failure leaves originals in place. Use `--no-cleanup` to
   retain originals. If you need to skip archiving, pair `--no-archive`
   with `--no-cleanup` to keep the inputs.
5. Check the recovered task state and run `bloon verify --attachments`.
   Resolve missing external bytes using the matching backup before
   resuming work. For ongoing multi-machine sync, follow
   [Valt setup and initial reconciliation](cloud-sync.md#setup-and-initial-reconciliation).
