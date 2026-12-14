"""Field-level edit safety: tag guards, before/after diffs, history and revert.

``bloon edit`` used to replace every tag when given ``--tags``, silently. The
pieces here make every task edit visible (a per-field diff), refuse the one
replace-all spelling agents misread as "add", and make the remaining
replace-all fields recoverable: ``update_task`` records each changed field in
task_activity, ``bloon history`` lists those rows and ``bloon revert`` writes
an earlier value back through the normal update path.

task_activity is machine-local (see sync_registry.py), so history and revert
only know about edits made on this machine. The reverted value itself is an
ordinary task write and syncs like any other edit.
"""

from __future__ import annotations

import json
import shlex
import sqlite3
from collections.abc import Iterable

import click
from rich.markup import escape

from bloon.cli.common import (
    TASK_ID,
    console,
    detect_session_info,
    fail,
    get_db,
    task_to_dict,
)
from bloon.cli.main import main
from bloon.db import (
    HISTORY_FIELDS,
    get_field_history,
    get_task,
    has_deferred_parent,
    update_task,
)

# Fields shown in an edit diff, in display order, with their text labels.
DIFF_FIELDS: tuple[tuple[str, str], ...] = (
    ("title", "title"),
    ("status", "status"),
    ("priority", "priority"),
    ("due", "due"),
    ("defer", "defer"),
    ("owner", "owner"),
    ("tags", "tags"),
    ("parent_id", "parent"),
    ("blocked_by", "blocked_by"),
    ("expectations", "expectations"),
    ("description", "description"),
    ("done_when", "done_when"),
)

LONG_TEXT_FIELDS = {"description", "done_when"}
LIST_FIELDS = {"tags", "blocked_by"}
REVERTIBLE_FIELDS = ("status", *HISTORY_FIELDS)

# Spellings accepted for --field. Flexible on syntax, strict on semantics:
# every alias names exactly one column, and anything else is an error.
FIELD_ALIASES = {
    "parent": "parent_id",
    "desc": "description",
    "tag": "tags",
    "criteria": "done_when",
    "donewhen": "done_when",
    "blocked": "blocked_by",
    "blockers": "blocked_by",
    "blocker": "blocked_by",
    "expectation": "expectations",
    "prio": "priority",
}


# =============================================================================
# Tags
# =============================================================================


def split_tags(value: str | None) -> list[str]:
    """Stored comma-separated tags as an ordered, de-duplicated list."""
    return parse_tag_values([value] if value else [])


def parse_tag_values(values: Iterable[str]) -> list[str]:
    """Flatten repeated and comma-separated tag options into one ordered list."""
    tags: list[str] = []
    seen: set[str] = set()
    for value in values:
        for part in (value or "").split(","):
            tag = part.strip()
            if tag and tag.lower() not in seen:
                seen.add(tag.lower())
                tags.append(tag)
    return tags


def format_tags(value: str | list[str] | None) -> str:
    """Tags for display: always ", " separated, whatever the stored form."""
    if isinstance(value, str) or value is None:
        value = split_tags(value)
    return ", ".join(value)


def join_tags(tags: list[str]) -> str | None:
    return ",".join(tags) if tags else None


def tag_guard_hint(task_id: str, current: list[str], requested: list[str]) -> tuple[str, str]:
    """Commands that say what a refused bare --tags most likely meant."""
    new = [t for t in requested if t not in current]
    add_cmd = f"bloon edit {task_id} --add-tag {shlex.quote(','.join(new or requested))}"
    replace_cmd = f"bloon edit {task_id} --replace-tags {shlex.quote(','.join(requested))}"
    return add_cmd, replace_cmd


# =============================================================================
# Diffs
# =============================================================================


def _expectations_value(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return [str(raw)]
    if isinstance(data, dict):
        return sorted(k for k, v in data.items() if v)
    return [str(data)]


def field_value(field: str, raw):
    """A stored column value in its JSON-facing form."""
    if field in LIST_FIELDS:
        return split_tags(raw)
    if field == "expectations":
        return _expectations_value(raw)
    if raw == "":
        return None
    return raw


def compute_changes(before: dict, after: dict) -> list[dict]:
    """Per-field before/after for every diffable field that changed."""
    changes = []
    for field, _label in DIFF_FIELDS:
        old = field_value(field, before.get(field))
        new = field_value(field, after.get(field))
        if old != new:
            changes.append({"field": field, "before": old, "after": new})
    return changes


def short_text(value, width: int = 60) -> str:
    """One-line, bounded rendering of a value for terminal diffs."""
    if value is None or value == [] or value == "":
        return "(none)"
    if isinstance(value, list):
        text = ", ".join(str(v) for v in value)
    else:
        text = str(value)
    flat = " ".join(text.split())
    if len(flat) <= width:
        return flat if "\n" not in text else f"{flat} [{len(text)} chars]"
    return f"{flat[: width - 3]}... [{len(text)} chars]"


def _label(field: str) -> str:
    return dict(DIFF_FIELDS).get(field, field)


def line_diff(before, after) -> str:
    """Line-level diff of two multi-line values: only changed lines, untruncated."""
    import difflib

    old = [] if before is None else str(before).split("\n")
    new = [] if after is None else str(after).split("\n")
    out = []
    kept = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new).get_opcodes():
        if tag == "equal":
            kept += i2 - i1
            continue
        out += [f"  - {line}" for line in old[i1:i2]]
        out += [f"  + {line}" for line in new[j1:j2]]
    if kept:
        out.append(f"  ({kept} unchanged line{'s' if kept != 1 else ''})")
    return "\n".join(out)


def format_change(change: dict, *, full: bool = False, diff: bool = False) -> str:
    field = change["field"]
    before, after = change["before"], change["after"]
    if diff and field in LONG_TEXT_FIELDS and ("\n" in f"{before}{after}"):
        return f"{_label(field)}:\n{line_diff(before, after)}"
    width = 10_000 if full else (48 if field in LONG_TEXT_FIELDS else 80)
    line = f"{_label(field)}: {short_text(before, width)} -> {short_text(after, width)}"
    if field in LIST_FIELDS:
        old = before or []
        new = after or []
        added = [t for t in new if t not in old]
        removed = [t for t in old if t not in new]
        marks = [f"+{t}" for t in added] + [f"-{t}" for t in removed]
        if marks:
            line += f"  ({' '.join(marks)})"
    return line


def print_changes(task_id: str, changes: list[dict], *, verb: str = "Updated") -> None:
    if not changes:
        console.print(f"[yellow]No changes to {task_id}: values already match[/yellow]")
        return
    console.print(f"{verb} [green]{task_id}[/green]")
    for change in changes:
        text = escape(format_change(change, diff=True))
        console.print("  " + text.replace("\n", "\n  "), highlight=False, soft_wrap=True)


def edit_history_meta(source: str, **extra) -> dict:
    session, _runtime = detect_session_info()
    meta = {"source": source, **extra}
    if session:
        meta["session"] = session
    return meta


# =============================================================================
# Parent validation (shared by edit and revert)
# =============================================================================


def parent_error(conn: sqlite3.Connection, task_id: str, parent: str) -> str | None:
    """Why ``parent`` cannot be ``task_id``'s parent, or None if it can."""
    parent_task = get_task(conn, parent)
    if not parent_task:
        return f"Parent task {parent} not found"
    if parent == task_id or parent_task["id"] == task_id:
        return "Task cannot be its own parent"
    # Walk the proposed parent's ancestors with a visited set, so a
    # pre-existing cycle cannot loop forever.
    visited = {task_id}
    ancestor = parent_task
    while ancestor and ancestor.get("parent_id"):
        ancestor_id = ancestor["parent_id"]
        if ancestor_id == task_id:
            return (
                f"Cannot set parent to {parent}: this would place "
                f"{task_id} in its own ancestor chain (cycle)"
            )
        if ancestor_id in visited:
            break
        visited.add(ancestor_id)
        ancestor = get_task(conn, ancestor_id)
    return None


# =============================================================================
# history / revert
# =============================================================================


def normalize_field(name: str, *, json_output: bool = False) -> str:
    key = name.strip().lower().replace("-", "_")
    key = FIELD_ALIASES.get(key.replace("_", ""), FIELD_ALIASES.get(key, key))
    if key not in REVERTIBLE_FIELDS:
        valid = ", ".join(_label(f) for f in REVERTIBLE_FIELDS)
        fail(f"Unknown field '{name}'. Valid fields: {valid}", json_output=json_output)
    return key


def _history_entry_json(entry: dict) -> dict:
    field = entry["field"]
    return {
        "event_id": entry["event_id"],
        "field": field,
        "before": field_value(field, entry["from"]),
        "after": field_value(field, entry["to"]),
        "created_at": entry["created_at"],
        "source": entry["source"],
        "session": entry["session"],
        "reverted_event": entry["reverted_event"],
    }


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option("--field", "field_name", help="Only this field (tags, done_when, parent, ...)")
@click.option("--limit", type=int, default=50, help="Number of changes (default: 50, 0 = all)")
@click.option("--full", is_flag=True, help="Show full values instead of truncated ones")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def history(task_id, field_name, limit, full, json_output):
    """Show field-level edit history for a task, newest first.

    Every write through bloon edit, revert, decompose --define, done, block and
    the other task commands records the before and after value of each field
    it changed. Each row has an event number; pass it to
    `bloon revert <id> --field <name> --event <n>` to restore the value from
    before that change.

    History is recorded per machine: it lists edits made on this machine, not
    edits that arrived through cloud sync.

    \b
    Examples:
        bloon history pd-12
        bloon history pd-12 --field tags
        bloon history pd-12 --field done-when --full
    """
    conn = get_db()
    task = get_task(conn, task_id)
    if not task:
        fail(f"Task {task_id} not found", json_output=json_output)
    task_id = task["id"]
    field = normalize_field(field_name, json_output=json_output) if field_name else None

    entries = get_field_history(conn, task_id, field=field, limit=limit or None)

    if json_output:
        click.echo(
            json.dumps(
                {
                    "task_id": task_id,
                    "scope": "this machine",
                    "changes": [_history_entry_json(e) for e in entries],
                },
                indent=2,
            )
        )
        return

    if not entries:
        what = f" to {_label(field)}" if field else ""
        console.print(f"[dim]No recorded changes{what} for {task_id} on this machine.[/dim]")
        return

    console.print(f"[bold]# {task_id}: field history on this machine (newest first)[/bold]")
    for entry in entries:
        change = _history_entry_json(entry)
        when = (entry["created_at"] or "")[:16].replace("T", " ")
        source = f"  [dim]via {entry['source']}[/dim]" if entry["source"] else ""
        text = escape(format_change(change, full=full))
        console.print(
            f"[cyan]#{entry['event_id']}[/cyan]  {when}  {text}{source}",
            highlight=False,
            soft_wrap=True,
        )
    console.print(f"[dim]Undo one: bloon revert {task_id} --field <name> [--event <n>][/dim]")


def _same(a, b) -> bool:
    return (a in (None, "") and b in (None, "")) or a == b


@main.command()
@click.argument("task_id", type=TASK_ID)
@click.option(
    "--field", "field_name", required=True, help="Field to restore (tags, done_when, ...)"
)
@click.option(
    "--event",
    "event_id",
    type=int,
    default=None,
    help="History event number to undo (default: the most recent change to the field)",
)
@click.option(
    "--force",
    is_flag=True,
    help="Revert even if the field changed since that event (e.g. via sync)",
)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def revert(task_id, field_name, event_id, force, json_output):
    """Restore a field to its value before a recorded change.

    By default this undoes the most recent change to FIELD that was recorded
    on this machine; --event picks an older one from `bloon history`. The
    restore is a normal edit: it syncs, prints a before -> after diff, and is
    itself recorded, so reverting twice puts the value back.

    \b
    Examples:
        bloon revert pd-12 --field tags
        bloon revert pd-12 --field done-when --event 418
    """
    conn = get_db()
    task = get_task(conn, task_id)
    if not task:
        fail(f"Task {task_id} not found", json_output=json_output)
    task_id = task["id"]
    field = normalize_field(field_name, json_output=json_output)

    entries = get_field_history(conn, task_id, field=field)
    if event_id is not None:
        matches = [e for e in entries if e["event_id"] == event_id]
        if not matches:
            fail(
                f"Event #{event_id} is not a recorded {_label(field)} change on {task_id}",
                json_output=json_output,
                hint=f"See: bloon history {task_id} --field {_label(field)}",
            )
        entry = matches[0]
    elif entries:
        entry = entries[0]
    else:
        fail(
            f"No recorded {_label(field)} change for {task_id} on this machine",
            json_output=json_output,
            hint="History is per machine; edits that arrived by sync are not recorded here.",
        )

    current = task.get(field)
    if not force and not _same(current, entry["to"]):
        fail(
            f"{task_id} {_label(field)} changed after event #{entry['event_id']} "
            f"(now {short_text(field_value(field, current))}); not reverting",
            json_output=json_output,
            hint="Pass --force to restore the earlier value anyway.",
        )

    target = entry["from"]
    keep_root = field == "parent_id" and has_deferred_parent(conn, task["uuid"])
    if _same(current, target) and not keep_root:
        changes: list[dict] = []
        updated = task
    else:
        if field == "parent_id" and target:
            error = parent_error(conn, task_id, target)
            if error:
                fail(error, json_output=json_output)
        if field == "status" and not target:
            fail("Cannot revert status to an empty value", json_output=json_output)
        meta = edit_history_meta("revert", reverted_event=entry["event_id"])
        updated = update_task(conn, task_id, history_meta=meta, **{field: target})
        changes = compute_changes(task, updated)

    if json_output:
        doc = task_to_dict(updated)
        doc["changes"] = changes
        doc["reverted_event"] = entry["event_id"]
        click.echo(json.dumps(doc, indent=2))
    else:
        print_changes(task_id, changes, verb=f"Reverted event #{entry['event_id']} on")
