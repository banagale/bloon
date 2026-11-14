# Reconciliation

Bloon syncs through Valt, a server that gives every task row a canonical UUID.
Reconciliation today means healing display-id collisions, not merging conflicted
database files. This document leads with that current model. The old Dropbox
conflict-copy procedure is preserved further down under "Historical" for anyone
still on that setup.

See [Valt cloud sync](cloud-sync.md) for the full sync design, including the
friendly-id allocation model these collisions come from.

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

## Preventing new collisions

Friendly ids are still minted from a local counter, so disconnected machines can
still mint the same `{prefix}-{seq}`. The going-forward, collision-proof scheme
is a canonical UUID plus a hash-derived placeholder display id, chosen so it is
zero-config (no central coordinator, no per-machine setup, and no ballooning
id length) and safe for wide adoption. That allocation change is tracked
separately; the rest of this document is how bloon keeps a collision from
breaking sync and how it heals the ones that occur.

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

The command lists each collision with both sides' UUID and title so you can see
which two tasks share the label before anything changes.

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

It is dry-run by default: it shows what it would renumber and writes nothing. It
only modifies the shared database after you confirm with an explicit apply
(`--apply`), and it captures a database backup before writing so you can roll
back. Run it once after `bloon cloud status` reports collisions.

## Historical: Dropbox conflict-copy reconciliation (pre-Valt)

Everything below describes the pre-Valt setup, where the database was a single
SQLite file synced through Dropbox. It is not the current path. Keep it only if a
machine is still syncing through Dropbox; on Valt, use the sections above.

### The Problem

Bloon uses a single SQLite database synced via Dropbox between machines. SQLite is a single-file database, and Dropbox cannot merge concurrent writes to the same file. When both machines write to `bloon.db` between sync cycles, Dropbox creates "conflicted copy" files instead of overwriting, e.g.:

```
bloon.db                                          <-- canonical
bloon (User A's conflicted copy).db                <-- snapshot from machine A
bloon (User's MacBook Air's conflicted copy).db    <-- snapshot from machine B
```

Each conflict copy is a valid, self-contained SQLite database representing the state of `bloon.db` at the moment that machine last wrote to it. The canonical `bloon.db` is whichever version Dropbox "won" the race with.

Inline attachment compression reduces how much attachment data sits inside the
SQLite file and shortens Dropbox upload windows, but it does not remove the
single-writer constraint. Conflict copies are still full SQLite snapshots, and
this reconciliation process remains table/count based.

#### What Can Go Wrong

The canonical `bloon.db` usually has the most data (it received later writes), but conflict copies may contain:

1. **Task status changes** that didn't make it into the canonical copy (e.g., a task marked `done` on machine B while machine A was also writing)
2. **Session records** created on the losing machine
3. **Tasks created** on the losing machine that never made it to canonical
4. **Comments, attachments, activity logs** added on the losing machine

Tasks and their core data (title, description, done_when) are rarely lost because both machines typically start from the same base. The risk is **status rollbacks**, **missing session records**, and **whole-task drift** when the divergence has been running for days or weeks.

### When to Run Reconciliation

Run when you see Dropbox conflict copies in `~/Dropbox/bloon/`. Signs:

- Files named `bloon (*conflicted copy*).db` in the Dropbox bloon directory
- Tasks you completed showing as open again
- Session records missing from `bloon session list`
- The Dropbox client (or Maestral) wasn't running on one machine for a stretch, at next sync everything since the divergence point becomes a conflict copy

### Choosing a Workflow

The right approach depends on how much divergence accumulated:

| Situation | Workflow |
|---|---|
| Many conflict copies all from a short window, all from this machine | **A: Pairwise audit** (most are subsumed; delete the dominated ones) |
| Two machines diverged for days/weeks, both have unique data | **B: Two-machine reconciliation** (additive merge + status flips) |
| Status divergences can't be resolved by timestamp alone (ID recycling, transient flips) | **C: History lookup** (`/total-recall` if installed, otherwise your own session logs and git history) to research task history before deciding |

In practice you usually need A first (clear out trivially-subsumed dupes), then B if real divergence remains, with C as the resolver for the awkward edge cases.

### Pre-flight (always)

Before writing to the canonical DB:

1. **Pause sync on both machines.** On this machine: `maestral pause`. On any other machine: pause the Dropbox client. Run `bloon` on neither while the merge is in progress.
2. **Back up everything you might want to roll back to**, outside the Dropbox folder so sync can't touch it:
   ```bash
   mkdir -p ~/bloon-recon-backups
   cp -p ~/Dropbox/bloon/bloon.db          ~/bloon-recon-backups/bloon.canonical-pre-merge-$(date +%F).db
   # If you're going to do additive merge, also back up the conflict copy you'll merge from
   ```
3. **Confirm schema_version matches** between every DB you'll touch:
   ```bash
   sqlite3 ~/Dropbox/bloon/bloon.db "SELECT version FROM schema_version;"
   sqlite3 "/path/to/conflict.db"   "SELECT version FROM schema_version;"
   ```
   If they differ, upgrade the older DB before merging, schema drift will silently lose columns.

### Workflow A: Pairwise audit

When there are many conflict copies and most are likely subsumed by either canonical or each other (typical Dropbox-hiccup cascade), audit them in one pass and delete what's redundant.

```python
"""Audit every conflict copy against canonical bloon.db.
Reports tasks/sessions/attachments only in conflict, plus status rollbacks."""

import glob, os, sqlite3
from datetime import datetime
from pathlib import Path

DROPBOX_DIR = os.path.expanduser("~/Dropbox/bloon")
CANON = os.path.join(DROPBOX_DIR, "bloon.db")


def open_ro(path):
    try:
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.OperationalError:
        return sqlite3.connect(path)  # apostrophe-in-filename fallback


def fingerprint(path):
    fp = {"name": Path(path).name, "size": os.path.getsize(path)}
    conn = open_ro(path)
    fp["task_ids"] = {r[0] for r in conn.execute("SELECT id FROM tasks")}
    fp["task_status"] = {r[0]: r[1] for r in conn.execute("SELECT id, status FROM tasks")}
    try:
        fp["sessions"] = {r[0] for r in conn.execute("SELECT id FROM sessions")}
    except sqlite3.OperationalError:
        fp["sessions"] = set()
    try:
        fp["attachments"] = {r[0] for r in conn.execute("SELECT hash FROM attachments")}
    except sqlite3.OperationalError:
        fp["attachments"] = set()
    conn.close()
    return fp


conflicts = sorted(p for p in glob.glob(f"{DROPBOX_DIR}/bloon *.db")
                   if "conflicted" in Path(p).name.lower())
canon = fingerprint(CANON)

print(f"Canonical: {len(canon['task_ids'])} tasks, {len(canon['sessions'])} sessions, {len(canon['attachments'])} attachments")
print()
all_clear = []
for cpath in conflicts:
    cfp = fingerprint(cpath)
    tasks_only = cfp["task_ids"] - canon["task_ids"]
    sess_only = cfp["sessions"] - canon["sessions"]
    att_only = cfp["attachments"] - canon["attachments"]
    rollbacks = [tid for tid, st in cfp["task_status"].items()
                 if st == "done" and canon["task_status"].get(tid) not in (None, "done")]
    print(f"{cfp['name']:<60}  tasks_only={len(tasks_only)}  "
          f"sess_only={len(sess_only)}  att_only={len(att_only)}  rollbacks={len(rollbacks)}")
    if not (tasks_only or sess_only or att_only or rollbacks):
        all_clear.append(cpath)

print(f"\nAll-clear (safe to delete): {len(all_clear)} of {len(conflicts)}")
```

If a copy reports `tasks_only=0 sess_only=0 att_only=0 rollbacks=0`, it's fully subsumed by canonical and safe to delete. If anything is non-zero, that copy contributes data and needs Workflow B treatment.

**Tip:** If many conflict copies survive this audit with overlapping unique data (e.g., 5 copies each report `tasks_only=2`, possibly the same 2 tasks), do a second pass that compares conflict copies against *each other* to find dominance, a copy that's a strict subset of another can be dropped without loss. See the project's git history for `reconcile_apr3.py` or write the equivalent.

### Workflow B: Two-machine reconciliation

When two machines have been writing independently for a while, both sides will have unique tasks, unique sessions, unique attachments, AND status divergences on tasks both sides know about. The fix is two phases: **additive merge first** (bring missing rows over without touching anything that exists), then **status flips** (resolve disagreements on tasks that exist on both sides).

#### B1. Pause sync, back up, confirm schemas

(See Pre-flight above. Skipping this step is how you lose data.)

#### B2. Additive merge

Bring LOCAL-only rows into canonical. Existing canonical rows are never modified.

```python
"""Additive merge: insert LOCAL-only rows into canonical bloon.db.
Existing canon rows are never modified (status divergences handled in B5)."""

import os, sqlite3
from datetime import datetime

CANON = os.path.expanduser("~/Dropbox/bloon/bloon.db")
LOCAL = os.path.expanduser("~/Dropbox/bloon/bloon (User A's conflicted copy 2026-XX-XX).db")
CANON_PRE_MERGE = os.path.expanduser("~/bloon-recon-backups/bloon.canonical-pre-merge-2026-XX-XX.db")

conn = sqlite3.connect(CANON)
conn.execute("PRAGMA foreign_keys = OFF")  # bulk load
conn.execute(f'ATTACH DATABASE "{LOCAL}" AS loc')
conn.execute("BEGIN")
try:
    # Idempotent / content-addressed tables
    conn.execute("INSERT OR IGNORE INTO main.projects SELECT * FROM loc.projects")
    conn.execute("INSERT OR IGNORE INTO main.task_refs SELECT * FROM loc.task_refs")
    conn.execute("INSERT OR IGNORE INTO main.attachments SELECT * FROM loc.attachments")
    conn.execute("INSERT OR IGNORE INTO main.task_attachments SELECT * FROM loc.task_attachments")
    conn.execute("INSERT OR IGNORE INTO main.sessions SELECT * FROM loc.sessions")
    conn.execute("INSERT OR IGNORE INTO main.task_links SELECT * FROM loc.task_links")
    conn.execute("INSERT OR IGNORE INTO main.task_aliases SELECT * FROM loc.task_aliases")

    # tasks: insert ONLY ids missing from canon (never overwrite existing rows)
    conn.execute(
        "INSERT INTO main.tasks SELECT * FROM loc.tasks "
        "WHERE id NOT IN (SELECT id FROM main.tasks)"
    )

    # Append-only logs (comments, events, activity, work_log) have autoinc IDs
    # so we can't INSERT OR IGNORE. Safe move: only bring over rows whose
    # task_id was NEW (i.e., the parent task itself was just inserted). Logs
    # on tasks that exist on both sides get reviewed in the status-flip pass
    # if needed.
    canon_pre = sqlite3.connect(f"file:{CANON_PRE_MERGE}?mode=ro", uri=True)
    canon_pre_ids = {r[0] for r in canon_pre.execute("SELECT id FROM tasks")}
    canon_pre.close()
    loc_ids = {r[0] for r in conn.execute("SELECT id FROM loc.tasks")}
    new_ids = loc_ids - canon_pre_ids
    conn.execute("CREATE TEMP TABLE _new_ids (id TEXT PRIMARY KEY)")
    conn.executemany("INSERT INTO _new_ids VALUES (?)", [(t,) for t in new_ids])

    for table, cols in [
        ("task_comments",  "task_id, body, created_at"),
        ("task_events",    "task_id, event_type, metadata, created_at"),
        ("task_activity",  "task_id, event_type, session_id, metadata, note, created_at"),
        ("task_work_log",  "task_id, session_id, timestamp, event_type, note"),
    ]:
        conn.execute(
            f"INSERT INTO main.{table} ({cols}) "
            f"SELECT {cols} FROM loc.{table} "
            f"WHERE task_id IN (SELECT id FROM _new_ids)"
        )

    conn.execute("COMMIT")
except Exception:
    conn.execute("ROLLBACK")
    raise

# Validate
violations = list(conn.execute("PRAGMA foreign_key_check"))
print(f"FK violations: {len(violations)}")
print(f"Tasks in canon: {conn.execute('SELECT COUNT(*) FROM tasks').fetchone()[0]}")
```

**Per-machine state to skip:** `work_queue`, `cloud_state`, `cloud_push_queue` are intentionally not merged, each machine maintains its own queue and cloud-sync state.

After this step, canonical contains every task, session, attachment, comment, etc. that was unique to either side. Status divergences on common tasks are NOT yet resolved.

#### B3. Classify status divergences

For tasks that exist on both sides, find rows where `status` differs:

```sql
SELECT m.id, m.status AS canon_status, l.status AS local_status,
       m.updated_at AS canon_updated, l.updated_at AS local_updated,
       m.title
FROM main.tasks m JOIN loc.tasks l ON m.id = l.id
WHERE m.status != l.status;
```

Bin the results by `(canon_status, local_status)` pairs. In practice almost all divergences fall into 5 classes:

| canon | local | typical cause |
|---|---|---|
| `open` | `done` | this machine completed work the other never heard about |
| `done` | `open` | other machine completed work this never heard about |
| `archived` | `open` | one side archived, the other still has it open |
| `open` | `archived` | mirror of above |
| `in_progress` | `open` | minor, usually a transient flip |

For each row, the side with the newer `updated_at` is almost always correct. Apply **latest-wins** as the default: pick the side with the newer `updated_at`. A near-equivalent heuristic is **done-sticky** (if either side says `done`, that wins regardless of timestamp), but the two policies typically agree on >99% of rows because completed work is rarely undone.

#### B4. Look up history for ambiguous cases

Latest-wins is wrong (or at least suspicious) in three patterns. When you spot any of them, research the task's actual history before applying the flip.

If the optional `/total-recall` skill is installed it searches your past AI sessions for that history. Without it, use `bloon log TASK`, `bloon history TASK` and `git log` on the repo the task belongs to.

##### Pattern 1: ID recycling

Task IDs can be reused if a task tree is decomposed and re-decomposed (`bloon decompose --refresh` is one trigger). When this happens:
- Local DB has a stale row for the OLD use of the ID (different title, "done" status from when it was actually completed)
- Canonical has the NEW use of the ID (different title, status reflecting current work)
- The two rows happen to share an ID but are completely different tasks

**Tell:** the task title changes between local and canonical, OR the local "done" timestamp pre-dates the canon `created_at`.

**Resolution:** keep canonical. The local "done" is for a task that no longer exists.

##### Pattern 2: Transient state flips (the audit-then-reopen)

Audit agents sometimes flip a task back to `open` immediately after marking it `in_progress` (e.g., when a P1 warning is found during audit). Latest-wins picks the reopen, but if work continued on the other machine after the audit flip, canon's `in_progress` is the more accurate ongoing state.

**Tell:** local "open" timestamp is within minutes of canon "in_progress" or "done" timestamp; canon has subsequent activity entries (sessions, comments) that local doesn't.

**Resolution:** check `task_activity` on both sides. If canon kept working on it, keep canon.

##### Pattern 3: Batch-close events

The `/execute` skill auto-closes "review" subtasks (and sometimes E2E test subtasks) when the parent epic is wrapped up. These show up as a cluster of tasks all marked `done` within seconds of each other. If those task IDs later get recycled (Pattern 1), the batch-close timestamps mislead latest-wins/done-sticky.

**Tell:** several local "done" rows with timestamps within seconds of each other; canon's versions of the same IDs were created later and have unrelated titles.

**Resolution:** keep canonical. The batch-close was for old uses of the IDs.

##### Searching conversation history

For each ambiguous row, search past sessions for context using your conversation-history search tool:

```bash
conversation-history search '"<task-id-with-space>" OR (<distinctive-term> AND <distinctive-term>)' --days 60 --limit 10 --snippet-tokens 100
```

Note `task-id-with-space` (e.g., `"ab 300"` not `"ex-12"`), FTS5 treats hyphens as token separators.

Look for:
- The task's original title at the timestamp the conflict copy reports, does it match the current title in canonical?
- Activity around the conflict's `updated_at` timestamp, was the task being worked on, or was it part of a batch close?
- Whether the parent task was completed/closed/recycled around that time

If the user is the operator, you can also fetch the surrounding conversation with `conversation-history context <entry-id> --before 8 --after 5` to read what was actually happening when the divergent timestamps were written.

#### B5. Apply status flips

Once you've decided per-task winners (most via latest-wins, a handful via conversation-history override):

```python
"""Apply status flips to canonical bloon.db.
Policy: latest-wins, with explicit overrides for tasks the conversation-history search flagged."""

import os, sqlite3
from datetime import datetime

CANON = os.path.expanduser("~/Dropbox/bloon/bloon.db")
LOCAL = os.path.expanduser("~/Dropbox/bloon/bloon (User A's conflicted copy ...).db")
OVERRIDES = {"ex-12"}  # tasks conversation history says keep canon
PROVENANCE = "reconciled from Apr 29 conflict copy (latest-wins)"

conn = sqlite3.connect(CANON)
conn.execute(f'ATTACH DATABASE "{LOCAL}" AS loc')
rows = list(conn.execute("""
    SELECT m.id, m.status, m.updated_at,
           l.status, l.updated_at, l.completed_at, l.state_reason
    FROM main.tasks m JOIN loc.tasks l ON m.id = l.id
    WHERE m.status != l.status
"""))

now = datetime.now().isoformat(timespec="microseconds")
conn.execute("BEGIN")
applied = 0
for tid, m_status, m_upd, l_status, l_upd, l_comp, l_reason in rows:
    if tid in OVERRIDES:
        continue
    if (l_upd or "") <= (m_upd or ""):
        continue  # canon is newer, latest-wins keeps canon
    conn.execute(
        "UPDATE main.tasks SET status=?, updated_at=?, completed_at=?, state_reason=? WHERE id=?",
        (l_status, l_upd, l_comp, l_reason, tid),
    )
    conn.execute(
        "INSERT INTO main.task_activity (task_id, event_type, note, created_at) VALUES (?, 'status_changed', ?, ?)",
        (tid, f"{PROVENANCE}: {m_status} -> {l_status}", now),
    )
    applied += 1
conn.execute("COMMIT")
print(f"Applied {applied} flips")
print(f"FK violations: {len(list(conn.execute('PRAGMA foreign_key_check')))}")
```

**Always record provenance.** The `task_activity` insert means anyone running `bloon` later can see which status flips came from a reconciliation vs. real work, and which conflict copy date sourced them.

#### B6. Resume sync, verify on the other machine

1. `maestral resume` (or unpause Dropbox client). Wait for `Status: Up to date`.
2. On the other machine: pause Dropbox there, move local `bloon.db` aside as a backup, unpause. Dropbox will pull the merged canonical from cloud cleanly. (The "missing local file" pattern avoids accidental conflict creation. Do NOT replace the file in-place while Dropbox is running there, that looks like a local edit and triggers a fresh conflict.)
3. Spot-check on each machine:
   ```bash
   sqlite3 ~/Dropbox/bloon/bloon.db "SELECT COUNT(*) FROM tasks;"
   bloon list --global | head
   ```

### Cleanup

After verifying no data loss, delete the conflict copies:

```bash
# Use Python to handle the unicode/apostrophe filenames safely
python3 -c "
import glob, os
from pathlib import Path
for p in glob.glob(os.path.expanduser('~/Dropbox/bloon/bloon *.db')):
    if 'conflicted' in Path(p).name.lower():
        print(f'rm {Path(p).name}')
        os.remove(p)
"
```

Dropbox will propagate the deletes to the other machine. Also clean up `errors (...) conflicted copy.log` files and any old `bloon-conflict-archive-*.zip` paranoia archives once you're confident the merge is good.

Keep the post-merge / pre-flip backup (`~/bloon-recon-backups/bloon.canonical-pre-flips-*.db`) for at least a few days, that's the most useful rollback target if a status flip turns out to be wrong.

### Prevention

The root cause is always simultaneous writes from two machines. From `~/Dropbox/bloon/SYNC-SETUP.md`:

1. Only use bloon on one machine at a time
2. Close bloon sessions before switching machines (flushes WAL files)
3. Wait for Dropbox/Maestral to sync before starting on the other machine

In practice the more common failure is silent: the Dropbox/Maestral client stops running on one machine (autostart not configured, daemon crashed, machine rebooted without resume) and divergence accumulates for days before anyone notices. To catch it earlier:

- Run `bloon doctor` periodically, a future check should detect conflict copies in the dropbox directory and warn loudly.
- On macOS: `maestral autostart -Y` (Maestral) or ensure the Dropbox client is in Login Items.
- A periodic launchd job (or `bloon doctor --strict` in CI) that pings the sync client's status and surfaces a warning if it's not running would catch this within hours instead of weeks.

A future improvement could add a lightweight advisory lock (a `bloon.lock` file with hostname and timestamp) to warn when another machine has an active session.
