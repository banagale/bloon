"""Bloon cloud sync commands using the Valt SDK.

Requires the 'cloud' extra: pip install bloon[cloud]
"""

import json
import os
import sqlite3
import tempfile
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
        CREATE TABLE IF NOT EXISTS cloud_dirty (
            task_id TEXT PRIMARY KEY,
            dirtied_at TEXT DEFAULT (datetime('now')),
            FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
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
            task_id TEXT PRIMARY KEY,
            deleted_at TEXT DEFAULT (datetime('now')),
            snapshot TEXT
        );
    """)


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


def _is_dirty(conn: sqlite3.Connection, task_id: str) -> bool:
    """Check if a task has unpushed local changes."""
    row = conn.execute(
        "SELECT 1 FROM cloud_dirty WHERE task_id = ?", (task_id,)
    ).fetchone()
    return row is not None


def _mark_dirty(conn: sqlite3.Connection, task_id: str) -> None:
    """Mark a task as having unpushed local changes."""
    conn.execute(
        "INSERT OR REPLACE INTO cloud_dirty (task_id) VALUES (?)",
        (task_id,),
    )
    conn.commit()


def _clear_dirty(conn: sqlite3.Connection, task_ids: list[str]) -> None:
    """Clear dirty flags for successfully pushed tasks."""
    if not task_ids:
        return
    placeholders = ",".join("?" for _ in task_ids)
    conn.execute(
        f"DELETE FROM cloud_dirty WHERE task_id IN ({placeholders})",
        task_ids,
    )
    conn.commit()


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
    conn: sqlite3.Connection, task_id: str, snapshot: dict | None = None
) -> None:
    """Record a task deletion in the delete journal for sync."""
    conn.execute(
        "INSERT OR REPLACE INTO cloud_deletes (task_id, snapshot) VALUES (?, ?)",
        (task_id, json.dumps(snapshot, default=str) if snapshot else None),
    )
    conn.commit()


def _get_pending_deletes(conn: sqlite3.Connection) -> list[str]:
    """Get task IDs pending deletion sync."""
    rows = conn.execute("SELECT task_id FROM cloud_deletes").fetchall()
    return [r["task_id"] for r in rows]


def _clear_deletes(conn: sqlite3.Connection, task_ids: list[str]) -> None:
    """Clear delete journal entries after successful push."""
    if not task_ids:
        return
    placeholders = ",".join("?" for _ in task_ids)
    conn.execute(
        f"DELETE FROM cloud_deletes WHERE task_id IN ({placeholders})",
        task_ids,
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
    """
    task_dict = task_to_dict(task)
    content = json.dumps(task_dict, default=str)

    metadata = {
        "project": task["project"],
        "status": task["status"],
        "priority": task["priority"],
    }
    if task.get("parent_id"):
        metadata["parent_id"] = task["parent_id"]

    return {
        "producer": PRODUCER,
        "kind": KIND,
        "source_id": task["id"],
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
                    "[yellow]Remote already has bloon data. "
                    "Run 'bloon cloud pull --full' first to avoid "
                    "overwriting newer remote data.[/yellow]"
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
        # Normal push: open/in-progress tasks + dirty tasks
        tasks = list_tasks(conn, project=project)
        # Add done/archived tasks that are in the dirty set
        dirty_ids = {
            r["task_id"]
            for r in conn.execute("SELECT task_id FROM cloud_dirty").fetchall()
        }
        if dirty_ids:
            existing_ids = {t["id"] for t in tasks}
            for did in dirty_ids:
                if did not in existing_ids:
                    t = get_task(conn, did)
                    if t and (not project or t["project"] == project):
                        tasks.append(t)

    if not tasks:
        console.print("[dim]No tasks to push.[/dim]")
        return

    # Collect pending delete tombstones first to enforce exclusivity:
    # a task must not appear as both a regular entry and a tombstone
    pending_deletes = _get_pending_deletes(conn)
    delete_set = set(pending_deletes)

    # Exclude deleted tasks from regular entries
    tasks = [t for t in tasks if t["id"] not in delete_set]
    entries = [_task_to_entry(dict(t), conn) for t in tasks]
    pushed_ids = [t["id"] for t in tasks]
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
        with client:
            for i in range(0, len(all_entries), batch_size):
                batch = all_entries[i : i + batch_size]
                entry_objects = [Entry(**e) for e in batch]
                result = client.sync.push(entries=entry_objects)
                total_created += result.created
                total_updated += result.updated
                total_skipped += result.skipped
                total_deleted += result.deleted

        _clear_dirty(conn, pushed_ids)
        _clear_deletes(conn, pending_deletes)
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
    conn = get_db()
    _ensure_cloud_tables(conn)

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
                "Run 'bloon cloud pull --full' to resync.[/yellow]"
            )
            raise SystemExit(1)
        error_console.print(f"[red]Pull failed: {e}[/red]")
        raise SystemExit(1)

    if not entries:
        console.print("[dim]No new changes.[/dim]")
        _set_cloud_state(conn, "sync_cursor", str(final_cursor))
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
    remote_ids: set[str] = set()

    for entry in entries:
        task_id = entry.source_id
        remote_ids.add(task_id)

        if entry.is_deleted:
            existing = get_task(conn, task_id)
            if existing:
                conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
                conn.commit()
                deleted += 1
            continue

        task_dict = _entry_to_task_dict(entry)
        if not task_dict:
            skipped += 1
            continue

        existing = get_task(conn, task_id)

        if existing:
            # Conflict: task is dirty locally AND changed remotely
            if _is_dirty(conn, task_id):
                conflicts += 1
                # Log the conflict before overwriting
                _log_conflict(conn, task_id, dict(existing), task_dict)
                error_console.print(
                    f"[yellow]Conflict on {task_id}: "
                    f"server version wins (local saved to conflicts)[/yellow]"
                )

            _apply_remote_task(conn, task_id, task_dict)
            # Clear dirty flag since we accepted the remote version
            _clear_dirty(conn, [task_id])
            applied += 1
        else:
            _insert_remote_task(conn, task_dict)
            applied += 1

    # Full rebuild: remove local tasks absent from remote
    # Dirty local-only tasks are preserved to conflict storage first
    if full and remote_ids:
        local_rows = conn.execute(
            "SELECT * FROM tasks"
        ).fetchall()
        local_ids = {r["id"] for r in local_rows}
        orphans = local_ids - remote_ids
        if orphans:
            # Preserve dirty orphans to conflict log before deletion
            dirty_orphans = [
                oid for oid in orphans if _is_dirty(conn, oid)
            ]
            for oid in dirty_orphans:
                task = get_task(conn, oid)
                if task:
                    _log_conflict(
                        conn, oid, dict(task),
                        {"_reason": "local-only task removed by --full"},
                    )
                    error_console.print(
                        f"[yellow]Preserving dirty local task "
                        f"{oid} to conflict log[/yellow]"
                    )

            placeholders = ",".join("?" for _ in orphans)
            conn.execute(
                f"DELETE FROM tasks WHERE id IN ({placeholders})",
                list(orphans),
            )
            conn.commit()
            safe = len(orphans) - len(dirty_orphans)
            msg_parts = []
            if safe:
                msg_parts.append(f"{safe} clean")
            if dirty_orphans:
                msg_parts.append(
                    f"{len(dirty_orphans)} dirty (saved to conflicts)"
                )
            console.print(
                f"[dim]Removed {len(orphans)} local-only tasks: "
                f"{', '.join(msg_parts)}[/dim]"
            )

    _set_cloud_state(conn, "sync_cursor", str(final_cursor))
    _set_cloud_state(conn, "last_pull_at", datetime.now().isoformat())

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


def _insert_remote_task(conn: sqlite3.Connection, task_dict: dict) -> None:
    """Insert a new task from remote data."""
    conn.execute(
        """INSERT OR IGNORE INTO tasks
           (id, title, project, status, priority, due, defer, owner,
            tags, blocked_by, parent_id, description, done_when,
            created_in_session, created_at, updated_at, completed_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            task_dict["id"],
            task_dict["title"],
            task_dict["project"],
            task_dict.get("status", "open"),
            task_dict.get("priority", 2),
            task_dict.get("due"),
            task_dict.get("defer"),
            task_dict.get("owner"),
            (
                ",".join(task_dict["tags"])
                if task_dict.get("tags")
                else None
            ),
            (
                ",".join(task_dict["blocked_by"])
                if task_dict.get("blocked_by")
                else None
            ),
            task_dict.get("parent_id"),
            task_dict.get("description"),
            task_dict.get("done_when"),
            task_dict.get("created_in_session"),
            task_dict.get("created_at", datetime.now().isoformat()),
            task_dict.get("updated_at", datetime.now().isoformat()),
            task_dict.get("completed_at"),
        ),
    )
    conn.commit()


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

    dirty_count = conn.execute(
        "SELECT COUNT(*) as cnt FROM cloud_dirty"
    ).fetchone()["cnt"]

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
    table.add_row("Dirty (unpushed)", str(dirty_count))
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
        elif dirty_count > 0:
            console.print(
                f"\n[yellow]{dirty_count} unpushed change(s). "
                f"Run 'bloon cloud push' to sync.[/yellow]"
            )
        else:
            console.print("\n[green]Up to date.[/green]")

    except Exception as e:
        error_console.print(f"\n[dim]Could not reach remote: {e}[/dim]")
