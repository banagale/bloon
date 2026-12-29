"""Work-unit planning for ``bloon decompose``: item IDs, plan validation, nudges.

This module is the deterministic half of coach-then-apply decomposition. The
calling agent judges how to group a task's done_when items into work units;
bloon gives every item a stable ID, validates the agent's plan against the
item set, and detects definition changes that should trigger a re-plan.

Nothing here touches the database or Click. Callers pass in parsed items and
small lookup callables, which keeps the rules unit-testable.

Plan schema (JSON), per task::

    {
      "task": "pd-1",
      "basis": {"items_hash": "<from the coaching packet>"},
      "parent_items": ["i-7c1e0a"],
      "units": [
        {
          "key": "store",                      # plan-local handle
          "title": "Session store: schema and replay",
          "kind": "implementation",            # see KINDS
          "items": ["i-91b0aa", "i-a442bc"],   # parent item IDs, copied verbatim
          "extra_done_when": ["[static/structural] ..."],
          "blocked_by": ["recon", "pd-40"],    # unit keys or any task ID
          "blocks": ["pd-77"],                 # task IDs outside the tree
          "files": ["src/store.py"],
          "sections": ["Implementation Plan"], # brief headings to load
          "commands": ["uv run pytest tests/test_store.py"],
          "proof": "tests/test_store.py passes",
          "gate": false,                       # only the operator closes it
          "needs_brief": false,                # child issue that gets its own brief
          "conditional": null,                 # reason it waits on an unmade decision
          "status": "open",                    # open | in_progress | done
          "evidence": [],                      # commits, report paths
          "existing": null,                    # subtask ID this unit maps to
          "description": null
        }
      ]
    }
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

KINDS: tuple[str, ...] = (
    "research",
    "design",
    "implementation",
    "rollout",
    "verification",
    "docs",
    "operator",
    "review",
)

KIND_DESCRIPTIONS: dict[str, str] = {
    "research": "Recon for an open question the brief did not settle; blocks what it informs",
    "design": "A spec or decision record another unit builds from",
    "implementation": "Code, config or content changes that deliver items",
    "rollout": "Install, activate or migrate on a host or environment",
    "verification": "Prove other units' output end to end; comes after them",
    "docs": "Documentation and doc-sufficiency checks",
    "operator": "Work or a decision only the operator can do; a gate by default",
    "review": "A review pass over a block of work",
}

# Flexible on syntax: words agents reach for map onto the canonical kinds.
KIND_ALIASES: dict[str, str] = {
    "recon": "research",
    "investigation": "research",
    "spike": "research",
    "spec": "design",
    "build": "implementation",
    "impl": "implementation",
    "code": "implementation",
    "deploy": "rollout",
    "install": "rollout",
    "proof": "verification",
    "test": "verification",
    "e2e": "verification",
    "qa": "verification",
    "doc": "docs",
    "documentation": "docs",
    "decision": "operator",
    "gate": "operator",
    "governance": "operator",
    "approval": "operator",
    "code-review": "review",
}

UNIT_STATUSES: tuple[str, ...] = ("open", "in_progress", "done")

STATUS_ALIASES: dict[str, str] = {
    "in-progress": "in_progress",
    "inprogress": "in_progress",
    "started": "in_progress",
    "active": "in_progress",
    "complete": "done",
    "completed": "done",
    "closed": "done",
    "todo": "open",
    "pending": "open",
}

UNIT_FIELDS: frozenset[str] = frozenset(
    {
        "key",
        "title",
        "kind",
        "items",
        "extra_done_when",
        "blocked_by",
        "blocks",
        "files",
        "sections",
        "commands",
        "proof",
        "gate",
        "needs_brief",
        "conditional",
        "status",
        "evidence",
        "existing",
        "description",
    }
)

PLAN_FIELDS: frozenset[str] = frozenset({"task", "basis", "parent_items", "units", "notes"})

# Warning thresholds, taken from the regroupings the operator accepted
# (0.12 to 0.31 units per item) and rejected (about 1.0). See the
# decompose docs for the evidence.
FRAGMENTED_MIN_ITEMS = 10
FRAGMENTED_UNITS_PER_ITEM = 0.5
OVERSIZED_UNIT_ITEMS = 12
MAX_DIRECT_UNITS = 12

# Materiality for definition-change nudges.
DESCRIPTION_CHANGE_FRACTION = 0.2
LINE_TYPO_RATIO = 0.85
ITEM_TYPO_RATIO = 0.9
REAL_DESCRIPTION_WORDS = 30

PLAN_LABEL = "decompose-plan"
UNIT_TAG = "unit"
GATE_TAG = "gate"
NEEDS_BRIEF_TAG = "needs-brief"
CONDITIONAL_TAG = "conditional"
MANAGED_TAGS: frozenset[str] = frozenset(
    {UNIT_TAG, GATE_TAG, NEEDS_BRIEF_TAG, CONDITIONAL_TAG, *KINDS}
)


def normalize_kind(value: object) -> str | None:
    """Canonical kind for ``value``, or None when it is not a known kind."""
    if not isinstance(value, str):
        return None
    key = value.strip().lower().replace("_", "-")
    if key in KINDS:
        return key
    return KIND_ALIASES.get(key)


def normalize_status(value: object) -> str | None:
    if value is None:
        return "open"
    if not isinstance(value, str):
        return None
    key = value.strip().lower().replace(" ", "_")
    if key in UNIT_STATUSES:
        return key
    return STATUS_ALIASES.get(key.replace("_", "-"), STATUS_ALIASES.get(key))


# ---------------------------------------------------------------------------
# Items and stable IDs
# ---------------------------------------------------------------------------

_CHECKBOX = re.compile(r"^\[[ xX]\]\s+")
_TAG = re.compile(r"^\[([^\]]+)\]")
_FORMAT_CHARS = re.compile(r"[*_`~]")
_NON_WORK = re.compile(
    r"\b(out of scope|out-of-scope|non-goals?|not in scope|follow-?ups?|future work"
    r"|nice to have)\b",
    re.IGNORECASE,
)


@dataclass
class Item:
    """One done_when item with its stable content-hash ID."""

    id: str
    index: int
    title: str
    description: str | None
    tag: str | None
    hints: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        """The item as done_when lines, verbatim apart from the bullet marker."""
        lines = [f"- {self.title}"]
        if self.description:
            lines.extend(f"  {line}" for line in self.description.split("\n"))
        return "\n".join(lines)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "index": self.index,
            "text": self.title,
            "description": self.description,
            "tag": self.tag,
            "hints": list(self.hints),
        }


def _strip_checkbox(title: str) -> str:
    return _CHECKBOX.sub("", title.strip())


def item_tag(title: str) -> str | None:
    """The verification-mode tag that leads an item, e.g. ``behavioral:new``."""
    match = _TAG.match(_strip_checkbox(title))
    return match.group(1).strip() if match else None


def normalize_for_hash(text: str) -> str:
    """Formatting-insensitive form of item text.

    Bullet style, checkbox state, emphasis markers, whitespace and case do
    not change an item's identity; words do.
    """
    lines = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        line = _strip_checkbox(raw.strip())
        line = re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", line)
        line = _FORMAT_CHARS.sub("", line)
        line = " ".join(line.split()).casefold().rstrip(".;:,")
        if line:
            lines.append(line)
    return "\n".join(lines)


def _item_body(title: str, description: str | None) -> str:
    return title if not description else f"{title}\n{description}"


def item_hash(title: str, description: str | None = None) -> str:
    digest = hashlib.sha256(normalize_for_hash(_item_body(title, description)).encode())
    return "i-" + digest.hexdigest()[:6]


def build_items(parsed: list[dict], clarity: Callable[[dict], str] | None = None) -> list[Item]:
    """Turn ``parse_done_when`` output into Items with stable IDs.

    Identical items get ``-2``, ``-3`` suffixes in order of appearance so each
    ID stays unique within the task.
    """
    seen: dict[str, int] = {}
    items: list[Item] = []
    for index, raw in enumerate(parsed, 1):
        title = raw["title"]
        description = raw.get("description")
        base = item_hash(title, description)
        seen[base] = seen.get(base, 0) + 1
        item_id = base if seen[base] == 1 else f"{base}-{seen[base]}"
        hints: list[str] = []
        stripped = _strip_checkbox(title)
        if stripped.endswith(":") or stripped.startswith("#"):
            hints.append("heading-like")
        if _NON_WORK.search(stripped):
            hints.append("non-work")
        if clarity is not None and clarity(raw) == "vague":
            hints.append("vague")
        items.append(
            Item(
                id=item_id,
                index=index,
                title=title,
                description=description,
                tag=item_tag(title),
                hints=hints,
            )
        )
    return items


def items_hash(items: list[Item] | list[str]) -> str:
    """Hash of the item set, used to refuse a plan built against stale items."""
    ids = sorted(i if isinstance(i, str) else i.id for i in items)
    return hashlib.sha256("\n".join(ids).encode()).hexdigest()[:12]


def similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, normalize_for_hash(a), normalize_for_hash(b)).ratio()


# ---------------------------------------------------------------------------
# Plan parsing and validation
# ---------------------------------------------------------------------------

REFUSAL_CODES: dict[str, str] = {
    "schema": "the plan is malformed",
    "stale_items": "the plan was built against a different item set; re-run the coach",
    "uncovered_item": "an item is in no unit and not in parent_items",
    "item_covered_twice": "an item is in more than one place",
    "dependency_cycle": "units block each other in a cycle",
    "dangling_link": "a link names no unit and no task",
    "unit_without_done_when": "a unit has no items and no extra_done_when",
}


@dataclass
class Unit:
    key: str
    title: str
    kind: str
    items: list[str]
    extra_done_when: list[str]
    blocked_by: list[str]
    blocks: list[str]
    files: list[str]
    sections: list[str]
    commands: list[str]
    proof: list[str]
    gate: bool
    needs_brief: bool
    conditional: str | None
    status: str
    evidence: list[str]
    existing: str | None
    description: str | None

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "title": self.title,
            "kind": self.kind,
            "items": list(self.items),
            "extra_done_when": list(self.extra_done_when),
            "blocked_by": list(self.blocked_by),
            "blocks": list(self.blocks),
            "files": list(self.files),
            "sections": list(self.sections),
            "commands": list(self.commands),
            "proof": list(self.proof),
            "gate": self.gate,
            "needs_brief": self.needs_brief,
            "conditional": self.conditional,
            "status": self.status,
            "evidence": list(self.evidence),
            "existing": self.existing,
            "description": self.description,
        }


@dataclass
class Plan:
    task: str | None
    basis_items_hash: str | None
    parent_items: list[str]
    units: list[Unit]
    raw: dict

    def unit(self, key: str) -> Unit | None:
        for unit in self.units:
            if unit.key == key:
                return unit
        return None


@dataclass
class Finding:
    code: str
    message: str
    unit: str | None = None
    items: list[str] | None = None

    def to_dict(self) -> dict:
        doc: dict = {"code": self.code, "message": self.message}
        if self.unit is not None:
            doc["unit"] = self.unit
        if self.items:
            doc["items"] = list(self.items)
        return doc


@dataclass
class Validation:
    plan: Plan | None
    errors: list[Finding] = field(default_factory=list)
    warnings: list[Finding] = field(default_factory=list)
    waves: list[list[str]] = field(default_factory=list)
    external: dict[str, str] = field(default_factory=dict)  # ref -> resolved task id
    ref_nodes: dict[str, str] = field(default_factory=dict)  # link ref -> key or @task-id
    key_for_task: dict[str, str] = field(default_factory=dict)  # existing task id -> key

    @property
    def ok(self) -> bool:
        return not self.errors


def _str_list(value: object, where: str, errors: list[Finding], unit: str | None) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list) and all(isinstance(v, (str, int)) for v in value):
        return [str(v).strip() for v in value if str(v).strip()]
    errors.append(Finding("schema", f"{where} must be a string or a list of strings", unit=unit))
    return []


def _strip_bullet(text: str) -> str:
    return re.sub(r"^\s*(?:[-*]|\d+[.)])\s+", "", text).strip()


def parse_plan(data: object, items: list[Item]) -> tuple[Plan | None, list[Finding], list[Finding]]:
    """Parse a plan document into a Plan, collecting schema errors and warnings.

    Item references may be stable IDs (``i-3f2a1c``) or 1-based item numbers
    (``3`` or ``"3"``); numbers are mapped onto IDs here.
    """
    errors: list[Finding] = []
    warnings: list[Finding] = []
    if not isinstance(data, dict):
        errors.append(Finding("schema", "the plan must be a JSON object with a 'units' list"))
        return None, errors, warnings

    for name in sorted(set(data) - PLAN_FIELDS):
        warnings.append(Finding("unknown_field", f"unknown plan field '{name}' is ignored"))

    by_index = {str(item.index): item.id for item in items}

    def resolve_item(ref: str) -> str:
        return by_index.get(ref, ref)

    basis = data.get("basis")
    basis_hash: str | None = None
    if isinstance(basis, dict):
        basis_hash = basis.get("items_hash")
    elif basis is not None:
        errors.append(Finding("schema", "basis must be an object with items_hash"))
    if basis_hash is None and isinstance(data.get("items_hash"), str):
        basis_hash = data["items_hash"]

    task = data.get("task") if isinstance(data.get("task"), str) else None
    parent_items = [
        resolve_item(i) for i in _str_list(data.get("parent_items"), "parent_items", errors, None)
    ]

    raw_units = data.get("units")
    if not isinstance(raw_units, list) or not raw_units:
        errors.append(Finding("schema", "units must be a non-empty list"))
        return None, errors, warnings

    units: list[Unit] = []
    keys: set[str] = set()
    for position, raw in enumerate(raw_units, 1):
        if not isinstance(raw, dict):
            errors.append(Finding("schema", f"unit {position} must be an object"))
            continue
        raw = {k.replace("-", "_"): v for k, v in raw.items()}
        key = raw.get("key")
        if not isinstance(key, str) or not key.strip():
            errors.append(Finding("schema", f"unit {position} has no key"))
            continue
        key = key.strip()
        if key in keys:
            errors.append(Finding("schema", f"unit key '{key}' is used twice", unit=key))
            continue
        keys.add(key)
        for name in sorted(set(raw) - UNIT_FIELDS):
            warnings.append(
                Finding("unknown_field", f"unknown unit field '{name}' is ignored", unit=key)
            )
        title = raw.get("title")
        if not isinstance(title, str) or not title.strip():
            errors.append(Finding("schema", f"unit '{key}' has no title", unit=key))
            title = key
        kind = normalize_kind(raw.get("kind"))
        if kind is None:
            errors.append(
                Finding(
                    "schema",
                    f"unit '{key}' kind {raw.get('kind')!r} is not one of {', '.join(KINDS)}",
                    unit=key,
                )
            )
            kind = "implementation"
        status = normalize_status(raw.get("status"))
        if status is None:
            errors.append(
                Finding(
                    "schema",
                    f"unit '{key}' status {raw.get('status')!r} is not one of "
                    + ", ".join(UNIT_STATUSES),
                    unit=key,
                )
            )
            status = "open"
        gate_raw = raw.get("gate")
        gate = bool(gate_raw) if gate_raw is not None else kind == "operator"
        conditional = raw.get("conditional")
        if conditional is not None and not isinstance(conditional, str):
            if isinstance(conditional, bool):
                conditional = "waits on a decision not yet made" if conditional else None
            else:
                errors.append(Finding("schema", f"unit '{key}' conditional must be text", unit=key))
                conditional = None
        existing = raw.get("existing")
        if existing is not None and not isinstance(existing, str):
            errors.append(Finding("schema", f"unit '{key}' existing must be a task ID", unit=key))
            existing = None
        description = raw.get("description")
        if description is not None and not isinstance(description, str):
            errors.append(Finding("schema", f"unit '{key}' description must be text", unit=key))
            description = None
        units.append(
            Unit(
                key=key,
                title=title.strip(),
                kind=kind,
                items=[
                    resolve_item(i)
                    for i in _str_list(raw.get("items"), f"unit '{key}' items", errors, key)
                ],
                extra_done_when=[
                    _strip_bullet(c)
                    for c in _str_list(
                        raw.get("extra_done_when"), f"unit '{key}' extra_done_when", errors, key
                    )
                ],
                blocked_by=_str_list(
                    raw.get("blocked_by"), f"unit '{key}' blocked_by", errors, key
                ),
                blocks=_str_list(raw.get("blocks"), f"unit '{key}' blocks", errors, key),
                files=_str_list(raw.get("files"), f"unit '{key}' files", errors, key),
                sections=_str_list(raw.get("sections"), f"unit '{key}' sections", errors, key),
                commands=_str_list(raw.get("commands"), f"unit '{key}' commands", errors, key),
                proof=_str_list(raw.get("proof"), f"unit '{key}' proof", errors, key),
                gate=gate,
                needs_brief=bool(raw.get("needs_brief")),
                conditional=conditional.strip() if isinstance(conditional, str) else None,
                status=status,
                evidence=_str_list(raw.get("evidence"), f"unit '{key}' evidence", errors, key),
                existing=existing.strip() if isinstance(existing, str) else None,
                description=description,
            )
        )

    plan = Plan(
        task=task,
        basis_items_hash=basis_hash,
        parent_items=parent_items,
        units=units,
        raw=data,
    )
    return plan, errors, warnings


def _find_cycle(nodes: list[str], edges: dict[str, set[str]]) -> list[str] | None:
    """Return one cycle as a node path, or None. Edges map blocker -> blocked."""
    white, grey, black = 0, 1, 2
    color = dict.fromkeys(nodes, white)
    stack: list[str] = []

    def visit(node: str) -> list[str] | None:
        color[node] = grey
        stack.append(node)
        for nxt in sorted(edges.get(node, ())):
            if color.get(nxt, white) == grey:
                return stack[stack.index(nxt) :] + [nxt]
            if color.get(nxt, white) == white:
                color.setdefault(nxt, white)
                found = visit(nxt)
                if found:
                    return found
        stack.pop()
        color[node] = black
        return None

    for node in nodes:
        if color.get(node, white) == white:
            found = visit(node)
            if found:
                return found
    return None


def compute_waves(keys: list[str], edges: dict[str, set[str]]) -> list[list[str]]:
    """Group unit keys into parallel waves (Kahn levels). Assumes no cycle."""
    key_set = set(keys)
    indegree = dict.fromkeys(keys, 0)
    for src, dsts in edges.items():
        if src not in key_set:
            continue
        for dst in dsts:
            if dst in key_set:
                indegree[dst] += 1
    waves: list[list[str]] = []
    current = [k for k in keys if indegree[k] == 0]
    seen: set[str] = set()
    while current:
        waves.append(current)
        seen.update(current)
        nxt: list[str] = []
        for src in current:
            for dst in edges.get(src, ()):
                if dst in key_set:
                    indegree[dst] -= 1
                    if indegree[dst] == 0 and dst not in seen:
                        nxt.append(dst)
        current = [k for k in keys if k in set(nxt)]
    return waves


def _reachable(start: str, edges: dict[str, set[str]]) -> set[str]:
    seen: set[str] = set()
    frontier = [start]
    while frontier:
        node = frontier.pop()
        for nxt in edges.get(node, ()):
            if nxt not in seen:
                seen.add(nxt)
                frontier.append(nxt)
    return seen


def validate_plan(
    data: object,
    items: list[Item],
    *,
    task_id: str,
    resolve_task: Callable[[str], str | None],
    blocks_path: Callable[[str, str], bool],
    child_ids: set[str] | None = None,
) -> Validation:
    """Validate a plan document against the task's current items.

    Args:
        data: The decoded plan JSON.
        items: The task's current done_when items.
        task_id: The parent task's canonical ID.
        resolve_task: Maps a task reference to its canonical ID, or None if no
            such task exists.
        blocks_path: ``blocks_path(a, b)`` is True when existing ``blocks``
            links already lead from task ``a`` to task ``b``.
        child_ids: IDs of the parent's current subtasks (for ``existing``).
    """
    plan, errors, warnings = parse_plan(data, items)
    result = Validation(plan=plan, errors=errors, warnings=warnings)
    if plan is None:
        return result

    if plan.task is not None:
        resolved = resolve_task(plan.task)
        if resolved != task_id:
            errors.append(Finding("schema", f"the plan is for task {plan.task}, not {task_id}"))

    current_ids = [item.id for item in items]
    current_set = set(current_ids)
    current_hash = items_hash(items)

    # Stale item set: refuse before anything else is worth reporting.
    if plan.basis_items_hash is None:
        errors.append(
            Finding(
                "stale_items",
                "the plan has no basis.items_hash; copy it from `bloon decompose "
                f"{task_id} --json` so a stale plan can be detected",
            )
        )
    elif plan.basis_items_hash != current_hash:
        errors.append(
            Finding(
                "stale_items",
                f"basis.items_hash {plan.basis_items_hash} does not match the current "
                f"items ({current_hash}); done_when changed since the plan was made. "
                f"Re-run `bloon decompose {task_id}` and re-plan.",
            )
        )
    referenced = list(plan.parent_items) + [i for u in plan.units for i in u.items]
    unknown = sorted({i for i in referenced if i not in current_set})
    if unknown:
        errors.append(
            Finding(
                "stale_items",
                "the plan names items that are not in the current done_when: " + ", ".join(unknown),
                items=unknown,
            )
        )

    # Coverage: every item exactly once.
    owners: dict[str, list[str]] = {}
    for item_id in plan.parent_items:
        owners.setdefault(item_id, []).append("parent_items")
    for unit in plan.units:
        for item_id in unit.items:
            owners.setdefault(item_id, []).append(f"unit '{unit.key}'")
    for item_id in current_ids:
        places = owners.get(item_id, [])
        if not places:
            errors.append(
                Finding(
                    "uncovered_item",
                    f"{item_id} is in no unit and not in parent_items",
                    items=[item_id],
                )
            )
        elif len(places) > 1:
            errors.append(
                Finding(
                    "item_covered_twice",
                    f"{item_id} is covered by {' and '.join(places)}; each item belongs "
                    "to exactly one unit, or to parent_items",
                    items=[item_id],
                )
            )

    # Every unit needs a done_when.
    for unit in plan.units:
        if not unit.items and not unit.extra_done_when:
            errors.append(
                Finding(
                    "unit_without_done_when",
                    f"unit '{unit.key}' has no items and no extra_done_when",
                    unit=unit.key,
                )
            )

    # Links: unit keys, existing subtasks mapped to units, or any task.
    keys = [u.key for u in plan.units]
    key_set = set(keys)
    key_for_task: dict[str, str] = {}
    children = child_ids or set()
    for unit in plan.units:
        if unit.existing is None:
            continue
        resolved = resolve_task(unit.existing)
        if resolved is None or resolved not in children:
            errors.append(
                Finding(
                    "dangling_link",
                    f"unit '{unit.key}' existing {unit.existing} is not a subtask of {task_id}",
                    unit=unit.key,
                )
            )
            continue
        if resolved in key_for_task:
            errors.append(
                Finding(
                    "schema",
                    f"units '{key_for_task[resolved]}' and '{unit.key}' both map to {resolved}",
                    unit=unit.key,
                )
            )
            continue
        key_for_task[resolved] = unit.key
    result.key_for_task = key_for_task

    edges: dict[str, set[str]] = {}
    external: dict[str, str] = {}

    def node_for(ref: str, unit_key: str, direction: str) -> str | None:
        if ref in key_set:
            return ref
        resolved = resolve_task(ref)
        if resolved is None:
            errors.append(
                Finding(
                    "dangling_link",
                    f"unit '{unit_key}' {direction} '{ref}' names no unit key and no task",
                    unit=unit_key,
                )
            )
            return None
        if resolved == task_id:
            errors.append(
                Finding(
                    "dangling_link",
                    f"unit '{unit_key}' {direction} its own parent {task_id}",
                    unit=unit_key,
                )
            )
            return None
        if resolved in key_for_task:
            return key_for_task[resolved]
        external[ref] = resolved
        return "@" + resolved

    for unit in plan.units:
        for ref in unit.blocked_by:
            node = node_for(ref, unit.key, "blocked_by")
            if node is not None:
                result.ref_nodes[ref] = node
                edges.setdefault(node, set()).add(unit.key)
        for ref in unit.blocks:
            node = node_for(ref, unit.key, "blocks")
            if node is not None:
                result.ref_nodes[ref] = node
                edges.setdefault(unit.key, set()).add(node)
    result.external = external

    # Existing links between outside tasks can close a cycle through the plan.
    outside = sorted(
        {n for n in edges if n.startswith("@")}
        | {d for ds in edges.values() for d in ds if d.startswith("@")}
    )
    for a in outside:
        for b in outside:
            if a != b and blocks_path(a[1:], b[1:]):
                edges.setdefault(a, set()).add(b)

    nodes = keys + outside
    cycle = _find_cycle(nodes, edges)
    if cycle:
        pretty = " -> ".join(n[1:] if n.startswith("@") else n for n in cycle)
        errors.append(Finding("dependency_cycle", f"blocking cycle: {pretty}"))

    if errors:
        return result

    # Waves over intra-plan edges only.
    intra = {k: {d for d in edges.get(k, ()) if d in key_set} for k in keys}
    # Transitive order through outside tasks still orders two units.
    order = {k: {d for d in _reachable(k, edges) if d in key_set} for k in keys}
    result.waves = compute_waves(keys, intra)

    # ---- warnings -------------------------------------------------------
    n_items = len(items)
    n_units = len(plan.units)
    if n_units == 1:
        warnings.append(
            Finding(
                "single_unit",
                "This plan has one unit. Consider keeping one task with its done_when criteria.",
            )
        )
    single = sum(1 for u in plan.units if len(u.items) == 1)
    if n_items >= FRAGMENTED_MIN_ITEMS and n_units / n_items > FRAGMENTED_UNITS_PER_ITEM:
        warnings.append(
            Finding(
                "fragmented",
                f"{n_units} units for {n_items} items ({n_units / n_items:.2f} per item) looks "
                "like one unit per item; accepted plans run at about 0.1 to 0.3. Group items "
                "that serve one deliverable, or use --per-item for a step-shaped task",
            )
        )
    elif single > n_units / 2:
        warnings.append(
            Finding(
                "fragmented",
                f"{single} of {n_units} units hold exactly one item; a unit is a deliverable, "
                "not a single check",
            )
        )
    for unit in plan.units:
        if len(unit.items) > OVERSIZED_UNIT_ITEMS:
            warnings.append(
                Finding(
                    "oversized_unit",
                    f"unit '{unit.key}' holds {len(unit.items)} items (more than "
                    f"{OVERSIZED_UNIT_ITEMS}); split it by concern",
                    unit=unit.key,
                )
            )
    if n_units > MAX_DIRECT_UNITS:
        warnings.append(
            Finding(
                "wide_fanout",
                f"{n_units} units directly under {task_id} (more than {MAX_DIRECT_UNITS}); "
                "consider needs_brief units that group related work",
            )
        )
    file_owners: dict[str, list[str]] = {}
    for unit in plan.units:
        for path in unit.files:
            file_owners.setdefault(path, []).append(unit.key)
    reported: set[tuple[str, str]] = set()
    for path, owners_of_file in sorted(file_owners.items()):
        for i, a in enumerate(owners_of_file):
            for b in owners_of_file[i + 1 :]:
                if b in order[a] or a in order[b]:
                    continue
                pair = (a, b)
                if pair in reported:
                    continue
                reported.add(pair)
                warnings.append(
                    Finding(
                        "unordered_shared_file",
                        f"units '{a}' and '{b}' both touch {path} and neither blocks the "
                        "other; order them so they cannot run at once",
                        unit=a,
                    )
                )
    untagged = [item.id for item in items if item.tag is None]
    if untagged:
        warnings.append(
            Finding(
                "untagged_item",
                f"{len(untagged)} item(s) have no verification-mode tag: " + ", ".join(untagged),
                items=untagged,
            )
        )
    for unit in plan.units:
        bare = [c for c in unit.extra_done_when if item_tag(c) is None]
        if bare:
            warnings.append(
                Finding(
                    "untagged_item",
                    f"unit '{unit.key}' has {len(bare)} extra_done_when item(s) with no "
                    "verification-mode tag",
                    unit=unit.key,
                )
            )
    for unit in plan.units:
        if unit.kind == "research" and not edges.get(unit.key):
            warnings.append(
                Finding(
                    "research_blocks_nothing",
                    f"research unit '{unit.key}' blocks nothing; recon should inform a unit",
                    unit=unit.key,
                )
            )
        if unit.gate and not edges.get(unit.key):
            warnings.append(
                Finding(
                    "gate_blocks_nothing",
                    f"gate unit '{unit.key}' blocks nothing; a gate holds back the work after it",
                    unit=unit.key,
                )
            )
        if unit.status != "open" and not unit.evidence:
            warnings.append(
                Finding(
                    "status_without_evidence",
                    f"unit '{unit.key}' starts {unit.status} without evidence (commits, "
                    "report paths)",
                    unit=unit.key,
                )
            )
    return result


def unit_edges(plan: Plan, validation: Validation) -> list[tuple[str, str]]:
    """``(blocker, blocked)`` pairs, with unit keys or ``@task-id`` for outside tasks."""
    pairs: list[tuple[str, str]] = []
    for unit in plan.units:
        for ref in unit.blocked_by:
            pairs.append((validation.ref_nodes.get(ref, ref), unit.key))
        for ref in unit.blocks:
            pairs.append((unit.key, validation.ref_nodes.get(ref, ref)))
    seen: set[tuple[str, str]] = set()
    unique = []
    for pair in pairs:
        if pair not in seen:
            seen.add(pair)
            unique.append(pair)
    return unique


# ---------------------------------------------------------------------------
# Rendering units
# ---------------------------------------------------------------------------


def unit_done_when(unit: Unit, items_by_id: dict[str, Item]) -> str:
    lines = [items_by_id[i].text for i in unit.items if i in items_by_id]
    lines.extend(f"- {c}" for c in unit.extra_done_when)
    return "\n".join(lines)


def unit_tags(unit: Unit, parent_tags: list[str]) -> list[str]:
    tags = [t for t in parent_tags if t.lower() not in MANAGED_TAGS]
    tags += [UNIT_TAG, unit.kind]
    if unit.gate:
        tags.append(GATE_TAG)
    if unit.needs_brief:
        tags.append(NEEDS_BRIEF_TAG)
    if unit.conditional:
        tags.append(CONDITIONAL_TAG)
    out: list[str] = []
    for tag in tags:
        if tag.lower() not in {t.lower() for t in out}:
            out.append(tag)
    return out


def unit_description(
    unit: Unit,
    *,
    parent_id: str,
    primary_name: str | None,
) -> str:
    """Subtask description for a unit.

    It holds nothing that depends on the unit's position in the plan, so a
    refresh that only adds or removes other units leaves it unchanged.
    """
    kind = unit.kind + (", gate" if unit.gate else "")
    brief = (
        f"The parent's primary attachment `{primary_name}` is the brief"
        if primary_name
        else "The parent holds the definition"
    )
    parts: list[str] = []
    if unit.description:
        parts.append(unit.description.strip())
    parts.append(
        f"Work unit `{unit.key}` of {parent_id}, kind: {kind}. "
        f"{brief}; this subtask's done_when are the parent items it delivers, copied "
        "verbatim, plus unit-only criteria."
    )
    context: list[str] = []
    if unit.sections:
        context.append("- Brief sections: " + "; ".join(unit.sections))
    if unit.files:
        context.append("- Files: " + ", ".join(f"`{f}`" for f in unit.files))
    if unit.commands:
        context.append("- Commands: " + "; ".join(f"`{c}`" for c in unit.commands))
    if context:
        parts.append("Start context:\n" + "\n".join(context))
    if unit.proof:
        if len(unit.proof) == 1:
            parts.append("Proof: " + unit.proof[0])
        else:
            parts.append("Proof:\n" + "\n".join(f"- {p}" for p in unit.proof))
    if unit.gate:
        parts.append(
            "Gate: only the operator closes this unit (`bloon done <id> --operator`). "
            "Agents prepare what the operator needs and stop."
        )
    if unit.conditional:
        parts.append(
            f"Conditional: waits on {unit.conditional}. Do not dispatch it until that is decided."
        )
    if unit.needs_brief:
        parts.append(
            "Needs a brief: before work starts, write one (/tech-briefing or /ready), attach "
            "it to this subtask with --primary, then run `bloon decompose <id>` on it."
        )
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# Definition-change detection (nudges)
# ---------------------------------------------------------------------------


def _normalize_lines(text: str | None) -> list[str]:
    if not text:
        return []
    out = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        line = re.sub(r"^\s*(?:[-*+]|\d+[.)]|#+)\s+", "", raw)
        line = _FORMAT_CHARS.sub("", line)
        line = " ".join(line.split()).casefold()
        if line:
            out.append(line)
    return out


def description_change_fraction(before: str | None, after: str | None) -> float:
    """Fraction of description lines materially changed, ignoring typos and formatting.

    A replaced line whose characters are at least ``LINE_TYPO_RATIO`` similar
    to the line it replaces counts as a typo fix, not a change.
    """
    old, new = _normalize_lines(before), _normalize_lines(after)
    if old == new:
        return 0.0
    total = max(len(old), len(new)) or 1
    changed = 0
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag == "replace":
            a, b = old[i1:i2], new[j1:j2]
            for k in range(max(len(a), len(b))):
                if k < len(a) and k < len(b):
                    if difflib.SequenceMatcher(None, a[k], b[k]).ratio() < LINE_TYPO_RATIO:
                        changed += 1
                else:
                    changed += 1
        else:
            changed += max(i2 - i1, j2 - j1)
    return changed / total


def is_real_description(text: str | None) -> bool:
    return len(" ".join(_normalize_lines(text)).split()) >= REAL_DESCRIPTION_WORDS


@dataclass
class ItemChange:
    added: list[str]
    removed: list[str]
    typo_only: bool

    @property
    def material(self) -> bool:
        return bool(self.added or self.removed) and not self.typo_only


def compare_items(before: list[Item], after: list[Item]) -> ItemChange:
    """Diff two item lists by stable ID; flag a change that is only typo fixes."""
    before_ids = {i.id for i in before}
    after_ids = {i.id for i in after}
    removed = [i for i in before if i.id not in after_ids]
    added = [i for i in after if i.id not in before_ids]
    typo_only = False
    if removed and len(removed) == len(added):
        typo_only = all(
            similarity(_item_body(r.title, r.description), _item_body(a.title, a.description))
            >= ITEM_TYPO_RATIO
            for r, a in zip(removed, added, strict=True)
        )
    return ItemChange(
        added=[i.id for i in added], removed=[i.id for i in removed], typo_only=typo_only
    )


def plan_json(doc: dict) -> bytes:
    return (json.dumps(doc, indent=2, sort_keys=False) + "\n").encode()
