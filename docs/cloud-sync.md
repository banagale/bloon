# Valt cloud sync

Bloon clients configured with Valt synchronize automatically during ordinary
CLI use. This is command-boundary synchronization, not a daemon: Bloon does no
work while no `bloon` command is running.

## Setup and initial reconciliation

Install Bloon with its cloud dependency, configure the server, then perform the
initial pull explicitly:

```bash
uv tool install -e ".[cloud]" --force
bloon cloud setup
bloon cloud pull
bloon cloud status
```

The explicit initial pull is a safety gate. It adopts any existing remote task
rows before the client is allowed to push its local database. Once the database
is bootstrapped, automatic sync is enabled whenever the cloud config contains a
server URL and API key.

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

## Friendly-ID allocation and display-id collisions

The canonical sync key is `tasks.uuid`. The friendly id `{prefix}-{seq}` (for
example `pd-142`) is a display label, so Valt matches rows across machines by
UUID and never by that label.

Each machine mints its friendly ids from its own disjoint band
`[offset, offset + 1_000_000)`. Because the bands do not overlap, two machines
cannot allocate the same `{prefix}-{seq}` for different tasks. The offset lives
in the local, un-synced config at `~/.config/bloon/config.yaml` under
`sync.machine_offset`, so it stays per-machine and never travels with the shared
database.

Assign offsets by role, not by hostname:

| Machine role | Offset |
|---|---|
| Origin machine | `0` |
| Second machine | `1,000,000` |
| Third machine | `2,000,000` |

Set the offset either way:

```bash
bloon cloud set-offset 1000000
bloon cloud setup --machine-offset 1000000
```

`bloon cloud status` shows the current offset and warns when it is still `0` on a
machine that participates in a fleet, since `0` is only safe for the origin
machine.

A display-id collision is one friendly id naming two different tasks (two
different UUIDs). It comes from two machines minting the same `{prefix}-{seq}`
before offsets were in place. An automatic pull that meets an incoming friendly
id already naming a different local task skips that row, records the collision,
and continues, so one collision no longer wedges automatic push. Recorded
collisions appear in `bloon cloud status` under "Display-ID Collisions".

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
