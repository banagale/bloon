# Valt cloud sync

Bloon clients configured with Valt synchronize automatically during ordinary
CLI use. This is command-boundary synchronization, not a daemon: Bloon does no
work while no `bloon` command is running.

## Setup and initial reconciliation

Install Bloon with the local Valt checkout, configure the server, then perform
the initial pull explicitly:

```bash
uv tool install -e . --with-editable ../valt --python 3.13 --force
bloon cloud setup
bloon cloud pull
bloon cloud status
```

Valt is not published on PyPI, so Bloon's public package metadata does not
declare it. The post-merge hook preserves the local Valt source recorded by the
tool install. If Valt is not a sibling checkout, set `BLOON_VALT_PATH` to its
path when installing and when running the hook.

The explicit initial pull is a safety gate. It adopts any existing remote task
rows before the client is allowed to push its local database. Once the database
is bootstrapped, automatic sync is enabled whenever the cloud config contains a
server URL and API key.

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

Projects are local configuration and are not included in task sync. Export their
names and prefixes from a healthy peer with automatic sync disabled:

```bash
BLOON_AUTO_SYNC=0 bloon project list --json > /tmp/projects.json
```

Transfer that file to the new machine, then register each project with its exact
name and prefix using `BLOON_AUTO_SYNC=0 bloon project add NAME --prefix PREFIX`.
Do not infer prefixes from names. The task allocator checks imported numeric
IDs before allocating the next ID. Set checkout paths separately on the new
machine with `bloon project set-path`; paths on another peer may not exist here.

Finish the local integration and verify it:

```bash
bloon skills install
bloon hooks install
bloon hooks status
bloon daemon status
bloon cloud status
bloon project list
```

The global hooks installer also installs the macOS artifact-watcher LaunchAgent.
Ensure the CLI is on the login shell PATH. Verify a disposable task can be
created, pulled on another peer, then deleted with the deletion pulled back.
Comments, attachments, and session history do not transfer through task-row sync.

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
   pull is at least 60 seconds old; and
2. checks for local changes after a successful command, pushing them immediately
   when task rows or delete tombstones are pending.

Unconfigured clients do not import Valt, open sync state, or make network
requests. `bloon read`, `bloon view`, and `bloon serve` retain their read-only
behavior and do not trigger sync. The `bloon cloud` command group is also
excluded so its explicit diagnostic and recovery operations cannot recurse.

Only task rows and task deletions synchronize today. Comments, references,
attachments, activity, and other related rows remain local.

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
prints the displaced machine. The prompt hook, `init` autofocus, and completion
advance only acquire unclaimed tasks or update this machine's own claims; they
still set local focus when a foreign claim is preserved. The hook uses
`focus --no-takeover` to opt out of explicit takeover.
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

Friendly ids are still minted from a local counter (`{prefix}-{seq}`), so two
machines that create tasks while disconnected can mint the same `{prefix}-{seq}`
for different tasks. A collision-proof, zero-config allocation scheme (canonical
UUID plus a hash-derived placeholder display id, no central coordinator and no
per-machine configuration) is tracked separately and is the going-forward fix.
Until it lands, bloon makes such collisions non-fatal and repairable rather than
preventing them at mint time.

A display-id collision is one friendly id naming two different tasks (two
different UUIDs). An automatic pull that meets an incoming friendly id already
naming a different local task skips that row, records the collision, and
continues, so one collision no longer wedges automatic push. Recorded collisions
appear in `bloon cloud status` under "Display-ID Collisions".

Heal existing collisions with `bloon cloud reconcile`, which renumbers one side
to a free id while the UUID stays canonical. See
[Reconciliation](conflict-reconciliation.md) for how collisions arise and how
`bloon cloud reconcile` resolves them.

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

When a pull has another page remaining or fails, Bloon durably blocks automatic
pushes until a later invocation completes remote reconciliation. This keeps a
stale local row from overtaking a newer remote row that has not been read yet.

Use `bloon cloud status` to see whether automatic sync is enabled, the last
attempt/success/failure, the next retry time, pending rows and deletes, and
remote cursor status. Times are shown as relative ages such as `3 seconds ago`
or `in 2 minutes` so recent activity and retry timing are easy to scan.

## Manual recovery controls

The explicit commands remain available to diagnose or force recovery:

```bash
bloon cloud status       # Local auto-sync state, backlog, and remote position
bloon cloud pull         # Pull immediately, ignoring the automatic interval
bloon cloud push         # Push immediately with paced retries for large backlogs
```

`bloon cloud pull --full` is destructive and retains its environment-variable
safety guard. Follow the command's warning before using it.

Set `BLOON_AUTO_SYNC=0` to disable automatic sync temporarily. When
`BLOON_DB_PATH` selects an alternate database, automatic sync defaults off to
protect scratch/test databases; set `BLOON_AUTO_SYNC=1` to opt that database in
explicitly.
