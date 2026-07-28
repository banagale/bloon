"""Bloon cloud sync commands using the Valt SDK.

Requires the 'cloud' extra: pip install bloon[cloud]
"""

import json
import os
import sqlite3
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path

import click
from rich.table import Table

from bloon.cli.common import (
    console,
    error_console,
    get_db,
    task_to_dict,
)
from bloon.cli.main import main
from bloon.db import get_task, list_tasks


def _require_valt(symbol: str = "Valt"):
    """Import and return a symbol from valt.client, or exit with install hint."""
    try:
        from valt import client
        return getattr(client, symbol)
    except ImportError:
        raise SystemExit(
            "The 'valt' package is required for cloud commands.\n"
            "Install it with: uv pip install bloon[cloud]"
        )

# ---------------------------------------------------------------------------
# Cloud config helpers
# ---------------------------------------------------------------------------

CLOUD_CONFIG_PATH = Path.home() / ".config" / "bloon" / "cloud.json"

SCHEMA_VERSION = 1
# Mirrors the server's push token bucket: 60 burst, then one per second.
_PUSH_BURST = 55
_PUSH_INTERVAL = 1.1
_PUSH_MAX_RETRIES = 5

PRODUCER = "bloon"
KIND = "task"


def _load_cloud_config() -> dict | None:
    """Load cloud config from ~/.config/bloon/cloud.json."""
    if not CLOUD_CONFIG_PATH.exists():
        return None
    try:
        return json.loads(CLOUD_CONFIG_PATH.read_text())
    except (json.JSONDecodeError, OSError):
        return None


def _save_cloud_config(config: dict) -> None:
    """Save cloud config atomically with restricted permissions."""
    CLOUD_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        dir=CLOUD_CONFIG_PATH.parent, prefix=".cloud-", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(config, f, indent=2)
            f.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, CLOUD_CONFIG_PATH)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _get_valt_client():
    """Create a Valt client from cloud config. Exits on failure."""
    config = _load_cloud_config()
    if not config:
        error_console.print(
            "[red]Cloud not configured. Run 'bloon cloud setup' first.[/red]"
        )
        raise SystemExit(1)

    api_key = config.get("api_key")
    server_url = config.get("server_url")
    if not api_key or not server_url:
        error_console.print(
            "[red]Invalid cloud config. Run 'bloon cloud setup' to reconfigure.[/red]"
        )
        raise SystemExit(1)

    Valt = _require_valt("Valt")
    return Valt(api_key=api_key, base_url=server_url)


# ---------------------------------------------------------------------------
# Cloud state in bloon.db
# ---------------------------------------------------------------------------


def _ensure_cloud_tables(conn: sqlite3.Connection) -> None:
    """Create cloud sync tables if they don't exist."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS cloud_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS cloud_conflicts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL,
            local_snapshot TEXT NOT NULL,
            remote_snapshot TEXT NOT NULL,
            resolved_at TEXT DEFAULT (datetime('now')),
            resolution TEXT DEFAULT 'server_wins'
        );
        CREATE TABLE IF NOT EXISTS cloud_deletes (
            task_uuid TEXT PRIMARY KEY,
            task_id TEXT,
            deleted_at TEXT DEFAULT (datetime('now')),
            snapshot TEXT
        );
    """)
    _migrate_cloud_deletes(conn)


def _migrate_cloud_deletes(conn: sqlite3.Connection) -> None:
    """Re-key an existing cloud_deletes journal from friendly id to uuid.

    CREATE TABLE IF NOT EXISTS silently leaves an existing table alone, so a
    database created before tombstones moved to uuid keys keeps the old shape
    and every push dies on a missing column. Rows are carried over by joining
    tasks on the friendly id; any whose task no longer exists are dropped,
    since a tombstone for an unknown task cannot be addressed to the remote.
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(cloud_deletes)")}
    if not cols or "task_uuid" in cols:
        return
    conn.executescript("""
        CREATE TABLE cloud_deletes_new (
            task_uuid TEXT PRIMARY KEY,
            task_id TEXT,
            deleted_at TEXT DEFAULT (datetime('now')),
            snapshot TEXT
        );
        INSERT OR IGNORE INTO cloud_deletes_new (task_uuid, task_id, deleted_at, snapshot)
        SELECT t.uuid, d.task_id, d.deleted_at, d.snapshot
          FROM cloud_deletes d JOIN tasks t ON t.id = d.task_id
         WHERE t.uuid IS NOT NULL AND t.uuid != '';
        DROP TABLE cloud_deletes;
        ALTER TABLE cloud_deletes_new RENAME TO cloud_deletes;
    """)
    conn.commit()


def _get_cloud_state(conn: sqlite3.Connection, key: str) -> str | None:
    """Get a cloud state value."""
    _ensure_cloud_tables(conn)
    row = conn.execute(
        "SELECT value FROM cloud_state WHERE key = ?", (key,)
    ).fetchone()
    return row["value"] if row else None


def _set_cloud_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    """Set a cloud state value."""
    _ensure_cloud_tables(conn)
    conn.execute(
        "INSERT OR REPLACE INTO cloud_state (key, value) VALUES (?, ?)",
        (key, value),
    )
    conn.commit()


def _has_local_changes(conn: sqlite3.Connection, task_id: str) -> bool:
    """Whether a task changed locally since the last successful push.

    Derived from updated_at, which every write path already maintains. The
    previous design kept a cloud_dirty table that nothing ever wrote to, so
    this check silently returned False forever and took conflict detection
    and pull --full's orphan guard down with it.
    """
    watermark = _get_cloud_state(conn, "push_watermark")
    if not watermark:
        return True
    row = conn.execute(
        "SELECT 1 FROM tasks WHERE id = ? AND updated_at > ?",
        (task_id, watermark),
    ).fetchone()
    return row is not None


def _remote_is_newer(local_row, remote: dict) -> bool:
    """Whether the remote payload is strictly newer than the local row.

    Compared as ISO strings, which sort chronologically. When either timestamp
    is missing or unreadable this returns True so the row is still applied and,
    if it also changed locally, recorded as a conflict. Failing toward "apply
    and log" keeps the ambiguous case visible instead of dropping it.
    """
    local_updated = str(local_row["updated_at"] or "")
    remote_updated = str(remote.get("updated_at") or "")
    if not local_updated or not remote_updated:
        return True
    return remote_updated > local_updated


def _log_conflict(
    conn: sqlite3.Connection,
    task_id: str,
    local_snapshot: dict,
    remote_snapshot: dict,
) -> None:
    """Log a conflict for audit purposes."""
    conn.execute(
        "INSERT INTO cloud_conflicts (task_id, local_snapshot, remote_snapshot)"
        " VALUES (?, ?, ?)",
        (
            task_id,
            json.dumps(local_snapshot, default=str),
            json.dumps(remote_snapshot, default=str),
        ),
    )
    conn.commit()


def _journal_delete(
    conn: sqlite3.Connection,
    task_uuid: str,
    task_id: str,
    snapshot: dict | None = None,
) -> None:
    """Record a task deletion in the delete journal for sync.

    Keyed by UUID because that is what the remote matches on; the friendly id
    is kept only so the journal is legible to a human.
    """
    conn.execute(
        "INSERT OR REPLACE INTO cloud_deletes (task_uuid, task_id, snapshot)"
        " VALUES (?, ?, ?)",
        (
            task_uuid,
            task_id,
            json.dumps(snapshot, default=str) if snapshot else None,
        ),
    )
    conn.commit()


def _get_pending_deletes(conn: sqlite3.Connection) -> list[str]:
    """UUIDs of tasks pending deletion sync."""
    rows = conn.execute("SELECT task_uuid FROM cloud_deletes").fetchall()
    return [r["task_uuid"] for r in rows]


def _clear_deletes(conn: sqlite3.Connection, task_uuids: list[str]) -> None:
    """Clear delete journal entries (by UUID) after a successful push."""
    if not task_uuids:
        return
    placeholders = ",".join("?" for _ in task_uuids)
    conn.execute(
        f"DELETE FROM cloud_deletes WHERE task_uuid IN ({placeholders})",
        task_uuids,
    )
    conn.commit()


def _gen_comment_sync_id() -> str:
    """Generate a globally unique sync ID for a comment."""
    return str(uuid.uuid4())


# ---------------------------------------------------------------------------
# Task serialization
# ---------------------------------------------------------------------------


def _task_to_entry(task: dict, conn: sqlite3.Connection) -> dict:
    """Serialize a bloon task to a Valt entry dict.

    Archived tasks are synced as normal entries with status=archived.
    is_deleted is reserved for true hard deletes only.
    Comments are excluded from sync content for v1 because comment IDs
    are local autoincrement integers that collide across devices.

    source_id is the task UUID, never the friendly id. Friendly ids come from
    a per-project counter guarded by the SQLite writer lock, which is per-file
    and so per-machine: two machines offline mint the same id for unrelated
    tasks, and Valt upserts by source_id last-writer-wins. Keying on the UUID
    is what stops one machine's task silently overwriting the other's.
    """
    task_dict = task_to_dict(task)
    task_uuid = task["uuid"]
    task_dict["uuid"] = task_uuid
    content = json.dumps(task_dict, default=str)

    metadata = {
        "project": task["project"],
        "status": task["status"],
        "priority": task["priority"],
        "friendly_id": task["id"],
    }
    if task.get("parent_id"):
        metadata["parent_id"] = task["parent_id"]

    return {
        "producer": PRODUCER,
        "kind": KIND,
        "source_id": task_uuid,
        "schema_version": SCHEMA_VERSION,
        "content": content,
        "metadata": metadata,
        "is_deleted": False,
    }


def _entry_to_task_dict(entry) -> dict | None:
    """Deserialize a Valt SyncEntry to a task dict for local DB insertion."""
    if entry.is_deleted:
        return None
    try:
        return json.loads(entry.content)
    except (json.JSONDecodeError, TypeError):
        return None


# ---------------------------------------------------------------------------
# Command group
# ---------------------------------------------------------------------------


@main.group()
def cloud():
    """Cloud sync via Valt."""
    pass


# ---------------------------------------------------------------------------
# bloon cloud setup
# ---------------------------------------------------------------------------


@cloud.command()
@click.option("--server-url", prompt="Valt server URL", help="Valt server URL")
@click.option(
    "--api-key", prompt="API key", hide_input=True, help="Valt API key"
)
def setup(server_url: str, api_key: str):
    """Configure cloud sync (server URL + API key)."""
    server_url = server_url.rstrip("/")

    Valt = _require_valt("Valt")
    ValtError = _require_valt("ValtError")

    try:
        with Valt(api_key=api_key, base_url=server_url) as client:
            # Validate with an authenticated endpoint, not just health
            status = client.sync.status()
            ver = client.health().version
            console.print(
                f"[green]Connected to Valt {ver} "
                f"({status.total_entries} entries)[/green]"
            )
    except ValtError as e:
        error_console.print(f"[red]Connection failed: {e}[/red]")
        raise SystemExit(1)

    _save_cloud_config({"server_url": server_url, "api_key": api_key})
    console.print(f"[green]Cloud config saved to {CLOUD_CONFIG_PATH}[/green]")


# ---------------------------------------------------------------------------
# bloon cloud push
# ---------------------------------------------------------------------------


@cloud.command()
@click.option("-p", "--project", default=None, help="Filter by project")
@click.option(
    "--all", "push_all", is_flag=True, help="Push all tasks including done"
)
@click.option(
    "--dry-run", is_flag=True, help="Show what would be pushed without pushing"
)
def push(project: str | None, push_all: bool, dry_run: bool):
    """Push local tasks to Valt."""
    conn = get_db()
    _ensure_cloud_tables(conn)

    # Recorded before selection so a concurrent edit cannot slip between the
    # query and the completion stamp. See where it is committed below.
    push_started_at = datetime.now().isoformat()

    has_bootstrapped = _get_cloud_state(conn, "bootstrapped") == "true"

    if not has_bootstrapped:
        # Safe bootstrap: probe with pull(limit=1) to detect ANY remote
        # bloon data including tombstones (status() only counts live entries)
        try:
            client = _get_valt_client()
            with client:
                probe = client.sync.pull(
                    cursor=0, limit=1,
                    producers=[PRODUCER], kinds=[KIND],
                )
            if probe.entries:
                error_console.print(
                    "[yellow]Remote already has bloon data. Run "
                    "'bloon cloud pull' first so this machine adopts it "
                    "before pushing.[/yellow]"
                )
                raise SystemExit(1)
        except SystemExit:
            raise
        except Exception as e:
            error_console.print(
                f"[red]Cannot verify remote state: {e}[/red]"
            )
            raise SystemExit(1)

        # Initial sync: push ALL tasks (including done/archived)
        tasks = list_tasks(
            conn, project=project, include_done=True, include_archived=True
        )
        if tasks:
            console.print(
                f"[dim]Initial sync: pushing all {len(tasks)} tasks[/dim]"
            )
    elif push_all:
        tasks = list_tasks(
            conn, project=project, include_done=True, include_archived=True
        )
    else:
        # Everything touched since the last successful push, whatever its
        # status. Selecting only open tasks (the old behaviour) meant closing
        # a task never reached Valt, because a done task drops out of
        # list_tasks() and the dirty set that was supposed to carry it was
        # never populated.
        watermark = _get_cloud_state(conn, "push_watermark")
        if watermark:
            rows = conn.execute(
                "SELECT * FROM tasks WHERE updated_at > ? ORDER BY updated_at",
                (watermark,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM tasks").fetchall()
        tasks = [
            r for r in rows if not project or r["project"] == project
        ]

    if not tasks:
        console.print("[dim]No tasks to push.[/dim]")
        return

    # Collect pending delete tombstones first to enforce exclusivity:
    # a task must not appear as both a regular entry and a tombstone
    pending_deletes = _get_pending_deletes(conn)
    delete_set = set(pending_deletes)

    # Exclude deleted tasks from regular entries
    tasks = [t for t in tasks if t["uuid"] not in delete_set]
    entries = [_task_to_entry(dict(t), conn) for t in tasks]
    delete_entries = [
        {
            "producer": PRODUCER,
            "kind": KIND,
            "source_id": tid,
            "schema_version": SCHEMA_VERSION,
            "content": "{}",
            "metadata": None,
            "is_deleted": True,
        }
        for tid in pending_deletes
    ]

    if dry_run:
        total = len(entries) + len(delete_entries)
        console.print(f"[dim]Would push {total} entries[/dim]")
        for e in entries[:10]:
            console.print(
                f"  {e['source_id']}: "
                f"{json.loads(e['content']).get('title', '?')}"
            )
        for de in delete_entries[:5]:
            console.print(f"  [DELETE] {de['source_id']}")
        remaining = total - min(len(entries), 10) - min(len(delete_entries), 5)
        if remaining > 0:
            console.print(f"  ... and {remaining} more")
        return

    client = _get_valt_client()

    total_created = 0
    total_updated = 0
    total_skipped = 0
    total_deleted = 0
    batch_size = 100

    try:
        Entry = _require_valt("Entry")
        all_entries = entries + delete_entries
        batches = [
            all_entries[i : i + batch_size]
            for i in range(0, len(all_entries), batch_size)
        ]
        with client:
            for n, batch in enumerate(batches):
                # The server allows a burst of 60 push requests and then refills
                # one per second. A full push is far more batches than that, so
                # firing them back to back trips the limiter partway through.
                # Worse, the server raises its 429 inside a TaskGroup, so it
                # escapes as a 500 and the push looks like an unexplained server
                # fault rather than throttling. Pace to the refill rate after the
                # burst, and back off rather than hammering.
                if n >= _PUSH_BURST:
                    time.sleep(_PUSH_INTERVAL)
                entry_objects = [Entry(**e) for e in batch]
                for attempt in range(_PUSH_MAX_RETRIES):
                    try:
                        result = client.sync.push(entries=entry_objects)
                        break
                    except Exception as exc:
                        throttled = "429" in str(exc) or "500" in str(exc)
                        if not throttled or attempt == _PUSH_MAX_RETRIES - 1:
                            raise
                        backoff = _PUSH_INTERVAL * (2 ** (attempt + 1))
                        console.print(
                            f"[dim]batch {n + 1}/{len(batches)} throttled; "
                            f"retrying in {backoff:.0f}s[/dim]"
                        )
                        time.sleep(backoff)
                total_created += result.created
                total_updated += result.updated
                total_skipped += result.skipped
                total_deleted += result.deleted

        _clear_deletes(conn, pending_deletes)
        # Two separate facts, deliberately not one key: last_push_at is when a
        # push last ran (for humans), push_watermark is what the next push
        # selects against. The watermark is the time recorded BEFORE selection,
        # never wall-clock-now on completion: a large push is many round trips,
        # and anything edited while it ran would otherwise land before the
        # completion stamp and never be selected again.
        _set_cloud_state(conn, "push_watermark", push_started_at)
        _set_cloud_state(conn, "last_push_at", datetime.now().isoformat())
        if not has_bootstrapped:
            _set_cloud_state(conn, "bootstrapped", "true")

        parts = [f"{total_created} created", f"{total_updated} updated"]
        parts.append(f"{total_skipped} unchanged")
        if total_deleted:
            parts.append(f"{total_deleted} deleted")
        console.print(
            f"[green]Pushed {len(all_entries)} entries: "
            f"{', '.join(parts)}[/green]"
        )
    except Exception as e:
        error_console.print(f"[red]Push failed: {e}[/red]")
        raise SystemExit(1)


# ---------------------------------------------------------------------------
# bloon cloud pull
# ---------------------------------------------------------------------------


@cloud.command()
@click.option(
    "--full",
    is_flag=True,
    help="Full resync from cursor=0 (rebuilds local from remote)",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Show what would be pulled without applying",
)
def pull(full: bool, dry_run: bool):
    """Pull remote changes from Valt.

    --full rebuilds local state: pulls everything from cursor=0 and removes
    local tasks that are absent from the remote.
    """
    if full and os.environ.get("BLOON_ALLOW_FULL_PULL") != "1":
        error_console.print(
            "[red]'pull --full' deletes every local task absent from the "
            "remote. Its guard for locally-changed tasks was inert until "
            "schema v20, so this has been unsafe. Take a backup, then set "
            "BLOON_ALLOW_FULL_PULL=1 to proceed.[/red]"
        )
        raise SystemExit(1)

    conn = get_db()
    _ensure_cloud_tables(conn)
    # Python's sqlite3 leaves foreign keys OFF, so the ON DELETE CASCADE on
    # child rows does not fire unless it is turned on for this connection.
    conn.execute("PRAGMA foreign_keys = ON")

    cursor = 0
    if not full:
        saved_cursor = _get_cloud_state(conn, "sync_cursor")
        if saved_cursor:
            cursor = int(saved_cursor)

    client = _get_valt_client()

    try:
        with client:
            entries, final_cursor = client.sync.pull_all(
                cursor=cursor,
                producers=[PRODUCER],
                kinds=[KIND],
            )
    except Exception as e:
        ValtStaleCursorError = _require_valt("ValtStaleCursorError")
        if isinstance(e, ValtStaleCursorError):
            error_console.print(
                "[yellow]Cursor is stale. "
                "Re-sync with 'bloon cloud pull --full' (destructive; "
                "see its warning).[/yellow]"
            )
            raise SystemExit(1)
        error_console.print(f"[red]Pull failed: {e}[/red]")
        raise SystemExit(1)

    if not entries:
        console.print("[dim]No new changes.[/dim]")
        _set_cloud_state(conn, "sync_cursor", str(final_cursor))
        # Also on the nothing-to-do path: a machine already level with the
        # remote is just as bootstrapped as one that applied entries, and
        # skipping this leaves the push guard shut for exactly the machines
        # that are already in sync.
        _set_cloud_state(conn, "bootstrapped", "true")
        return

    if dry_run:
        console.print(f"[dim]Would apply {len(entries)} entries[/dim]")
        for e in entries[:10]:
            action = "DELETE" if e.is_deleted else "UPSERT"
            try:
                title = json.loads(e.content).get("title", "?")
            except (json.JSONDecodeError, TypeError):
                title = "?"
            console.print(f"  [{action}] {e.source_id}: {title}")
        if len(entries) > 10:
            console.print(f"  ... and {len(entries) - 10} more")
        return

    applied = 0
    deleted = 0
    skipped = 0
    conflicts = 0
    remote_uuids: set[str] = set()

    for entry in entries:
        # source_id is a UUID. Resolve identity by UUID only: the friendly id
        # carried in the payload belongs to the machine that wrote it and may
        # already name a different task here.
        task_uuid = entry.source_id
        remote_uuids.add(task_uuid)
        local = conn.execute(
            "SELECT * FROM tasks WHERE uuid = ?", (task_uuid,)
        ).fetchone()

        if entry.is_deleted:
            if local:
                conn.execute(
                    "DELETE FROM tasks WHERE uuid = ?", (task_uuid,)
                )
                conn.commit()
                deleted += 1
            continue

        task_dict = _entry_to_task_dict(entry)
        if not task_dict:
            skipped += 1
            continue

        if local:
            task_id = local["id"]
            # A remote row older than ours is not an update. Applying it
            # anyway (the previous behaviour: remote always won, regardless of
            # age) also rewrote updated_at backwards, after which the row read
            # as unchanged and was never pushed again. That silently discarded
            # the newer local edit.
            if not _remote_is_newer(local, task_dict):
                skipped += 1
                continue
            if _has_local_changes(conn, task_id):
                conflicts += 1
                _log_conflict(conn, task_id, dict(local), task_dict)
                error_console.print(
                    f"[yellow]Conflict on {task_id}: "
                    f"server version wins (local saved to conflicts, "
                    f"see 'bloon cloud conflicts')[/yellow]"
                )
            _apply_remote_task(conn, task_id, task_dict)
            applied += 1
        elif _insert_remote_task(conn, task_dict, task_uuid):
            applied += 1
        else:
            skipped += 1

    # Full rebuild: remove local tasks absent from remote. Locally-changed
    # orphans are preserved to the conflict log first. This guard was inert
    # under the old design because it keyed off a table nothing wrote to, so
    # --full would have deleted every local-only task without a trace.
    if full and remote_uuids:
        local_rows = conn.execute("SELECT * FROM tasks").fetchall()
        orphans = [
            r["id"] for r in local_rows if r["uuid"] not in remote_uuids
        ]
        if orphans:
            changed_orphans = [
                oid for oid in orphans if _has_local_changes(conn, oid)
            ]
            for oid in changed_orphans:
                task = get_task(conn, oid)
                if task:
                    _log_conflict(
                        conn, oid, dict(task),
                        {"_reason": "local-only task removed by --full"},
                    )
                    error_console.print(
                        f"[yellow]Preserving locally-changed task "
                        f"{oid} to conflict log[/yellow]"
                    )

            placeholders = ",".join("?" for _ in orphans)
            conn.execute(
                f"DELETE FROM tasks WHERE id IN ({placeholders})",
                list(orphans),
            )
            conn.commit()
            safe = len(orphans) - len(changed_orphans)
            msg_parts = []
            if safe:
                msg_parts.append(f"{safe} unchanged")
            if changed_orphans:
                msg_parts.append(
                    f"{len(changed_orphans)} changed (saved to conflicts)"
                )
            console.print(
                f"[dim]Removed {len(orphans)} local-only tasks: "
                f"{', '.join(msg_parts)}[/dim]"
            )

    _set_cloud_state(conn, "sync_cursor", str(final_cursor))
    _set_cloud_state(conn, "last_pull_at", datetime.now().isoformat())
    # Adopting the remote state IS being bootstrapped. Without this the push
    # guard deadlocks: it refuses to push while remote data exists and tells you
    # to pull first, but only a successful push cleared the flag, so pulling
    # changed nothing and the machine could never push again.
    _set_cloud_state(conn, "bootstrapped", "true")

    parts = [f"{applied} applied"]
    if deleted:
        parts.append(f"{deleted} deleted")
    if skipped:
        parts.append(f"{skipped} skipped")
    if conflicts:
        parts.append(f"{conflicts} conflicts (server wins)")

    console.print(
        f"[green]Pulled {len(entries)} entries: {', '.join(parts)}[/green]"
    )


def _apply_remote_task(
    conn: sqlite3.Connection, task_id: str, task_dict: dict
) -> None:
    """Update a local task with remote data."""
    fields = {
        "title": task_dict.get("title"),
        "project": task_dict.get("project"),
        "status": task_dict.get("status", "open"),
        "priority": task_dict.get("priority", 2),
        "due": task_dict.get("due"),
        "defer": task_dict.get("defer"),
        "owner": task_dict.get("owner"),
        "tags": (
            ",".join(task_dict["tags"]) if task_dict.get("tags") else None
        ),
        "blocked_by": (
            ",".join(task_dict["blocked_by"])
            if task_dict.get("blocked_by")
            else None
        ),
        "parent_id": task_dict.get("parent_id"),
        "description": task_dict.get("description"),
        "done_when": task_dict.get("done_when"),
        "updated_at": task_dict.get(
            "updated_at", datetime.now().isoformat()
        ),
        "completed_at": task_dict.get("completed_at"),
    }

    set_clause = ", ".join(f"{k} = ?" for k in fields)
    values = list(fields.values()) + [task_id]
    conn.execute(f"UPDATE tasks SET {set_clause} WHERE id = ?", values)
    conn.commit()


def _insert_remote_task(
    conn: sqlite3.Connection, task_dict: dict, task_uuid: str
) -> bool:
    """Insert a task arriving from a remote machine. Returns True if inserted.

    The incoming friendly id is kept as-is. It is tempting to remint it locally
    when it is already taken, but parent_id, blocked_by and free-text bodies all
    reference friendly ids: renaming the task here would leave those pointing at
    whatever happens to hold that id locally, which is a real but unrelated task.
    That fails open, producing a plausible wrong edge rather than an error.

    Machines are therefore given disjoint friendly-id ranges so an imported id
    cannot collide. If one does anyway, that invariant is broken and the right
    response is to refuse the row loudly, not to paper over it.
    """
    incoming_id = task_dict["id"]
    taken = conn.execute(
        "SELECT uuid FROM tasks WHERE id = ?", (incoming_id,)
    ).fetchone()
    if taken and taken["uuid"] != task_uuid:
        error_console.print(
            f"[red]Refusing {incoming_id}: that id already names a different "
            f"task here (local uuid {taken['uuid']}, incoming {task_uuid}). "
            f"The machines' id ranges have overlapped; reconcile before "
            f"syncing further.[/red]"
        )
        return False

    conn.execute(
        """INSERT OR IGNORE INTO tasks
           (id, uuid, title, project, status, priority, due, defer, owner,
            tags, blocked_by, parent_id, description, done_when,
            session_id, session_source, state_reason, expectations,
            created_in_session, created_at, updated_at, completed_at,
            started_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                   ?, ?, ?)""",
        (
            incoming_id,
            task_uuid,
            task_dict["title"],
            task_dict["project"],
            task_dict.get("status", "open"),
            task_dict.get("priority", 2),
            task_dict.get("due"),
            task_dict.get("defer"),
            task_dict.get("owner"),
            ",".join(task_dict["tags"]) if task_dict.get("tags") else None,
            (
                ",".join(task_dict["blocked_by"])
                if task_dict.get("blocked_by")
                else None
            ),
            task_dict.get("parent_id"),
            task_dict.get("description"),
            task_dict.get("done_when"),
            task_dict.get("session_id"),
            task_dict.get("session_source"),
            task_dict.get("state_reason"),
            (
                json.dumps(task_dict["expectations"])
                if isinstance(task_dict.get("expectations"), (dict, list))
                else task_dict.get("expectations")
            ),
            task_dict.get("created_in_session"),
            task_dict.get("created_at", datetime.now().isoformat()),
            task_dict.get("updated_at", datetime.now().isoformat()),
            task_dict.get("completed_at"),
            task_dict.get("started_at"),
        ),
    )
    conn.commit()
    return True


# ---------------------------------------------------------------------------
# bloon cloud status
# ---------------------------------------------------------------------------


@cloud.command()
def status():
    """Show cloud sync status."""
    conn = get_db()
    _ensure_cloud_tables(conn)

    config = _load_cloud_config()
    if not config:
        error_console.print(
            "[red]Cloud not configured. Run 'bloon cloud setup' first.[/red]"
        )
        raise SystemExit(1)

    sync_cursor = _get_cloud_state(conn, "sync_cursor") or "0"
    last_push = _get_cloud_state(conn, "last_push_at") or "never"
    last_pull = _get_cloud_state(conn, "last_pull_at") or "never"

    local_count = conn.execute(
        "SELECT COUNT(*) as cnt FROM tasks WHERE status != 'archived'"
    ).fetchone()["cnt"]

    watermark = _get_cloud_state(conn, "push_watermark")
    if watermark:
        pending_count = conn.execute(
            "SELECT COUNT(*) as cnt FROM tasks WHERE updated_at > ?",
            (watermark,),
        ).fetchone()["cnt"]
    else:
        pending_count = local_count

    conflict_count = conn.execute(
        "SELECT COUNT(*) as cnt FROM cloud_conflicts"
    ).fetchone()["cnt"]

    table = Table(title="Cloud Sync Status")
    table.add_column("Property", style="bold")
    table.add_column("Value")

    table.add_row("Server", config.get("server_url", "?"))
    table.add_row("Sync Cursor", sync_cursor)
    table.add_row("Last Push", last_push)
    table.add_row("Last Pull", last_pull)
    table.add_row("Local Tasks", str(local_count))
    table.add_row("Pending (unpushed)", str(pending_count))
    table.add_row("Conflicts Logged", str(conflict_count))

    console.print(table)

    # Remote status
    try:
        client = _get_valt_client()
        with client:
            remote_status = client.sync.status()

        remote_table = Table(title="Remote Status")
        remote_table.add_column("Property", style="bold")
        remote_table.add_column("Value")

        bloon_entries = remote_status.entries_by_producer.get("bloon", 0)
        remote_table.add_row("Bloon Entries", str(bloon_entries))
        remote_table.add_row("Total Entries", str(remote_status.total_entries))
        remote_table.add_row(
            "Highest Seq", str(remote_status.highest_change_seq)
        )

        if remote_status.devices:
            devices = ", ".join(d.name for d in remote_status.devices)
            remote_table.add_row("Devices", devices)

        console.print()
        console.print(remote_table)

        behind = remote_status.highest_change_seq - int(sync_cursor)
        if behind > 0:
            console.print(
                f"\n[yellow]Behind by {behind} change(s). "
                f"Run 'bloon cloud pull' to sync.[/yellow]"
            )
        elif pending_count > 0:
            console.print(
                f"\n[yellow]{pending_count} unpushed change(s). "
                f"Run 'bloon cloud push' to sync.[/yellow]"
            )
        else:
            console.print("\n[green]Up to date.[/green]")

    except Exception as e:
        error_console.print(f"\n[dim]Could not reach remote: {e}[/dim]")


# ---------------------------------------------------------------------------
# bloon cloud conflicts
# ---------------------------------------------------------------------------


@cloud.command()
@click.option("-n", "--limit", default=20, help="How many to show")
@click.option("--full", "show_full", is_flag=True, help="Show both snapshots")
def conflicts(limit: int, show_full: bool):
    """Show conflicts where a remote version overwrote a local edit."""
    conn = get_db()
    _ensure_cloud_tables(conn)

    rows = conn.execute(
        "SELECT * FROM cloud_conflicts ORDER BY resolved_at DESC LIMIT ?",
        (limit,),
    ).fetchall()
    if not rows:
        console.print("[dim]No conflicts recorded.[/dim]")
        return

    total = conn.execute(
        "SELECT COUNT(*) as cnt FROM cloud_conflicts"
    ).fetchone()["cnt"]

    table = Table(title=f"Sync Conflicts (showing {len(rows)} of {total})")
    table.add_column("Task", style="bold")
    table.add_column("When")
    table.add_column("Resolution")
    table.add_column("Local title that was overwritten")
    for r in rows:
        try:
            local = json.loads(r["local_snapshot"])
        except (json.JSONDecodeError, TypeError):
            local = {}
        table.add_row(
            r["task_id"],
            str(r["resolved_at"]),
            r["resolution"] or "server_wins",
            str(local.get("title", "?"))[:60],
        )
    console.print(table)

    if show_full:
        for r in rows:
            console.print(f"\n[bold]{r['task_id']}[/bold] @ {r['resolved_at']}")
            console.print("[dim]local:[/dim]")
            console.print(r["local_snapshot"])
            console.print("[dim]remote (applied):[/dim]")
            console.print(r["remote_snapshot"])
    else:
        console.print(
            "\n[dim]Use --full to see the overwritten local versions.[/dim]"
        )
