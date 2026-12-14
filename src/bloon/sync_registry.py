"""Which tables travel through Valt sync, and which stay on one machine.

Every table in a Bloon database must appear in exactly one of the two maps
below. A regression test enforces it, so a new content-bearing table cannot
be added without a decision: give it a sync kind, or record here why it is
machine-local. The Dropbox era carried every table for free; losing one
silently is how every comment and attachment once stayed on one machine.

For synced tables, ``local_columns`` lists the columns that are deliberately
not carried. Every other column is carried, either verbatim or by resolving a
task UUID to the receiving machine's friendly id. ``fingerprint_sql`` selects
the carried state in a machine-independent form (task UUIDs, never local
autoincrement ids or friendly ids) so two databases can be compared for sync
fidelity.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class SyncedTable:
    kind: str
    local_columns: dict[str, str] = field(default_factory=dict)
    fingerprint_sql: str | None = None


SYNCED_TABLES: dict[str, SyncedTable] = {
    "tasks": SyncedTable(kind="task"),
    "task_comments": SyncedTable(
        kind="comment",
        local_columns={"id": "local autoincrement; sync identity is sync_id"},
        fingerprint_sql=(
            "SELECT c.sync_id, t.uuid, c.body, c.created_at, c.updated_at "
            "FROM task_comments c JOIN tasks t ON t.id = c.task_id ORDER BY c.sync_id"
        ),
    ),
    "task_refs": SyncedTable(
        kind="ref",
        fingerprint_sql=(
            "SELECT t.uuid, r.ref_type, r.ref_value, r.label, r.description "
            "FROM task_refs r JOIN tasks t ON t.id = r.task_id ORDER BY 1, 2, 3"
        ),
    ),
    "task_links": SyncedTable(
        kind="link",
        local_columns={"id": "local autoincrement; identity is (source, target, type)"},
        fingerprint_sql=(
            "SELECT s.uuid, t.uuid, l.link_type, l.created_at FROM task_links l "
            "JOIN tasks s ON s.id = l.source_task_id "
            "JOIN tasks t ON t.id = l.target_task_id ORDER BY 1, 2, 3"
        ),
    ),
    "task_aliases": SyncedTable(
        kind="alias",
        fingerprint_sql=(
            "SELECT old_id, new_id, moved_at, session_id FROM task_aliases ORDER BY old_id"
        ),
    ),
    "project_renames": SyncedTable(
        kind="project_rename",
        fingerprint_sql=(
            "SELECT sync_id, project, old_name, new_name, old_prefix, new_prefix, max_seq, "
            "reserved, renamed_at, reserved_at, session_id FROM project_renames ORDER BY sync_id"
        ),
    ),
    "task_attachments": SyncedTable(
        kind="task_attachment",
        fingerprint_sql=(
            "SELECT t.uuid, a.hash, a.label, a.filename, a.mime_type, a.added_at "
            "FROM task_attachments a JOIN tasks t ON t.id = a.task_id ORDER BY 1, 2"
        ),
    ),
    "attachments": SyncedTable(
        kind="attachment",
        local_columns={
            "created_at": "local storage time of the blob, not task content",
        },
        # content/compression/external_path are a storage representation; the
        # fidelity check compares decoded bytes separately.
        fingerprint_sql="SELECT hash, size FROM attachments ORDER BY hash",
    ),
}

MACHINE_LOCAL_TABLES: dict[str, str] = {
    "schema_version": "per-database migration state",
    "sqlite_sequence": "SQLite internal autoincrement bookkeeping",
    "projects": (
        "local checkout paths and allocation counters; synced rename records update "
        "or create registrations, and synced numeric IDs can recover a missing prefix "
        "and sequence (docs/cloud-sync.md)"
    ),
    "task_events": "deprecated; superseded by task_activity and no longer written",
    "task_activity": (
        "audit log of state changes, field-level edit history (bloon history/revert) "
        "and session events on this machine; "
        "decision: machine-local (revisit if cross-machine history is wanted)"
    ),
    "sessions": "agent sessions on this machine, with local transcript paths",
    "task_work_log": "per-session work log on this machine",
    "work_queue": "per-worktree work queue",
    "focus": "per-worktree focus",
    "cloud_state": "sync cursors, watermarks and status",
    "cloud_conflicts": "audit log of conflicts resolved on this machine",
    "cloud_deletes": "outgoing task tombstone journal",
    "cloud_pending_parents": "deferred parent links awaiting their parent task",
    "cloud_remote_applied": "task rows a pull wrote, so they are not pushed back as local edits",
    "cloud_pushed_versions": "task row versions a project-scoped push already sent",
    "cloud_detachments": "tasks a pull moved to the root, until a push tells peers",
    "cloud_pending_content": "pulled content awaiting its task, blob or chunks",
    "cloud_task_tombstones": "task UUIDs known to be deleted, to drop orphans",
    "sync_outbox": "outgoing content change journal",
    "sync_apply_guard": "transaction-scoped echo suppression during pull",
}

CONTENT_KINDS: tuple[str, ...] = tuple(
    t.kind for name, t in SYNCED_TABLES.items() if name != "tasks"
)
