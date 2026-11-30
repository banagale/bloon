# Edit safety: diffs, history and revert

`bloon edit <id> --tags X` used to replace every tag on the task without a
word. Agents read `--tags` as "add a tag", and it wiped real tag sets several
times before anyone noticed. The fix has three parts, and each covers a
different way a write can go wrong.

1. **Guard the misread spelling.** A bare `--tags` that would drop a tag the
   task already has is refused.
2. **Show every write.** Every `bloon edit` prints a per-field
   `before -> after` diff, so a destructive edit is visible in the transcript
   the moment it happens.
3. **Make the rest recoverable.** Every field change made through bloon is
   recorded with its before and after value. `bloon history` lists the changes
   and `bloon revert` restores an earlier value.

## Tags

| Flag | Meaning |
|---|---|
| `--add-tag a,b` | Add tags. Takes a comma list and can be repeated. This is the normal way to tag. |
| `--rm-tag a` (`--remove-tag`) | Remove tags. Takes a comma list and can be repeated. A tag that is not present is reported, not an error. |
| `--replace-tags a,b` | Overwrite the whole tag set. `--replace-tags ''` clears it. Cannot be combined with the other tag flags. |
| `--tags a` (`--tag`) | Add-only. Allowed when the result keeps every current tag, so it behaves as add. Refused (exit 1) when it would drop one. |

The refusal names the tags that would be lost and prints both likely
intentions as commands:

```text
Refusing to replace tags on pd-1: --tags would drop one, two.
  To add tags:          bloon edit pd-1 --add-tag three
  To replace all tags:  bloon edit pd-1 --replace-tags three
```

Under `--json`, the error document on stderr also carries `would_drop`,
`current_tags`, `add_command` and `replace_command`.

`bloon add --tags` is not guarded. It sets tags on a task that has none yet, so
there is nothing to lose.

The guard follows the CLI rule, "flexible on syntax, strict on semantics".
`--tag`, `--tags`, comma lists and repeated flags are all accepted. A spelling
that could mean "add" or "replace" is not allowed to silently mean the
destructive one.

## Diff output

Each changed field prints as one line. Unchanged fields print nothing.

```text
Updated pd-1
  title: Example task -> Renamed task
  tags: one, two -> one, two, three  (+three)
  done_when: (none) -> - first criterion that is quite long and goes... [76 chars]
```

`description` and `done_when` are flattened to one line and cut to about 48
characters, with the full length in brackets. `bloon history --full` shows
them whole. `--json` returns the updated task plus a `changes` array of
`{"field", "before", "after"}`. Tags and blockers are lists, expectations are
the list of set flags, and other fields keep their stored value.

When every requested value already matches, bloon writes nothing. The command
prints `No changes to <id>: values already match` and `changes` is empty. A
no-op edit therefore does not bump `updated_at` and does not push an unchanged
row through sync.

## History and revert

`db.update_task` records a `field_changed` row in `task_activity` for every
field in `HISTORY_FIELDS` whose value changed: title, priority, due, defer,
owner, tags, blocked_by, parent_id, description, done_when and expectations.
Status keeps its existing `status_changed` row, which history reads as field
`status`. Recording happens inside `update_task`, so it covers every caller
(`edit`, `revert`, `decompose --define`, `done`, `reopen`, `archive`, `block`,
`unblock`), not just `edit`. Each row's metadata holds `field`, `from`, `to`,
the `source` command and the calling agent `session` when one is detected.

```bash
bloon history pd-1                          # newest first, with event numbers
bloon history pd-1 --field tags --json
bloon revert pd-1 --field tags              # undo the latest tags change
bloon revert pd-1 --field done-when --event 418   # undo a specific event
```

`--field` accepts the column name and common spellings: `done-when`,
`done_when`, `parent`, `desc`, `tag`, `blocked`. Anything else is an error that
lists the valid fields.

`revert` restores the `from` value of the chosen event, which is by default
the most recent change to that field. It writes through `update_task`, the
same path as `edit`. The restore therefore syncs, prints a diff, and is itself
recorded, so reverting twice redoes the change. Revert refuses when the
field's current value is not what that event set, because something changed it
later (for example, a sync pull from another machine). `--force` overrides
that check. Parent reverts get the same existence and cycle checks as
`edit --parent`.

### History is per machine

`task_activity` is machine-local (`src/bloon/sync_registry.py`), so history
only knows about edits made on this machine. An edit that arrived through
cloud sync has no history row here, and `revert` says so. The value written
by a revert is an ordinary task edit, and it syncs. Syncing history itself
would mean a new Valt kind for activity rows. It was left out on purpose: the
reported losses all happened on the machine that made the edit, where the
history now lives.

## Replace-all audit

Every write path that replaces a value or a set, and what protects it.

| Surface | Replace-all? | Decision |
|---|---|---|
| `edit --tags` / `--tag` | Was: replaced the whole set | **Guarded.** Refused if it would drop a tag; a superset acts as add. Also recorded. |
| `edit --replace-tags` | Yes, explicitly | Recoverable: recorded, `revert --field tags`. |
| `edit --add-tag` / `--rm-tag` | No, incremental | Recorded. |
| `edit --description` / `--desc` | Replaces the field | Recoverable: recorded, diff shown, `revert --field description`. Not guarded: replacing is what the flag is for. Use comments to append. |
| `edit --done-when` | Replaces the field | Recoverable, as above. Existing guards stay: input must be bullets, and input that normalizes to empty is ignored. |
| `edit --title`, `--owner`, `--due`, `--defer`, `--priority` | Single value | Recoverable: recorded, `revert`. |
| `edit --status` (and `done`, `reopen`, `archive`) | Single value | Recoverable: `status_changed` row, `revert --field status`. |
| `edit --parent` | Single value | Recoverable: recorded, `revert --field parent` (with cycle check). |
| `edit --needs-*` / `--no-needs-*` | No, incremental on expectations | Recorded as `expectations`. |
| `decompose --define` | Replaces done_when | Recoverable: goes through `update_task`, so it is recorded. |
| `decompose --units --refresh --execute` | Updates, creates and deletes plan-created subtasks | Explicit: needs a plan and both flags. Manually added subtasks are never deleted; in-progress and done subtasks are rewritten or deleted only with `--confirm`. Updates are in field history; deleted rows are not. Every applied plan is kept as an attachment version. |
| `decompose --per-item --refresh --execute` | Deletes pending subtasks and regenerates them | Explicit: needs all three flags and only touches pending children rebuilt from done_when. Completed subtasks are kept. Not in field history (rows are deleted). |
| `block --by` / `unblock --from` (freeform) | No, incremental on blocked_by | Recorded as `blocked_by`. |
| `comment --edit N` | Replaces one comment body | Recoverable: the previous body is kept in the `comment_edited` activity row. `bloon log` shows it truncated and `bloon log --json` in full; `comment --edit` puts it back. |
| `comment --delete N` | Deletes one comment | Recoverable the same way: the body is kept in the `comment_deleted` row. |
| `ref` re-add of an existing ref | Was: `INSERT OR REPLACE` wiped label and description | **Fixed.** Upsert keeps any label or description the caller does not pass. `shadow` and `sync` re-add refs on every run and were clearing them. |
| `queue set` | Replaces the queue | Prints the queue it replaced and a `bloon queue set ...` restore command (`previous` in `--json`). The queue is per-worktree state, not task data, so it has no history. |
| `attachment add --primary` | Demotes the old primary | Not destructive: the old attachment stays linked. Re-run `--primary` on it to switch back. |
| `project set-path` | Replaces one config value | Out of scope: machine config, not task data, and the old path is easy to re-detect (`project detect-path`). |
| `add --tags`, `bulk-add` | No: new tasks only | Nothing to lose. |
| Cloud pull | Applies remote rows | Not recorded as history: the change was made, and recorded, on another machine. `revert` refuses unless `--force` when a pull changed the field after a local event. |
