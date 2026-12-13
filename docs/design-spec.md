# Bloon architecture and local storage

## Overview

Bloon is a CLI-first task manager with one local SQLite database for all
projects. Commands expose JSON for agents and other clients. A task can
organize work through parent and child relationships, point to an external
document, or carry a managed copy of a file. See [Configuration](configuration.md#global-config)
for the database path and [Valt cloud sync](cloud-sync.md) for synchronization
between machines.

The database initializer refuses a schema version newer than the installed
Bloon supports, or more than one version row, before running migrations or
repairs. Upgrade the CLI to a version that supports the database.

## Attachments

| Use | What Bloon keeps |
|---|---|
| Typed reference | A pointer, such as a URL, external issue ID or file path. The referenced content stays at its source. |
| Attachment | A managed copy of the file's bytes. Each task link can carry its own filename and label. |

### Storage strategy

Bloon identifies an attachment by the SHA-256 of the original bytes and records
the original byte count. A file argument is read once, and the hash describes
exactly the bytes that are stored. Identical bytes share one stored blob even
when attached to several tasks, whether they arrive as a file or on stdin.

| Original size | Storage |
|---|---|
| Below 256 bytes | Uncompressed SQLite BLOB. |
| 256 through 524,287 bytes | SQLite BLOB compressed with zstd level 3. |
| 524,288 bytes (512 KiB) or more | Uncompressed hash-named file in `files/` beside the database. |

External writes use a temporary file in the managed directory followed by a
rename into place, and the placed file is checked against its hash. A failed
write or rename is an error, never a silent success. Inline reads decompress transparently and return the
original bytes. Compression does not change the hash or the size that
attachment commands report.

### Missing external file behavior

The database can retain the hash, original size and task links after an
external file goes missing. `bloon attachment list TASK --json` exposes the
storage and compression mode and reports the missing file's status. An export
or read needs the bytes themselves.

Run `bloon verify --attachments` to identify missing external files. It
checks existence. Attaching the same bytes again, as a file or on stdin,
restores missing or corrupt stored content before linking it. Bloon checks an
external file against its hash, and inline content after decompression
against its hash and size, before treating the content as already stored. If
the restore fails, the command reports the error and adds no link. You can also restore the
original bytes from your backup under their hash filename in the sibling
`files/` directory, then verify again and retry the export.

### Moving a file into Bloon

`bloon attachment add TASK FILE --move` deletes the source only after its
bytes are stored, verified and linked to the task. A storage, restore or link
failure keeps the source, and a failed `--primary` link keeps the task's
existing primary. A source inside Bloon's managed `files/` storage, including
a link that resolves there, is refused before anything is stored.

To dispose of the source, Bloon first renames it aside in its own directory,
then checks that the renamed file is the one it read, by device, inode, size
and modification time before and after hashing it again. Only that verified
file is deleted, so a file swapped into the source path meanwhile is never
touched. If Bloon detects a source change, it keeps the captured bytes,
returns the source to its path and exits nonzero. For a primary move, Bloon
rolls back the attempted link change in the same transaction, preserving the
previous primary. Other moves keep the link to the captured bytes. If the
source path was recreated meanwhile, the source stays beside it under a hidden
`.NAME.bloon-move-*` name, which the error reports. See
[Backup considerations](#backup-considerations).

### Garbage collection

`bloon gc --attachments --dry-run` previews attachment blobs with no
remaining task links. After reviewing the list, run `bloon gc --attachments`
to remove the orphaned rows and their external files. Bloon checks that each
file path stays inside managed storage and tolerates an already missing file.

Collection and attachment share SQLite's write lock. An attachment stores and
links its content in one transaction. Collection deletes each candidate in its
own transaction, rechecking that it is still unlinked, so content linked after
the preview or orphan list is kept. An external file is renamed aside before
its row is deleted and is unlinked only after that deletion commits. If the
row deletion fails, the file is renamed back. A cleanup failure after commit
reports the path of the remaining file. GC continues processing the other
candidates, reports each failure separately from successful deletions and
exits nonzero if any failed.

### Task deletion behavior

Removing an attachment link or deleting a task removes the corresponding task
links. Blobs shared by other tasks remain in use. When the last link is gone,
the blob becomes eligible for explicit orphan collection.

### Backup considerations

Keep two components from the same point in time. Use SQLite's backup API
or another SQLite-consistent backup method for the database, and preserve
the sibling `files/` directory. Pause Bloon and sync writes for the duration
of both captures so attachment changes cannot separate the database snapshot
from its external contents.

To restore, stop Bloon writers and sync, then restore the matched database
and `files/` copy together. Keep `files/` directly beside the restored
database. Open the restored copy with sync disabled and run
`bloon verify --attachments` before resuming work and sync.

### Migrate legacy inline attachments to compression

Older uncompressed SQLite attachments remain readable. To compress eligible
rows in place, first take a complete backup, then run
`bloon attachment migrate-compress`. The command rewrites uncompressed
inline blobs of at least 256 bytes using zstd level 3. It preserves their
original SHA-256, original size and task links. External files stay as they
are. The migration is repeatable because it skips already-compressed rows
and payloads below the threshold. Reads continue to return the original bytes.

## Artifact collection

Use [`bloon attachment add`](commands.md#attachments) to store managed copies of scratch files on a task.

## Design decisions

SQLite provides transactions, indexed queries and parent links across
projects in one database. Typed references let a task point to material that
has its own owner. Inline storage keeps small managed attachments together
with their task metadata, and external storage keeps larger payloads out of
the database. The content hash allows both storage paths to share the same
attachment identity.
