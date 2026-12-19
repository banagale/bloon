# Valt cloud sync

<!-- contents:start -->
**Contents**

- [Setup and initial reconciliation](#setup-and-initial-reconciliation)
- [Joining another machine](#joining-another-machine)
- [Normal behavior](#normal-behavior)
- [Content sync](#content-sync)
  - [Catching up on a large backlog](#catching-up-on-a-large-backlog)
  - [Project renames](#project-renames)
  - [Attachments](#attachments)
  - [Edit history stays local](#edit-history-stays-local)
  - [Rolling out to an existing fleet](#rolling-out-to-an-existing-fleet)
- [Machine claims and local focus](#machine-claims-and-local-focus)
- [Friendly-ID allocation and display-id collisions](#friendly-id-allocation-and-display-id-collisions)
- [Offline behavior and retry](#offline-behavior-and-retry)
- [Manual recovery controls](#manual-recovery-controls)
<!-- contents:end -->

Bloon clients configured with Valt synchronize automatically during ordinary
CLI use. Synchronization runs at command boundaries while an eligible
`bloon` command is running.

## Setup and initial reconciliation

Sync needs a [Valt](https://github.com/banagale/valt) server that you host;
Valt's README covers running one. Install Bloon with the Valt client, configure
the server URL and API key, then perform the initial pull explicitly:

```bash
uv tool install bloon --with valt-sync
bloon cloud setup
bloon cloud pull
bloon cloud status
```

Bloon's package metadata does not depend on Valt, so cloud sync stays
optional. Valt's PyPI package is named `valt-sync`; install the Valt client alongside with `--with valt-sync`, and repeat
`--with valt-sync` when you reinstall or upgrade with `--force`. For an editable setup from local
checkouts, use `uv tool install -e . --with-editable /path/to/valt --python 3.13`.
Repeat the `--with-editable` option whenever you reinstall Bloon, or the
reinstalled tool loses cloud sync.

The explicit initial pull is a safety gate. It adopts any existing remote task
rows and content before the client is allowed to push its local database. Once
the database is bootstrapped, automatic sync is enabled whenever the cloud
config contains a server URL and API key.

A machine that already has comments, references, links, aliases or attachments
uploads them once, explicitly, after that pull:

```bash
bloon cloud backfill --dry-run   # counts per kind and attachment bytes
bloon cloud backfill             # paced, resumable, idempotent
```

## Joining another machine

Use the same Bloon revision and local SDK revision as a healthy peer. Keep the
new database local; do not copy a database without its sync state or point it
at a shared folder. Obtain the server URL and API key from the existing fleet
configuration. Different LAN and HTTPS addresses may route to the same server;
verify that routing before treating an address difference as a separate store.

Run the setup and explicit initial pull above before ordinary task commands.
An initially empty database records a push boundary before fetching history,
so historical imports do not become a bulk upload. Local edits made during the
pull remain pending. A pull never advances this boundary for an existing
nonempty database, where doing so could hide unsent work.

Projects are local configuration and are not included in task sync. Their rows
contain machine-specific checkout paths and local allocation counters; syncing
those rows would copy unusable paths and overwrite another machine's counter.
Task rows carry both the project name and friendly ID. Task creation,
`bloon project add`, and `bloon init` recover a missing local registration
from those IDs: one distinct numeric-ID prefix is adopted, and `next_seq` starts
above the highest existing numeric suffix for that prefix. Completed and
archived tasks count too. Nonnumeric IDs do not supply a sequence; mixed
numeric prefixes or no usable IDs require an explicit `--prefix`.

Empty projects have no task IDs to recover from. To register them, or to
resolve ambiguous imported IDs, export registrations from a healthy peer
with automatic sync disabled:

```bash
BLOON_AUTO_SYNC=0 bloon project list --json > /tmp/projects.json
```

Transfer that file to the new machine, then register each project with its exact
name and prefix using `BLOON_AUTO_SYNC=0 bloon project add NAME --prefix PREFIX`.
Do not infer prefixes from names. Prefixes must start with an ASCII letter and
contain only letters and digits; uppercase input is stored lowercase. Set
checkout paths separately on the new machine with `bloon project set-path`.

Commands that consume task data from stdin never prompt for a prefix on that
stream. For a new project without recoverable IDs, supply `--prefix`:

```bash
bloon bulk-add -p product --prefix pd < tasks.json
bloon bootstrap -p product --prefix pd --yes < candidates.json
```

Without a recoverable or explicit prefix, creation fails before writing any
project or task rows. Malformed input is also rejected before registration.
`bootstrap` requires `--yes` for stdin-driven creation; `--dry-run` or `--json`
without `--yes` previews candidates without registration or confirmation.

Finish the local integration and verify it:

```bash
bloon skills install
bloon hooks install
bloon hooks status
bloon cloud status
bloon project list
```

Ensure the CLI is on the login shell PATH. Verify a disposable task can be
created, pulled on another peer, then deleted with the deletion pulled back.
Comments, references, links, aliases and attachments transfer (see
[Content sync](#content-sync)); session history, activity and focus stay local.

If an existing peer reports every task pending, do not blindly push or move its
watermark forward. Back up the live database with SQLite's backup API (a plain
copy can miss WAL changes). Compare local rows with authoritative remote rows
by UUID, friendly ID, content, and `updated_at`, preserving local-only edits and
deletions. Rebuild an empty peer and reapply only verified local changes, or
repair metadata only after proving which rows are already present remotely.
Keep the original backup and any conflict snapshots until recovery is verified.

## Normal behavior

For eligible ordinary commands, Bloon:

1. pulls remote task-row changes before the command when the last automatic
   pull is at least 60 seconds old, then content for up to about two seconds
   (on every command while content is catching up; see
   [Catching up](#catching-up-on-a-large-backlog)); and
2. checks for local changes after a successful command, pushing them immediately
   when task rows, delete tombstones or content changes are pending.

Unconfigured clients do not import Valt, open sync state, or make network
requests. `bloon read`, `bloon view`, and `bloon serve` retain their read-only
behavior and do not trigger sync. The `bloon cloud` command group is also
excluded so its explicit diagnostic and recovery operations cannot recurse.

Task rows, task deletions and task content synchronize. The tables that stay
on one machine, and why, are listed in `src/bloon/sync_registry.py`.

## Content sync

Comments, references, task links, move and rename aliases, attachment links,
project rename records (which carry prefix reservations) and attachment bytes
each travel as their own Valt kind (`comment`, `ref`, `link`, `alias`,
`task_attachment`, `project_rename`, `attachment`, `attachment_chunk`). Valt keys
entries by producer and `source_id` regardless of kind, so every content
`source_id` carries its kind as a prefix. Content refers to tasks by UUID and
is attached to whatever friendly id the task has on the receiving machine.

**Identity.** A comment's sync key is its `sync_id`, never the local
autoincrement id. New comments get a random UUID. Comments written before
content sync get a deterministic id derived from the task UUID, `created_at`
and body, so machines that once shared one Dropbox database agree on the
identity of their shared history and a backfill from each uploads it once.
References, links and attachment links are identified by their natural key
(task UUIDs plus type, value or hash), aliases by their old friendly id, rename records by their `sync_id`, and
attachment bytes by their SHA-256.

**Change tracking.** Database triggers record each changed row in
`sync_outbox`, as the `updated_at` trigger does for task rows; no write path
has to remember to mark anything. Rows applied by a pull are not recorded
back. Deleting a task removes its content locally and on peers through the
task tombstone; those cascade deletes are not journaled separately.

**Streams and cursors.** Attachment bytes and content rows have separate
pull streams, each with its own cursor. They are separate from the
task cursor, so a machine upgrading from a task-only client starts them at 0
and receives content that peers pushed while it was still on the old
version. Content that arrives before its task, its attachment bytes or all of
its chunks waits in `cloud_pending_content` and is applied on a later pass.
Content for a task known to be deleted is dropped. A machine's first content
pull scans the task stream once for old tombstones so it can tell the two
apart.

**Backfill.** Upgrading never queues existing history. `bloon cloud backfill`
does, after `bloon cloud pull`, and pushes it with the same pacing as `bloon
cloud push`. Valt skips rows it already holds unchanged, so rerunning it is
safe and an interrupted run resumes where it stopped.

**Manual transfer.** Manual pull reads the attachment stream before the
dependent content rows. After task rows, manual push drains the eligible
content outbox in sequence order with paced batches. It can send large
attachments within the transfer cap. Run a pull first if the relevant
stream is still catching up.

**Automatic limits.** Automatic sync starts with small pages (two blob
entries or 100 rows) because it runs inside ordinary commands with a short
timeout, and grows them toward the manual page size (16 blobs or 250 rows)
while the entries are small. It pushes at most 100 content rows per command,
oldest first, so a larger backlog drains over several commands rather than
blocking; attachments over 512 KiB wait for `bloon cloud push`; `bloon cloud
status` reports them under "Pending Content". Content push has its own retry
backoff, so a content backlog never delays task-row sync.

### Catching up on a large backlog

A local content change is never pushed while a newer remote version of the
same row may still be unpulled. Valt keeps one row per `source_id` and a push
replaces it unconditionally, so pushing ahead of the tail would erase the
peer's newer version with no record on either side. The conflict rules above
only work if the remote version is applied first.

Before this was fixed the block covered all content and lifted only when a
command found every stream at its end, while an automatic pull took one small
page per stream at most once a minute. A peer behind another machine's
backfill (tens of thousands of rows, thousands of attachments) needed
hundreds or thousands of commands to catch up, and its own comments,
references and attachments sat unpushed the whole time.

Three changes make catch-up finish in a bounded number of commands without
weakening that rule:

- **Time budget.** An automatic pull keeps taking pages until about two
  seconds have passed. Each stream still gets at least one page, so a command
  spends at most the budget plus one page per stream. Rows are pulled before
  attachments because they are cheap and release most local changes.
- **Every command while behind.** Task rows are still pulled at most once a
  minute, but while content is catching up each eligible command continues it.
- **Per-stream block.** The rows stream and the attachment stream carry
  disjoint kinds, so a row can only be superseded by an entry on its own
  stream. Each stream's block lifts as soon as that stream reaches its end:
  comments, references, links, attachment links and aliases push while
  attachment bytes are still arriving. A row also waits while a pulled entry
  for the same key is deferred in `cloud_pending_content`, because that remote
  version has been read but not yet weighed against the local change.

Narrowing further, to individual keys, was considered and rejected. Knowing
whether the unpulled tail holds a newer version of one key means reading the
tail, and Valt has no lookup by `source_id`. Treating rows that were created
here and never pushed as safe is true for new comments, whose ids are random,
but not for references, links and aliases, whose natural keys another machine
can produce independently.

`bloon cloud status` shows the catch-up: "Content Sync" names the streams
still catching up and since when, "Pending Content" counts the local changes
waiting for it, and the remote section's "Content Backlog" gives an upper
bound on how far behind each stream is (Valt's change sequence counts every
kind, so the true number is smaller). Past 1,000 changes it suggests `bloon
cloud pull`, which pulls everything in one paced run and releases every held
change at once.

**Conflicts.** Comments use their edit time: a pending local edit that is
newer than the remote one is kept, otherwise the remote edit wins. Rows with
no edit time (references, links, attachment links, aliases) keep a pending
local change over the remote one. Either way the losing version is written to
`cloud_conflicts`. Until a machine has run its backfill, its history is not
pending, so a differing remote version replaces it; the replaced row is still
written to `cloud_conflicts` with resolution `server_wins_before_backfill`.

### Project renames

A project rename travels as a record alongside the task rows and aliases.
On pull, Bloon updates the local project registration, or creates it if it
is missing, and moves old-prefix task IDs to the new prefix with their same
numbers. Local checkout paths, focus and queue entries follow the rename.
Parent links, blockers, comments, references and attachments also follow the
IDs. A name-only rename keeps the IDs. Edits made by `--rewrite-text` sync
through the ordinary task and comment streams.

The record and the task rows can arrive in either order. Bloon follows chains
in rename timestamp order and translates old-prefix task rows from peers that
have yet to receive the rename. Pulling a record again is safe. The next
automatic or manual pull also repairs records older clients stored without
re-keying IDs, including redirects that used to point to themselves. The
replay keeps existing task timestamps and creates no new outbound changes.

`--reserve-alias` keeps the old IDs working and reserves the old prefix on
every peer. If a different task holds a destination ID, Bloon keeps both
tasks and lists the collision in `bloon cloud status` and `bloon cloud
reconcile`. Reconcile can free the destination and move the existing task
with its local edits intact. An unrelated project registration occupying the
destination name or prefix is left intact and logged in `bloon cloud conflicts`.
A live task ID takes precedence over a redirect. Bloon records an incoming
redirect that would shadow a different live task in `bloon cloud conflicts`.

With automatic sync enabled, `bloon project rename` pulls through the end of
each stream before changing the project name or prefix. If the pull fails,
retry the rename after sync recovers. With `--json`, a pre-rename pull failure
returns one JSON error on stderr and no stdout. Once the rename commits,
Bloon prints the result and starts a paced cloud push. If that push fails,
is interrupted, or leaves content pending, the command prints the recovery
commands.

### Attachments

Attachment bytes are hex encoded. Valt builds a full-text index over every
entry's content; base64's `+` and `/` would split a blob into thousands of
junk terms and can exceed Postgres' 1 MB `tsvector` limit, whereas a hex run
is one over-long token that Postgres skips. Stored bytes travel as they are
stored: zstd-compressed inline blobs stay compressed. Anything over 384 KiB is
split into `attachment_chunk` entries so each entry stays under Valt's 1 MB
content limit. The receiver checks the SHA-256 of the decoded bytes before
storing them.

For local storage and backup, see [Storage strategy](design-spec.md#storage-strategy).
External files sync up to `BLOON_SYNC_MAX_ATTACHMENT_BYTES` (default
64 MiB). Above that cap peers receive the hash and size and apply the
task links, but report the file as missing. An external file absent on
the pushing machine cannot be uploaded.

### Edit history stays local

`bloon history` and `bloon revert` read `task_activity`, which is
machine-local. A machine knows the field changes it made itself, not the ones
it pulled. A revert is an ordinary task edit, so the restored value syncs. See
`docs/edit-safety.md`.

### Rolling out to an existing fleet

Old and new clients can run side by side. Old clients pull only the `task`
kind, so they never see content entries, and new clients never depend on an
old client's cursor. The one thing an old client cannot do is upload its
content, so finish the rollout on every machine:

1. Upgrade Bloon on every machine. On opening a database from before schema
   v22, the migration assigns sync IDs to its existing comments. Backfill
   queues them for upload.
2. On each machine, one at a time: `bloon cloud pull`, then `bloon cloud
   backfill --dry-run`, then `bloon cloud backfill`, then `bloon cloud status`.
3. After the last machine's backfill, run `bloon cloud pull` once more on each
   earlier machine to receive what later machines uploaded.

Order between machines does not affect correctness. Start with the machine
that has the most content, so later machines mostly confirm rows Valt
already holds.

Tools that read Valt directly must filter by kind: before this change every
`bloon` entry was a task, and now most are not.

## Machine claims and local focus

Tasks carry four nullable claim fields: `claimed_machine`, `claimed_session`,
`claimed_agent`, and `claimed_at`. They synchronize in the task payload on both
insertion and update. Session history and focus rows remain local.

Entering `in_progress` (including creation in that state) or setting focus
records the caller. Machine identity is `$MACHINE_NAME`, then macOS ComputerName
when available, then the OS hostname. Python and shell use this same order.
Session identity comes from the runtime's session environment; the agent field
names that runtime. Missing session/runtime information stays null.
`claimed_at` is an ISO timestamp with a UTC offset. Creation provenance is separate.

Claims are advisory attribution, not locks, leases, or evidence that a process
is still running. Explicit `bloon focus` can replace another machine's claim and
prints the displaced machine. `init` autofocus and completion advance only
acquire unclaimed tasks or update this machine's own claims; they still set local
focus when a foreign claim is preserved. `focus --no-takeover` opts out of
explicit takeover. (The prompt hook that also claimed this way is retired.)
Repeating focus with the same machine/session/runtime preserves `claimed_at` and
`updated_at`. Editing an already `in_progress` task does not take over its claim.
Done, reopen, and other terminal transitions clear all four fields. Unfocus does
not release a claim; focusing a terminal task does not acquire one. Reading and
pulling tasks never claim them on behalf of the receiving machine.

Claims use the existing whole-row conflict policy: remote rows apply only when
`updated_at` is strictly newer. A newer remote row overwriting unpushed local
changes saves the local snapshot in the conflict log. There is no claim-specific
merge or heartbeat that changes task timestamps during synchronization.

Focus uses `(machine, worktree_root)` as its key, so identical paths on different
hosts cannot collide. Schema migration assigns legacy focus rows to the host
performing the migration and preserves their task, session, and set time. It
does not backfill task claims or change task timestamps. Existing in-progress
tasks therefore remain unclaimed until focused or re-entered. The migration is
atomic and recovers stranded legacy focus rows from an interrupted older build.
Keep machine labels stable. Focus queries and pruning inspect only the current
host's rows; shell caches use the same host-qualified identity and are regenerated at session start.

Claim metadata appears in `show`, `list`, `status`, `read`, and `view`.
`status --json` includes it in `focus_task` and in project-scoped `claimed_tasks`,
so claims from other machines remain visible without a local focus. The session
start hook's focus payload and `show --json` preserve it for startup consumers.

## Friendly-ID allocation and display-id collisions

The canonical sync key is `tasks.uuid`. The friendly id `{prefix}-{seq}` (for
example `pd-142`) is a display label, so Valt matches rows across machines by
UUID and never by that label.

Normal task creation uses a machine-local project counter. Bloon takes the
SQLite writer lock and repairs a stale counter by choosing the greater of
the stored next sequence and one past the largest numeric suffix already
in use for that prefix. Advancing the counter and inserting the task are
part of the same write transaction. This serializes concurrent creation
on one database. Two machines with independent counters can still mint
the same friendly ID for different tasks while disconnected.

A display-id collision is one friendly id naming two different tasks (two
different UUIDs). An automatic pull that meets an incoming friendly id already
naming a different local task skips that row, records the collision, and
continues, so one collision no longer wedges automatic push. Recorded collisions
appear in `bloon cloud status` under "Display-ID Collisions".

Task payloads carry the parent's UUID (`parent_uuid`) beside `parent_id`, and
a pull resolves the parent by UUID first. A pulled child whose parent id is a
recorded collision is not linked to the unrelated local task holding that id;
its link waits for the remote parent.

Heal existing collisions with `bloon cloud reconcile`, which renumbers one side
to a free id while the UUID stays canonical. See
[Healing collisions](conflict-reconciliation.md#healing-collisions-bloon-cloud-reconcile)
for preview, apply and how references follow the renumber.

## Offline behavior and retry

Local work remains authoritative when Valt is unavailable. A task command that
successfully commits locally keeps its normal success exit status even if the
following automatic push fails. Bloon records the failure and retries on a
later invocation with exponential backoff, capped at five minutes. It does not
sleep in the command, start a background process, or spin in a retry loop.

Automatic network calls use a short timeout and a non-blocking per-database
lock. If another Bloon process is already syncing, the current invocation skips
the cycle rather than waiting or issuing duplicate requests.

Each automatic phase is limited to one network page or push batch (100 task
rows). A larger accumulated outbound backlog is left intact with an actionable
status error; use the paced manual push once to drain it, after which normal
command-boundary pushes keep up with new work.

Push selection uses a watermark that trails the start of the last push by ten
minutes, and every push records the exact versions it sent. An edit another
command stamped before a push but saved during it therefore stays pending, and
nothing is sent twice. `bloon cloud push -p PROJECT` sends only that project's
rows and leaves the watermark alone, so other projects' edits stay pending and
the next unscoped push sends them. Those records apply before any unscoped push has
set a watermark too: a version the remote already has, whether sent by a scoped
push or applied by a pull, is never sent back over a peer's newer one.

Rows a pull applies are not local changes. Bloon records each pulled row with
the timestamp it was written at, in `cloud_remote_applied`, and push selection
skips rows that still match. A bulk edit on one machine therefore arrives on
its peers without counting toward their push limit. A local edit restamps the
row, so it is pushed as usual. A peer that wedged before this fix keeps its
old backlog; drain it once with `bloon cloud pull` then `bloon cloud push`.
The records are kept after a push (one per task) because `bloon cloud
reconcile` uses them to tell pulled references from local ones.

Automatic sync holds pushes while a pull has more pages to fetch or awaits a
retry. This keeps a stale local row from overtaking a newer remote row that has
not been read yet.
Content applies the same rule per stream; see
[Catching up](#catching-up-on-a-large-backlog).

Both pull paths check every fetched task row before applying the batch or
replaying stored changes. The checks cover task IDs, project and title,
status, priority, dates, and the other recognized task fields. A task may omit
optional fields, including `updated_at`, but may not send it as null. The
structure must be safe as well: a task cannot be its own parent, numeric ID
sequences stay within the range local allocation uses (up to 2^62; a project
that reaches it creates no further IDs, since peers would reject them), and
`tags` and `blocked_by` items must read back unchanged from local storage (no
commas, no empty items). Timestamps in the first and last year of the
calendar are refused, because some time zones cannot convert them.

Parent links are checked once the batch is applied, just before it commits. If
the resulting hierarchy has a new cycle, the whole batch is undone. A link in an
older version that the pull skipped does not count. If a batch contains an invalid row, local tasks, the cursor,
bootstrap state and the push guard stay as they were before the batch.
This applies to `--full` as well. `bloon cloud pull` exits 1 and identifies
the invalid row by its source ID. Automatic sync records the failure in
`bloon cloud status` and lets the local command continue. In JSON mode,
automatic sync leaves stdout and stderr to the local command. After the remote
row is corrected, run `bloon cloud pull` or wait for the automatic retry.

A rejected batch may hold newer versions of tasks this machine also has, so it
records that a pull is required. Until a pull succeeds, every push is refused:
automatic pushes, `bloon cloud push` and `bloon cloud push --all`. `bloon cloud
status` shows the requirement under Automatic Push Safety.

A valid batch is applied in one transaction, together with replayed stored
changes and the cursor and bootstrap state it advances. If applying any row fails, none of the batch
remains, and the failure is recorded only after the rollback.

Each database stores local time without an offset, so task and content
timestamps are sent as UTC instants with an explicit offset and converted to the
receiving machine's local time when they are stored. Edits made in different
time zones therefore compare correctly. `claimed_at` is the exception: it is
stored with its offset everywhere. The push watermark is an instant with an
offset too.

Pull ordering and push selection compare `updated_at` values as instants. A
value with `Z` or a UTC offset names that instant. A value without one, stored
or received, is read the way Bloon wrote it: with a `T` separator it is this
machine's local time (the `updated_at` trigger), and with a space separator it
is UTC (SQLite's `CURRENT_TIMESTAMP` column default). Local time cannot tell
apart the two passes through the hour that repeats when daylight saving ends. A
stored `updated_at` that cannot be read is replaced with the current time when
the machine pushes.

A remote tombstone deletes the task and its descendants that have their own
tombstone in the same batch. A descendant without one (created or moved here,
unseen by the sender) moves to the top level with its comments, references and
attachments. It keeps its `updated_at` and is not a pending change. The link to
its parent is deferred in `cloud_pending_parents`, the same way as for a child
that arrives naming a parent this machine does not have. Every machine reaches
the same result from the same rows, so nothing is published.

If the parent comes back, because another machine edited it without having seen
the deletion, the child returns to it. Until then, an edit to another field of
the child still sends the deferred parent. Setting the child's parent, or
making it a top-level task with `--parent ""`, is an ordinary edit that clears
the deferred link, so a parent that comes back later does not undo it.

Use `bloon cloud status` to see whether automatic sync is enabled, the last
attempt/success/failure, the next retry time, pending rows and deletes, and
remote cursor status. Times are shown as relative ages such as `3 seconds ago`
or `in 2 minutes` so recent activity and retry timing are easy to scan.

## Manual recovery controls

Use explicit cloud commands to diagnose sync and run recovery:

```bash
bloon cloud status       # Local auto-sync state, backlog, and remote position
bloon cloud pull         # Pull immediately, ignoring the automatic interval
bloon cloud push         # Push immediately with paced retries for large backlogs
```

`bloon cloud pull --dry-run` previews task rows without applying changes or
advancing a cursor. The destructive `bloon cloud pull --full` requires
`BLOON_ALLOW_FULL_PULL=1` and restarts the content streams from zero. Follow
the command's warning before using it.

`bloon cloud backfill` uploads existing content once per machine; see
[Content sync](#content-sync).

Set `BLOON_AUTO_SYNC=0` to disable automatic sync temporarily. When
`BLOON_DB_PATH` selects an alternate database, automatic sync defaults off to
protect scratch/test databases; set `BLOON_AUTO_SYNC=1` to opt that database in
explicitly.
