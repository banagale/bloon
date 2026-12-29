"""Coach-then-apply decomposition: the coaching packet, plan apply, refresh, nudges.

``bloon decompose <id>`` prints a coaching packet for the calling agent. The
agent writes a work-unit plan (JSON) and submits it with ``--units @plan.json``;
bloon validates it against the task's items, previews, and with ``--execute``
creates the subtasks, wires ``blocks`` links, adds closing subtasks once at the
parent and attaches the applied plan as a new version.

Pure rules live in :mod:`bloon.decompose_plan`; this module does the database
and output work. See docs/decompose.md.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime

import click
from rich.markup import escape
from rich.table import Table

from bloon.cli.common import console, error_console, fail
from bloon.cli.history import join_tags, split_tags
from bloon.config import ClosingSubtask, get_closing_subtasks, get_db_path, resolve_closing_subtasks
from bloon.db import (
    add_attachment_from_bytes,
    add_comment,
    add_link,
    blocks_path_exists,
    create_task_with_next_id,
    delete_task,
    get_attachment_content,
    get_subtasks,
    get_task,
    get_task_attachments,
    link_attachment,
    remove_link,
    update_task,
)
from bloon.decompose_plan import (
    DESCRIPTION_CHANGE_FRACTION,
    KIND_DESCRIPTIONS,
    KINDS,
    MANAGED_TAGS,
    PLAN_LABEL,
    Item,
    Unit,
    build_items,
    compare_items,
    description_change_fraction,
    is_real_description,
    items_hash,
    normalize_kind,
    plan_json,
    similarity,
    unit_description,
    unit_done_when,
    unit_edges,
    unit_tags,
    validate_plan,
)

TERMINAL = ("done", "archived", "closed")
PROTECTED = ("in_progress", "done", "archived", "closed")

UNIT_RULES: list[str] = [
    "Plan work units, not a checklist. The done_when items are the acceptance contract; "
    "units are how the work gets done.",
    "One deliverable per unit, which a fresh agent session can pick up, land and verify: "
    "a few hours to a day of work for a strong implementer.",
    "One concern per unit. Items about the same problem belong together (its new behavior, "
    "what must be preserved, its manual check, its recon). Two independently fixable problems "
    "never share a unit, even on the same surface, so a hard or poorly defined one stays visible.",
    "Not finer than a deliverable. No unit for a single check that only makes sense beside its "
    "neighbor, or for a heading, an operating constraint, a non-goal or a follow-up note.",
    "Slice from the brief's Implementation Plan when the primary attachment has one; its child "
    "boundaries and steps are the starting cut.",
    "Cover every item exactly once: each item ID goes in one unit, or in parent_items when it is "
    "an integration or close-out criterion no single unit can satisfy.",
    "Items are copied verbatim. Add unit-only criteria (extra_done_when, tagged) only for work the "
    "brief implies but does not list: rollout per host, end-to-end proof, cleanup, sibling-repo "
    "pointers.",
    "Name units by outcome, in plain words. Prefixes like 'Recon:' and 'Rollout:' are fine; a "
    "whole acceptance sentence is not a title.",
    "Wire every real dependency (blocked_by) so the ready set is exactly what can start in "
    "parallel. Order units that touch the same files. A unit that checks other units' output "
    "comes last. Dependencies on issues outside the tree are allowed.",
    "A decision the operator owns is its own gate unit (kind operator), blocking what depends on "
    "it. Work waiting on an unmade decision is marked conditional, not guessed.",
    "Recon gets a unit only for an open question the brief did not settle. It comes first and "
    "blocks what it informs; otherwise the brief is the recon.",
    "Record reality: a unit already landed or under way starts done or in_progress, with "
    "evidence (commits, report paths).",
    "A unit too big for one session that needs its own brief is marked needs_brief; it becomes "
    "a child issue that is briefed and decomposed on its own.",
    "When re-planning, keep landed work where it is: map units onto existing subtasks with "
    "'existing' or the same key, and leave the concern with the most landed work on its subtask.",
    "Small, step-shaped task (a few items that are already steps, one edit surface): use "
    "--per-item, or no subtasks at all.",
    "If the plan has one unit, consider keeping one task with its done_when criteria. "
    "A one-unit plan adds new closing subtasks only when the project config sets a closing list.",
]

SCHEMA_FIELDS: dict[str, str] = {
    "task": "parent task ID (optional, checked when present)",
    "basis.items_hash": "required: the items_hash from this packet; a stale plan is refused",
    "parent_items": "item IDs the parent keeps (integration and close-out criteria)",
    "units[].key": "required: plan-local handle used by blocked_by",
    "units[].title": "required: outcome name",
    "units[].kind": "required: " + " | ".join(KINDS),
    "units[].items": "item IDs (or 1-based item numbers) this unit delivers, copied verbatim",
    "units[].extra_done_when": "unit-only criteria, each with a verification-mode tag",
    "units[].blocked_by": "unit keys or task IDs (inside or outside the tree)",
    "units[].blocks": "task IDs outside the tree that wait on this unit",
    "units[].files": "files the unit touches (shared files must be ordered)",
    "units[].sections": "brief headings the unit needs as start context",
    "units[].commands": "commands the unit needs",
    "units[].proof": "how completion is proven (tests, checks, observations)",
    "units[].gate": "true when only the operator can close it (default for kind operator)",
    "units[].needs_brief": "true to make it a child issue that gets its own brief",
    "units[].conditional": "reason it waits on a decision not yet made",
    "units[].status": "open | in_progress | done (existing progress)",
    "units[].evidence": "commits or report paths backing a non-open status",
    "units[].existing": "subtask ID this unit maps to (refresh or adopting hand-made subtasks)",
    "units[].description": "optional summary placed above the generated description",
}


# ---------------------------------------------------------------------------
# Items, primary attachment, plan versions
# ---------------------------------------------------------------------------


def task_items(done_when: str | None) -> list[Item]:
    """Stable-ID items for a done_when value (empty for none)."""
    from bloon.cli.tasks import assess_clarity, normalize_done_when, parse_done_when

    if not done_when:
        return []
    text = normalize_done_when(done_when)
    if not text.strip():
        return []
    return build_items(parse_done_when(text), clarity=assess_clarity)


def primary_attachment(conn, task_id: str) -> dict | None:
    rows = [a for a in get_task_attachments(conn, task_id) if (a.get("label") or "") == "primary"]
    return rows[-1] if rows else None


def _attachment_text(conn, file_hash: str) -> str | None:
    try:
        data = get_attachment_content(conn, file_hash, get_db_path())
    except Exception:  # noqa: BLE001 - a missing blob only loses the hint
        return None
    if data is None:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def implementation_plan_heading(text: str | None) -> dict | None:
    """The brief's Implementation Plan heading, if it has one."""
    if not text:
        return None
    for number, line in enumerate(text.splitlines(), 1):
        match = _HEADING.match(line)
        if match and re.search(r"implementation plan|diagnostic plan", match.group(2), re.I):
            return {"heading": match.group(2).strip(), "line": number}
    return None


def plan_versions(conn, task_id: str) -> list[dict]:
    """Applied plans attached to the task, oldest first."""
    versions: list[dict] = []
    for att in get_task_attachments(conn, task_id):
        if (att.get("label") or "") != PLAN_LABEL:
            continue
        text = _attachment_text(conn, att["hash"])
        if text is None:
            continue
        try:
            doc = json.loads(text)
        except json.JSONDecodeError:
            continue
        applied = doc.get("applied") if isinstance(doc, dict) else None
        if not isinstance(applied, dict) or not isinstance(applied.get("version"), int):
            continue
        versions.append({"version": applied["version"], "hash": att["hash"], "doc": doc})
    versions.sort(key=lambda v: v["version"])
    return versions


def last_applied(conn, task_id: str) -> dict | None:
    versions = plan_versions(conn, task_id)
    if not versions:
        return None
    latest = versions[-1]
    applied = dict(latest["doc"]["applied"])
    applied["attachment_hash"] = latest["hash"]
    return applied


# ---------------------------------------------------------------------------
# Closing subtasks
# ---------------------------------------------------------------------------


def _closing_kind(entry: dict) -> str | None:
    kind = normalize_kind(entry.get("kind"))
    if kind:
        return kind
    for candidate in (entry.get("id"), entry["title"].split(":")[0]):
        kind = normalize_kind(candidate)
        if kind:
            return kind
    return None


def closing_specs() -> list[dict]:
    return _closing_specs(get_closing_subtasks())


def _closing_specs(entries: list[ClosingSubtask]) -> list[dict]:
    return [
        {
            "title": entry["title"],
            "kind": _closing_kind(entry),
            "prefix": entry["title"].split(":")[0] + ":",
        }
        for entry in entries
    ]


def _existing_closer(spec: dict, subtasks: list[dict], closing_ids: set[str]) -> dict | None:
    for sub in subtasks:
        if sub["id"] in closing_ids and sub["title"].startswith(spec["prefix"]):
            return sub
    for sub in subtasks:
        if sub["title"].startswith(spec["prefix"]):
            return sub
    return None


# ---------------------------------------------------------------------------
# Coaching packet
# ---------------------------------------------------------------------------


def _subtask_origin(sub: dict, unit_by_subtask: dict, closing_ids: set, specs: list) -> str:
    if sub["id"] in unit_by_subtask:
        return "plan"
    if sub["id"] in closing_ids or any(sub["title"].startswith(s["prefix"]) for s in specs):
        return "closing"
    return "manual"


def _example_plan(task_id: str, items: list[Item], basis: str) -> dict:
    ids = [i.id for i in items]
    first, rest = ids[:1], ids[1:]
    middle = rest[: max(1, len(rest) - 1)] if rest else []
    last = rest[len(middle) :] if rest else []
    units: list[dict] = [
        {
            "key": "recon",
            "title": "Recon: settle the open question the brief names",
            "kind": "research",
            "items": first,
            "extra_done_when": [],
            "files": [],
            "proof": "findings recorded as a comment on the parent",
        },
        {
            "key": "build",
            "title": "Outcome-named deliverable",
            "kind": "implementation",
            "items": middle,
            "blocked_by": ["recon"],
            "files": ["src/example.py"],
            "sections": ["Implementation Plan"],
            "commands": ["uv run pytest tests/test_example.py"],
            "proof": "tests/test_example.py passes",
        },
        {
            "key": "approve",
            "title": "Operator approves the dry run",
            "kind": "operator",
            "gate": True,
            "extra_done_when": ["[governance] the operator has reviewed the dry-run output"],
            "blocked_by": ["build"],
        },
    ]
    plan: dict = {
        "task": task_id,
        "basis": {"items_hash": basis},
        "parent_items": last,
        "units": units,
    }
    return plan


def build_packet(conn, task: dict, *, refresh: bool = False) -> dict:
    task_id = task["id"]
    items = task_items(task.get("done_when"))
    basis = items_hash(items)
    primary = primary_attachment(conn, task_id)
    primary_doc = None
    if primary:
        text = _attachment_text(conn, primary["hash"])
        primary_doc = {
            "hash": primary["hash"][:12],
            "filename": primary.get("filename"),
            "implementation_plan": implementation_plan_heading(text),
            "read_command": f"bloon attachment show {primary['hash'][:12]}",
        }

    last = last_applied(conn, task_id)
    unit_by_subtask: dict[str, dict] = {}
    owner_by_item: dict[str, dict] = {}
    closing_ids: set[str] = set()
    if last:
        for unit in last.get("units", []):
            unit_by_subtask[unit["subtask"]] = unit
            for item_id in unit.get("items", []):
                owner_by_item[item_id] = unit
        closing_ids = {c["subtask"] for c in last.get("closing", [])}
    specs = closing_specs()

    subtasks = get_subtasks(conn, task_id)
    sub_by_id = {s["id"]: s for s in subtasks}
    sub_docs = []
    for sub in subtasks:
        unit = unit_by_subtask.get(sub["id"])
        sub_docs.append(
            {
                "id": sub["id"],
                "title": sub["title"],
                "status": sub["status"],
                "origin": _subtask_origin(sub, unit_by_subtask, closing_ids, specs),
                "unit_key": unit["key"] if unit else None,
                "items": list(unit.get("items", [])) if unit else [],
                "tags": split_tags(sub.get("tags")),
            }
        )

    item_docs = []
    for item in items:
        doc = item.to_dict()
        owner = owner_by_item.get(item.id)
        if owner:
            sub = sub_by_id.get(owner["subtask"])
            doc["owner"] = {
                "unit": owner["key"],
                "subtask": owner["subtask"],
                "status": sub["status"] if sub else "missing",
            }
        else:
            doc["owner"] = "parent" if last and item.id in last.get("parent_items", []) else None
        item_docs.append(doc)

    changes = None
    if last:
        last_items = {i["id"]: i["text"] for i in last.get("items", [])}
        current_ids = {i.id for i in items}
        added = [i for i in items if i.id not in last_items]
        removed = [i for i in last_items if i not in current_ids]
        reworded = []
        for item in added:
            best = max(
                removed,
                key=lambda rid: similarity(last_items[rid], item.title),
                default=None,
            )
            if best and similarity(last_items[best], item.title) >= 0.6:
                prev_owner = next(
                    (u for u in last.get("units", []) if best in u.get("items", [])), None
                )
                reworded.append(
                    {
                        "from": best,
                        "to": item.id,
                        "previous_owner": prev_owner["subtask"] if prev_owner else None,
                    }
                )
        changes = {
            "added": [i.id for i in added],
            "removed": removed,
            "possibly_reworded": reworded,
            "uncovered": [d["id"] for d in item_docs if d["owner"] is None],
        }

    plan_path = f"/tmp/{task_id}-plan.json"
    refresh_flag = " --refresh" if (refresh or subtasks) else ""
    packet = {
        "mode": "coach",
        "refresh": bool(refresh or last),
        "task_id": task_id,
        "title": task["title"],
        "item_count": len(items),
        "items_hash": basis,
        "items": item_docs,
        "primary_attachment": primary_doc,
        "subtasks": sub_docs,
        "last_plan": (
            {
                "version": last["version"],
                "applied_at": last.get("applied_at"),
                "attachment_hash": last["attachment_hash"][:12],
                "units": [
                    {
                        "key": u["key"],
                        "subtask": u["subtask"],
                        "kind": u.get("kind"),
                        "title": u.get("title"),
                        "items": u.get("items", []),
                    }
                    for u in last.get("units", [])
                ],
                "parent_items": last.get("parent_items", []),
                "read_command": f"bloon attachment show {last['attachment_hash'][:12]}",
            }
            if last
            else None
        ),
        "changes_since_last_plan": changes,
        "closing_subtasks": [
            {"title": s["title"], "kind": s["kind"], "skipped_when_a_unit_has_kind": s["kind"]}
            for s in specs
        ],
        "small_task": len(items) <= 3 and primary is None,
        "rules": UNIT_RULES,
        "kinds": KIND_DESCRIPTIONS,
        "schema": SCHEMA_FIELDS,
        "example": _example_plan(task_id, items, basis),
        "submit": {
            "write_plan_to": plan_path,
            "preview": f"bloon decompose {task_id} --units @{plan_path}{refresh_flag}",
            "execute": f"bloon decompose {task_id} --units @{plan_path}{refresh_flag} --execute",
            "per_item": f"bloon decompose {task_id} --per-item --execute",
        },
    }
    return packet


def render_packet(packet: dict) -> str:
    """Plain-text coaching packet, meant to be read by the calling agent."""
    out: list[str] = []
    task_id = packet["task_id"]
    head = "REFRESH" if packet["refresh"] else "PLAN"
    out.append(f"# Decompose {task_id}: {packet['title']}  [{head}]")
    out.append("")
    out.append(
        "Plan work units for this task, then submit the plan. bloon validates coverage, "
        "dependencies and size, previews, and creates the subtasks with --execute."
    )
    out.append("")
    primary = packet["primary_attachment"]
    out.append("## Brief")
    if primary:
        line = f"Primary attachment: {primary['filename']} ({primary['hash']})"
        out.append(line)
        plan = primary["implementation_plan"]
        if plan:
            out.append(
                f"Implementation Plan: heading '{plan['heading']}' at line {plan['line']}; "
                "slice units from it."
            )
        else:
            out.append("No Implementation Plan heading found; slice from the brief's structure.")
        out.append(f"Read it: {primary['read_command']}")
    else:
        out.append("No primary attachment. Plan from the description and done_when.")
    out.append("")
    out.append(f"## Items ({packet['item_count']}, items_hash {packet['items_hash']})")
    for item in packet["items"]:
        owner = item["owner"]
        suffix = ""
        if isinstance(owner, dict):
            suffix = f"  <- {owner['subtask']} ({owner['unit']}, {owner['status']})"
        elif owner == "parent":
            suffix = "  <- parent"
        elif packet["last_plan"]:
            suffix = "  <- UNCOVERED"
        hints = f"  [hint: {', '.join(item['hints'])}]" if item["hints"] else ""
        out.append(f"{item['index']:>3}. {item['id']}  {item['text']}{hints}{suffix}")
        if item["description"]:
            for line in item["description"].split("\n"):
                out.append(f"       {line}")
    out.append("")
    if packet["subtasks"]:
        out.append("## Existing subtasks")
        for sub in packet["subtasks"]:
            covered = f" items: {', '.join(sub['items'])}" if sub["items"] else ""
            key = f" unit {sub['unit_key']}" if sub["unit_key"] else ""
            out.append(
                f"- {sub['id']} [{sub['status']}] ({sub['origin']}{key}) {sub['title']}{covered}"
            )
        out.append(
            "Manual subtasks are never deleted. In-progress and done subtasks are rewritten "
            "or deleted only with --confirm."
        )
        out.append("")
    last = packet["last_plan"]
    if last:
        out.append(f"## Last applied plan: v{last['version']} ({last['applied_at']})")
        out.append(f"Read it: {last['read_command']}")
        changes = packet["changes_since_last_plan"]
        if changes:
            if changes["added"]:
                out.append("New items: " + ", ".join(changes["added"]))
            if changes["removed"]:
                out.append("Removed items: " + ", ".join(changes["removed"]))
            for rw in changes["possibly_reworded"]:
                owner = f", owned by {rw['previous_owner']}" if rw["previous_owner"] else ""
                out.append(f"Possibly reworded: {rw['from']} -> {rw['to']}{owner}")
            if changes["uncovered"]:
                out.append("Uncovered now: " + ", ".join(changes["uncovered"]))
        out.append(
            "Re-plan with the same unit keys (or 'existing') so landed work stays on its subtask."
        )
        out.append("")
    out.append("## Unit rules")
    for number, rule in enumerate(packet["rules"], 1):
        out.append(f"{number}. {rule}")
    out.append("")
    out.append("## Kinds")
    for kind, text in packet["kinds"].items():
        out.append(f"- {kind}: {text}")
    out.append("")
    if packet["closing_subtasks"]:
        out.append("## Closing subtask candidates (blocked by every unit when used)")
        for spec in packet["closing_subtasks"]:
            skip = f"; skipped if a unit has kind {spec['kind']}" if spec["kind"] else ""
            out.append(f"- {spec['title']}{skip}")
        out.append("")
    out.append("## Plan schema")
    for name, text in packet["schema"].items():
        out.append(f"- {name}: {text}")
    out.append("")
    out.append("Example:")
    out.append(json.dumps(packet["example"], indent=2))
    out.append("")
    out.append("## Submit")
    submit = packet["submit"]
    out.append(f"Write the plan to {submit['write_plan_to']}, then:")
    out.append(f"  {submit['preview']}            # validate and preview")
    out.append(f"  {submit['execute']}  # create subtasks")
    if packet["small_task"]:
        out.append("")
        out.append(
            "Small task: if the items are already steps, skip units and run "
            f"`{submit['per_item']}`, or work it without subtasks."
        )
    return "\n".join(out)


def print_packet(conn, task: dict, *, refresh: bool, json_output: bool) -> None:
    packet = build_packet(conn, task, refresh=refresh)
    if json_output:
        click.echo(json.dumps(packet, indent=2))
    else:
        click.echo(render_packet(packet))


# ---------------------------------------------------------------------------
# Apply
# ---------------------------------------------------------------------------


def _load_plan_text(raw: str) -> object:
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        fail(
            f"--units is not valid JSON: {exc}",
            hint="Pass the plan as @path/to/plan.json or inline JSON.",
        )


def _resolver(conn):
    def resolve(ref: str) -> str | None:
        task = get_task(conn, ref)
        return task["id"] if task else None

    return resolve


def _has_blocks_link(conn, source: str, target: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM task_links WHERE source_task_id = ? AND target_task_id = ? "
        "AND link_type = 'blocks'",
        (source, target),
    ).fetchone()
    return row is not None


def _refuse(validation, task_id: str) -> None:
    errors = [e.to_dict() for e in validation.errors]
    warnings = [w.to_dict() for w in validation.warnings]
    ctx = click.get_current_context(silent=True)
    json_output = bool(ctx and ctx.params.get("json_output"))
    if not json_output:
        error_console.print(f"[red]Plan for {task_id} refused ({len(errors)} problem(s)):[/red]")
        for err in errors:
            error_console.print(f"  [red]x[/red] {escape(err['code'])}: {escape(err['message'])}")
        for warn in warnings:
            error_console.print(
                f"  [yellow]![/yellow] {escape(warn['code'])}: {escape(warn['message'])}"
            )
    fail(
        f"plan refused: {', '.join(sorted({e['code'] for e in errors}))}",
        extra={"errors": errors, "warnings": warnings},
        hint=f"Fix the plan, or re-run `bloon decompose {task_id}` for a fresh packet.",
    )


def apply_plan(
    conn,
    task: dict,
    raw_plan: str,
    *,
    execute: bool,
    refresh: bool,
    confirm: bool,
    json_output: bool,
) -> None:
    task_id = task["id"]
    items = task_items(task.get("done_when"))
    items_by_id = {i.id: i for i in items}
    data = _load_plan_text(raw_plan)
    subtasks = get_subtasks(conn, task_id)
    sub_by_id = {s["id"]: s for s in subtasks}

    validation = validate_plan(
        data,
        items,
        task_id=task_id,
        resolve_task=_resolver(conn),
        blocks_path=lambda a, b: blocks_path_exists(conn, a, b),
        child_ids=set(sub_by_id),
    )
    if not validation.ok:
        _refuse(validation, task_id)
    plan = validation.plan
    assert plan is not None

    last = last_applied(conn, task_id)
    last_units = {u["key"]: u for u in (last or {}).get("units", [])}
    last_closing = {c["subtask"] for c in (last or {}).get("closing", [])}
    entries, project_closing_list = resolve_closing_subtasks()
    specs = _closing_specs(entries)

    closer_ids = {
        s["id"]
        for s in subtasks
        if s["id"] in last_closing or any(s["title"].startswith(sp["prefix"]) for sp in specs)
    }
    pending_work = [
        s for s in subtasks if s["status"] not in TERMINAL and s["id"] not in closer_ids
    ]
    if execute and pending_work and not refresh:
        fail(
            f"Task {task_id} already has {len(pending_work)} pending subtask(s). "
            "Use --refresh to re-plan onto them.",
            hint=f"bloon decompose {task_id} --refresh shows which items each subtask owns.",
        )

    # ---- map units onto subtasks ---------------------------------------
    task_for_key: dict[str, str] = {key: tid for tid, key in validation.key_for_task.items()}
    claimed = set(task_for_key.values())
    if refresh:
        for unit in plan.units:
            if unit.key in task_for_key:
                continue
            prior = last_units.get(unit.key)
            if prior and prior["subtask"] in sub_by_id and prior["subtask"] not in claimed:
                task_for_key[unit.key] = prior["subtask"]
                claimed.add(prior["subtask"])

    primary = primary_attachment(conn, task_id)
    primary_name = primary.get("filename") if primary else None
    parent_tags = split_tags(task.get("tags"))

    actions: list[dict] = []
    needs_confirm: list[dict] = []
    for unit in plan.units:
        done_when = unit_done_when(unit, items_by_id)
        description = unit_description(unit, parent_id=task_id, primary_name=primary_name)
        tags = unit_tags(unit, parent_tags)
        action: dict = {
            "unit": unit,
            "done_when": done_when,
            "description": description,
            "tags": tags,
            "subtask": task_for_key.get(unit.key),
        }
        sub = sub_by_id.get(action["subtask"]) if action["subtask"] else None
        if sub is None:
            action["action"] = "create"
        else:
            changed = [
                name
                for name, new in (
                    ("title", unit.title),
                    ("done_when", done_when),
                    ("description", description),
                )
                if (sub.get(name) or "") != new
            ]
            if sub["status"] in PROTECTED and changed == ["description"]:
                # The generated description drifts when the brief is renamed;
                # landed work keeps its description rather than demanding a
                # confirmation for a cosmetic change.
                changed = []
                action["description"] = sub.get("description") or ""
            action["changed"] = changed
            if not changed:
                action["action"] = "keep"
            elif sub["status"] in PROTECTED:
                action["action"] = "rewrite"
                needs_confirm.append(
                    {
                        "subtask": sub["id"],
                        "status": sub["status"],
                        "change": "rewrite " + ", ".join(changed),
                    }
                )
            else:
                action["action"] = "update"
        actions.append(action)

    targeted = {a["subtask"] for a in actions if a["subtask"]}
    deletes: list[dict] = []
    if refresh:
        for key, prior in last_units.items():
            sid = prior["subtask"]
            sub = sub_by_id.get(sid)
            if sub is None or sid in targeted:
                continue
            has_children = bool(get_subtasks(conn, sid))
            entry = {"subtask": sid, "unit": key, "status": sub["status"], "title": sub["title"]}
            if sub["status"] in PROTECTED or has_children:
                reason = "has its own subtasks" if has_children else sub["status"]
                needs_confirm.append(
                    {"subtask": sid, "status": sub["status"], "change": f"delete ({reason})"}
                )
            deletes.append(entry)
    deleted_ids = {d["subtask"] for d in deletes}
    plan_owned = targeted | deleted_ids | {u["subtask"] for u in last_units.values()}
    manual = [
        {"id": s["id"], "title": s["title"], "status": s["status"]}
        for s in subtasks
        if s["id"] not in plan_owned and s["id"] not in closer_ids
    ]

    unit_kinds = {u.kind: u.key for u in plan.units}
    closers: list[dict] = []
    for spec in specs:
        if spec["kind"] and spec["kind"] in unit_kinds:
            closers.append(
                {
                    "title": spec["title"],
                    "kind": spec["kind"],
                    "action": "skip",
                    "reason": f"unit '{unit_kinds[spec['kind']]}' has kind {spec['kind']}",
                    "subtask": None,
                }
            )
            continue
        existing = _existing_closer(spec, subtasks, last_closing)
        if existing is not None and existing["id"] not in deleted_ids:
            closers.append(
                {
                    "title": existing["title"],
                    "kind": spec["kind"],
                    "action": "keep",
                    "subtask": existing["id"],
                }
            )
        elif len(plan.units) != 1 or project_closing_list:
            closers.append(
                {"title": spec["title"], "kind": spec["kind"], "action": "create", "subtask": None}
            )

    edges = unit_edges(plan, validation)
    for closer in closers:
        if closer["action"] == "skip":
            continue
        for unit in plan.units:
            edges.append((unit.key, "#" + closer["title"]))

    output: dict = {
        "mode": "execute" if execute else "preview",
        "task_id": task_id,
        "title": task["title"],
        "items_hash": items_hash(items),
        "plan_version": (last["version"] + 1) if last else 1,
        "refresh": refresh,
        "ok": True,
        "warnings": [w.to_dict() for w in validation.warnings],
        "parent_items": plan.parent_items,
        "waves": validation.waves,
        "needs_confirm": needs_confirm,
        "deleted": deletes,
        "manual_subtasks": manual,
    }

    if execute and needs_confirm and not confirm:
        if not json_output:
            error_console.print(
                f"[red]Refresh of {task_id} touches in-progress or done work:[/red]"
            )
            for entry in needs_confirm:
                error_console.print(
                    f"  {escape(entry['subtask'])} {escape(_bracket(entry['status']))}: "
                    f"{escape(entry['change'])}"
                )
        fail(
            f"{len(needs_confirm)} change(s) need --confirm; nothing was changed",
            extra={"needs_confirm": needs_confirm},
            hint="Review the preview, then re-run with --confirm, or keep those units as they are.",
        )

    created: list[str] = []
    links_added: list[dict] = []
    links_skipped: list[dict] = []
    links_removed: list[dict] = []
    plan_attachment = None

    if execute:
        session_id = os.environ.get("CLAUDE_SESSION_ID")
        version = output["plan_version"]
        for entry in deletes:
            delete_task(conn, entry["subtask"])
        for action in actions:
            unit: Unit = action["unit"]
            fields = {
                "title": unit.title,
                "done_when": action["done_when"],
                "description": action["description"],
            }
            if action["action"] == "create":
                new = create_task_with_next_id(
                    conn,
                    title=unit.title,
                    project=task["project"],
                    priority=task.get("priority", 2),
                    parent_id=task_id,
                    description=action["description"],
                    done_when=action["done_when"],
                    tags=join_tags(action["tags"]),
                    created_in_session=session_id,
                )
                action["subtask"] = new["id"]
                created.append(new["id"])
            elif action["action"] in ("update", "rewrite"):
                sub = sub_by_id[action["subtask"]]
                keep = [
                    t
                    for t in split_tags(sub.get("tags"))
                    if t not in action["tags"] and t.lower() not in MANAGED_TAGS
                ]
                fields["tags"] = join_tags(keep + action["tags"])
                update_task(conn, action["subtask"], **fields)
            else:
                sub = sub_by_id[action["subtask"]]
                merged = split_tags(sub.get("tags"))
                merged += [t for t in action["tags"] if t not in merged]
                if join_tags(merged) != sub.get("tags"):
                    update_task(conn, action["subtask"], tags=join_tags(merged))
        for closer in closers:
            if closer["action"] != "create":
                continue
            new = create_task_with_next_id(
                conn,
                title=closer["title"],
                project=task["project"],
                priority=task.get("priority", 2),
                parent_id=task_id,
                created_in_session=session_id,
            )
            closer["subtask"] = new["id"]
            created.append(new["id"])

        id_for: dict[str, str] = {a["unit"].key: a["subtask"] for a in actions}
        for closer in closers:
            if closer["subtask"]:
                id_for["#" + closer["title"]] = closer["subtask"]

        def resolve_node(node: str) -> str | None:
            if node.startswith("@"):
                return node[1:]
            return id_for.get(node)

        desired: set[tuple[str, str]] = set()
        for src, dst in edges:
            a, b = resolve_node(src), resolve_node(dst)
            if not a or not b:
                continue
            desired.add((a, b))
            if _has_blocks_link(conn, a, b):
                continue
            if blocks_path_exists(conn, b, a):
                links_skipped.append({"from": a, "to": b, "reason": "would close a cycle"})
                continue
            add_link(conn, a, "blocks", b)
            links_added.append({"from": a, "to": b})

        if refresh and last:
            for a, b in last.get("links", []):
                if (a, b) in desired:
                    continue
                if remove_link(conn, a, "blocks", b):
                    links_removed.append({"from": a, "to": b})

        for action in actions:
            unit = action["unit"]
            sid = action["subtask"]
            sub = get_task(conn, sid)
            notes: list[str] = []
            if unit.status != "open" and sub and sub["status"] == "open":
                if unit.status == "done":
                    update_task(conn, sid, status="done", state_reason="completed")
                else:
                    update_task(conn, sid, status="in_progress")
                notes.append(f"Recorded as {unit.status} by decompose plan v{version}.")
                if unit.evidence:
                    notes.append("Evidence:\n" + "\n".join(f"- {e}" for e in unit.evidence))
            if action["action"] == "create" and unit.conditional:
                notes.append(
                    f"Conditional: waits on {unit.conditional}. Do not dispatch until decided."
                )
            if notes:
                add_comment(conn, sid, "\n\n".join(notes))

        applied = {
            "version": version,
            "applied_at": datetime.now().isoformat(timespec="seconds"),
            "task": task_id,
            "items_hash": items_hash(items),
            "items": [{"id": i.id, "text": i.title} for i in items],
            "units": [
                {
                    "key": a["unit"].key,
                    "subtask": a["subtask"],
                    "kind": a["unit"].kind,
                    "title": a["unit"].title,
                    "items": list(a["unit"].items),
                }
                for a in actions
            ],
            "closing": [
                {"subtask": c["subtask"], "title": c["title"], "kind": c["kind"]}
                for c in closers
                if c["subtask"]
            ],
            "links": sorted([list(p) for p in desired]),
            "parent_items": list(plan.parent_items),
            "session": session_id,
        }
        doc = {"plan": plan.raw, "applied": applied}
        file_hash, size, _ = add_attachment_from_bytes(conn, plan_json(doc), get_db_path())
        filename = f"{PLAN_LABEL}-v{version}.json"
        link_attachment(conn, task_id, file_hash, PLAN_LABEL, filename, "application/json")
        plan_attachment = {"hash": file_hash[:12], "filename": filename, "version": version}
        summary = (
            f"Applied decompose plan v{version}: {len(plan.units)} unit(s), "
            f"{len(created)} subtask(s) created, {len(deletes)} deleted"
        )
        if plan.parent_items:
            summary += f"; parent keeps {', '.join(plan.parent_items)}"
        add_comment(conn, task_id, summary + f". Plan: {filename}.")

    # ---- report ----------------------------------------------------------
    status_of = {}
    for action in actions:
        sid = action["subtask"]
        if sid:
            current = get_task(conn, sid)
            status_of[action["unit"].key] = current["status"] if current else action["unit"].status
        else:
            status_of[action["unit"].key] = action["unit"].status
    blockers_of: dict[str, list[str]] = {}
    for src, dst in edges:
        if not dst.startswith(("#", "@")):
            blockers_of.setdefault(dst, []).append(src)

    def blocker_done(node: str) -> bool:
        if node.startswith("@"):
            other = get_task(conn, node[1:])
            return bool(other and other["status"] in TERMINAL)
        return status_of.get(node) in TERMINAL

    wave_of = {key: n for n, wave in enumerate(validation.waves, 1) for key in wave}
    unit_docs = []
    for action in actions:
        unit = action["unit"]
        blockers = blockers_of.get(unit.key, [])
        ready = (
            status_of[unit.key] == "open"
            and not unit.conditional
            and not unit.needs_brief
            and all(blocker_done(b) for b in blockers)
        )
        unit_docs.append(
            {
                "key": unit.key,
                "title": unit.title,
                "kind": unit.kind,
                "gate": unit.gate,
                "needs_brief": unit.needs_brief,
                "conditional": unit.conditional,
                "status": status_of[unit.key],
                "items": list(unit.items),
                "extra_done_when": list(unit.extra_done_when),
                "done_when": action["done_when"],
                "blocked_by": [b[1:] if b.startswith("@") else b for b in blockers],
                "blocks": [d[1:] for s, d in edges if s == unit.key and d.startswith("@")],
                "files": list(unit.files),
                "action": action["action"],
                "subtask": action["subtask"],
                "wave": wave_of.get(unit.key),
                "ready_now": ready,
            }
        )
    output["units"] = unit_docs
    output["closing_subtasks"] = closers
    if execute:
        output["created"] = created
        output["links_added"] = links_added
        output["links_skipped"] = links_skipped
        output["links_removed"] = links_removed
        output["plan_attachment"] = plan_attachment

    if json_output:
        click.echo(json.dumps(output, indent=2))
        return
    _print_apply(output, items_by_id)


def _bracket(text: str) -> str:
    return f"[{text}]"


def _print_apply(output: dict, items_by_id: dict[str, Item]) -> None:
    execute = output["mode"] == "execute"
    label = "[green]APPLIED[/green]" if execute else "[yellow]PREVIEW[/yellow]"
    version = output["plan_version"]
    console.print(
        f"\n[bold]{output['task_id']}:[/bold] {escape(output['title'])}  {label} "
        f"[dim](plan v{version}, items_hash {output['items_hash']})[/dim]"
    )
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    for col in ("id", "unit", "kind", "title", "items", "blocked by", "wave", "ready"):
        if col == "title":
            table.add_column(col, overflow="fold", ratio=1)
        else:
            table.add_column(col, no_wrap=True)
    for unit in output["units"]:
        ident = unit["subtask"] or "(new)"
        if unit["action"] not in ("create", "keep"):
            ident += f" {unit['action']}"
        kind = unit["kind"] + (" gate" if unit["gate"] else "")
        flags = []
        if unit["conditional"]:
            flags.append("conditional")
        if unit["needs_brief"]:
            flags.append("needs-brief")
        if unit["status"] != "open":
            flags.append(unit["status"])
        ready = "yes" if unit["ready_now"] else ("/".join(flags) or "no")
        n_items = len(unit["items"]) + len(unit["extra_done_when"])
        table.add_row(
            escape(ident),
            escape(unit["key"]),
            escape(kind),
            escape(unit["title"]),
            str(n_items),
            escape(", ".join(unit["blocked_by"]) or "-"),
            str(unit["wave"] or "-"),
            escape(ready),
        )
    console.print(table)
    if output["parent_items"]:
        console.print(f"[dim]Parent keeps:[/dim] {escape(', '.join(output['parent_items']))}")
    for closer in output["closing_subtasks"]:
        if closer["action"] == "skip":
            console.print(
                f"[dim]Closing skipped:[/dim] {escape(closer['title'])} "
                f"[dim]({escape(closer['reason'])})[/dim]"
            )
        else:
            ident = closer["subtask"] or "(new)"
            console.print(
                f"[dim]Closing ({closer['action']}):[/dim] {escape(ident)} "
                f"{escape(closer['title'])} [dim]blocked by every unit[/dim]"
            )
    if output["waves"]:
        waves = "  |  ".join(", ".join(w) for w in output["waves"])
        console.print(f"[dim]Parallel waves:[/dim] {escape(waves)}")
    for entry in output["deleted"]:
        verb = "deleted" if execute else "will be deleted"
        console.print(
            f"[dim]{verb}:[/dim] {escape(entry['subtask'])} {escape(_bracket(entry['status']))} "
            f"{escape(entry['title'])} [dim](unit {escape(entry['unit'])} left the plan)[/dim]"
        )
    for sub in output["manual_subtasks"]:
        console.print(f"[dim]Manual subtask kept:[/dim] {escape(sub['id'])} {escape(sub['title'])}")
    if output["needs_confirm"]:
        header = (
            "Confirmed changes to in-progress or done work:"
            if execute
            else "Needs --confirm (in-progress or done work):"
        )
        console.print(f"[yellow]{header}[/yellow]")
        for entry in output["needs_confirm"]:
            console.print(
                f"  {escape(entry['subtask'])} {escape(_bracket(entry['status']))}: "
                f"{escape(entry['change'])}"
            )
    for warn in output["warnings"]:
        console.print(f"[yellow]warning[/yellow] {escape(warn['code'])}: {escape(warn['message'])}")
    if execute:
        att = output["plan_attachment"]
        console.print(
            f"[dim]Created {len(output['created'])} subtask(s), {len(output['links_added'])} "
            f"blocks link(s); plan attached as {att['filename']} ({att['hash']})[/dim]"
        )
        for skipped in output["links_skipped"]:
            console.print(
                f"[yellow]Link skipped:[/yellow] {skipped['from']} blocks {skipped['to']} "
                f"({skipped['reason']})"
            )
    else:
        flags = " --refresh" if output["refresh"] else ""
        console.print(
            f"[dim]Run again with{flags} --execute to apply"
            + (" (and --confirm for the changes above)" if output["needs_confirm"] else "")
            + "[/dim]"
        )
    console.print()


# ---------------------------------------------------------------------------
# Definition-change nudges
# ---------------------------------------------------------------------------


def definition_nudge(
    conn,
    task_id: str,
    *,
    before: dict | None,
    after: dict,
    primary_change: str | None = None,
) -> dict | None:
    """A one-line decompose nudge when a task's definition changed materially.

    ``before`` and ``after`` hold ``done_when`` and ``description``. Returns
    None for typo, formatting and status-only edits.
    """
    before = before or {}
    reasons: list[str] = []
    old_items = task_items(before.get("done_when"))
    new_items = task_items(after.get("done_when"))
    change = None
    if new_items and not old_items:
        reasons.append("done_when set")
    elif old_items or new_items:
        change = compare_items(old_items, new_items)
        if change.material:
            parts = []
            if change.added:
                parts.append(f"{len(change.added)} added")
            if change.removed:
                parts.append(f"{len(change.removed)} removed")
            reasons.append("done_when items changed (" + ", ".join(parts) + ")")
    old_desc, new_desc = before.get("description"), after.get("description")
    if old_desc != new_desc:
        if not is_real_description(old_desc) and is_real_description(new_desc):
            reasons.append("description written")
        elif description_change_fraction(old_desc, new_desc) > DESCRIPTION_CHANGE_FRACTION:
            reasons.append("description materially rewritten")
    if primary_change:
        reasons.append(f"primary attachment {primary_change}")
    if not reasons:
        return None

    subtasks = get_subtasks(conn, task_id)
    command = f"bloon decompose {task_id}" + (" --refresh" if subtasks else "")
    message = (
        f"Definition changed ({'; '.join(reasons)}): run `{command}` to plan or refresh subtasks"
    )
    owners: list[str] = []
    if change and change.removed and subtasks:
        last = last_applied(conn, task_id)
        if last:
            by_id = {s["id"]: s for s in subtasks}
            for unit in last.get("units", []):
                if set(unit.get("items", [])) & set(change.removed):
                    sub = by_id.get(unit["subtask"])
                    if sub:
                        owners.append(f"{sub['id']} ({sub['status']})")
    if owners:
        message += "; changed items are owned by " + ", ".join(owners)
    small = len(new_items) <= 3 and not subtasks and primary_attachment(conn, task_id) is None
    if small and new_items:
        message += "; for a few step-shaped items, `--per-item` or no subtasks is fine"
    return {"reasons": reasons, "command": command, "message": message, "owners": owners}


def emit_nudge(nudge: dict | None, *, json_doc: dict | None = None) -> None:
    """Print a nudge line, or attach it to a JSON document about to be printed."""
    if not nudge:
        return
    if json_doc is not None:
        json_doc["decompose_nudge"] = nudge
        return
    console.print(f"[yellow]{escape(nudge['message'])}[/yellow]", highlight=False, soft_wrap=True)
