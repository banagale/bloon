# Dropbox Conflict Reconciliation

## The Problem

Bloon uses a single SQLite database synced via Dropbox between machines. SQLite is a single-file database, and Dropbox cannot merge concurrent writes to the same file. When both machines write to `bloon.db` between sync cycles, Dropbox creates "conflicted copy" files instead of overwriting, e.g.:

```
bloon.db                                          <-- canonical
bloon (User's conflicted copy).db                <-- snapshot from machine A
bloon (User's laptop's conflicted copy).db    <-- snapshot from machine B
```

Each conflict copy is a valid, self-contained SQLite database representing the state of `bloon.db` at the moment that machine last wrote to it. The canonical `bloon.db` is whichever version Dropbox "won" the race with.

Inline attachment compression reduces how much attachment data sits inside the
SQLite file and shortens Dropbox upload windows, but it does not remove the
single-writer constraint. Conflict copies are still full SQLite snapshots, and
this reconciliation process remains table/count based.

### What Can Go Wrong

The canonical `bloon.db` usually has the most data (it received later writes), but conflict copies may contain:

1. **Task status changes** that didn't make it into the canonical copy (e.g., a task marked `done` on machine B while machine A was also writing)
2. **Session records** created on the losing machine
3. **Comments or notes** added on the losing machine

Tasks and their core data (title, description, done_when) are rarely lost because both machines typically start from the same base. The risk is **status rollbacks** and **missing session records**.

## When to Run Reconciliation

Run this when you see Dropbox conflict copies in `~/Dropbox/bloon/` (or equivalent path). Signs:

- Files named `bloon (*conflicted copy*).db` in the Dropbox bloon directory
- Tasks you completed showing as open again
- Session records missing from `bloon session list`

## Reconciliation Script

Copy and run this Python script. It compares every conflict copy against the canonical `bloon.db` and reports any data that exists only in conflict copies.

```python
"""
Bloon Dropbox Conflict Reconciliation Audit

Usage:
  python3 reconcile.py                           # scan ~/Dropbox/bloon/
  python3 reconcile.py /path/to/dropbox/bloon/   # scan specific directory

Compares all conflict copies against the canonical bloon.db.
Reports: missing tasks, missing sessions, status rollbacks, attachment gaps.
"""

import sqlite3
import sys
import os
import glob
from pathlib import Path

def audit(directory):
    directory = os.path.expanduser(directory)
    main_path = os.path.join(directory, "bloon.db")

    if not os.path.exists(main_path):
        print(f"ERROR: No bloon.db found in {directory}")
        sys.exit(1)

    conflict_dbs = [f for f in glob.glob(f"{directory}/bloon *.db") if "conflicted" in f.lower() or f != main_path]

    if not conflict_dbs:
        print("No conflict copies found. Nothing to reconcile.")
        return

    print(f"Canonical DB: {main_path}")
    print(f"Conflict copies: {len(conflict_dbs)}")
    print()

    # Load canonical data
    main = sqlite3.connect(f"file:{main_path}?mode=ro", uri=True)
    main_tasks = {}
    for row in main.execute("SELECT id, title, status, updated_at, completed_at FROM tasks"):
        main_tasks[row[0]] = {"title": row[1], "status": row[2], "updated_at": row[3], "completed_at": row[4]}

    main_sessions = set(r[0] for r in main.execute("SELECT id FROM sessions"))
    main_attachment_count = main.execute("SELECT COUNT(*) FROM attachments").fetchone()[0]

    # Compare each conflict copy
    missing_tasks = {}       # task_id -> {title, status, sources}
    status_rollbacks = {}    # task_id -> {title, main_status, conflict_status, conflict_updated, sources}
    missing_sessions = {}    # session_id -> {task_id, started_at, sources}

    for cpath in sorted(conflict_dbs):
        cname = Path(cpath).name
        try:
            conn = sqlite3.connect(f"file:{cpath}?mode=ro", uri=True)
        except Exception as e:
            # Handle unicode filename issues
            try:
                conn = sqlite3.connect(cpath)
            except Exception as e2:
                print(f"  SKIP {cname}: {e2}")
                continue

        # Tasks
        for row in conn.execute("SELECT id, title, status, updated_at, completed_at FROM tasks"):
            tid, title, status, updated, completed = row
            if tid not in main_tasks:
                missing_tasks.setdefault(tid, {"title": title, "status": status, "sources": []})
                missing_tasks[tid]["sources"].append(cname)
            elif status == "done" and main_tasks[tid]["status"] != "done" and completed:
                status_rollbacks.setdefault(tid, {
                    "title": title, "main_status": main_tasks[tid]["status"],
                    "conflict_status": status, "conflict_updated": updated, "sources": []
                })
                status_rollbacks[tid]["sources"].append(cname)

        # Sessions
        for row in conn.execute("SELECT id, task_id, started_at FROM sessions"):
            sid, task_id, started = row
            if sid not in main_sessions:
                missing_sessions.setdefault(sid, {"task_id": task_id, "started_at": started, "sources": []})
                missing_sessions[sid]["sources"].append(cname)

        # Attachments (just count check)
        c_attach = conn.execute("SELECT COUNT(*) FROM attachments").fetchone()[0]
        if c_attach > main_attachment_count:
            print(f"  WARNING: {cname} has {c_attach} attachments vs {main_attachment_count} in main")

        conn.close()
    main.close()

    # Report
    print("=" * 70)
    print("RESULTS")
    print("=" * 70)

    if missing_tasks:
        print(f"\nMISSING TASKS ({len(missing_tasks)}):")
        for tid, info in sorted(missing_tasks.items()):
            print(f"  {tid}: {info['title']} (status={info['status']})")
    else:
        print("\nTasks: OK (canonical DB is a superset of all conflict copies)")

    if status_rollbacks:
        print(f"\nSTATUS ROLLBACKS ({len(status_rollbacks)}):")
        print("These tasks were marked done in a conflict copy but are open in canonical:")
        for tid, info in sorted(status_rollbacks.items()):
            print(f"  {tid}: {info['title']}")
            print(f"    canonical={info['main_status']}, conflict=done at {info['conflict_updated']}")
        print("\nFix with: bloon done <task-id>")
    else:
        print("Status: OK (no completions lost)")

    if missing_sessions:
        print(f"\nMISSING SESSIONS ({len(missing_sessions)}):")
        for sid, info in sorted(missing_sessions.items()):
            print(f"  {sid}: task={info['task_id']}, started={info['started_at']}")
        print("\nFix with direct SQL INSERT into sessions table")
    else:
        print("Sessions: OK")

    if not missing_tasks and not status_rollbacks and not missing_sessions:
        print("\nAll clear. Conflict copies can be safely deleted.")
        print(f"Cleanup: rm \"{directory}/bloon (\"*.db \"{directory}/errors (\"*.log")

if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "~/Dropbox/bloon/"
    audit(target)
```

## Applying Fixes

**Status rollbacks** (most common):
```bash
bloon done pd-117
bloon done pd-120
```

**Missing sessions** (insert directly):
```bash
sqlite3 ~/Dropbox/bloon/bloon.db "INSERT INTO sessions (id, task_id, started_at, model) VALUES ('SESSION_ID', 'TASK_ID', 'TIMESTAMP', 'MODEL');"
```

**Missing tasks** (has not happened yet, but if it does):
```bash
# Export from conflict copy and import to main
sqlite3 "conflict-copy.db" ".dump tasks" | grep "INSERT.*missing-task-id" | sqlite3 ~/Dropbox/bloon/bloon.db
```

## Cleanup

After verifying no data loss, delete all conflict copies from both machines:

```bash
cd ~/Dropbox/bloon/
rm bloon\ \(*.db
rm errors\ \(*.log
```

Dropbox will propagate the deletes to the other machine.

## Prevention

The root cause is always simultaneous writes from two machines. See `~/Dropbox/bloon/SYNC-SETUP.md` for the single-writer discipline and switch hygiene practices. The short version:

1. Only use bloon on one machine at a time
2. Close bloon sessions before switching machines (flushes WAL files)
3. Wait for Dropbox to sync before starting on the other machine

A future improvement could add a lightweight advisory lock (a `bloon.lock` file with hostname and timestamp) to warn when another machine has an active session.
