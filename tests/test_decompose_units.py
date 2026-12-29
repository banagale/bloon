"""Coach-then-apply decomposition (``decompose --units``), refresh, gates and nudges."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.config import DEFAULT_CLOSING_SUBTASKS

ITEMS = [
    "[recon] The write path under concurrent writers is measured",
    "[behavioral:new] A record is written for every start event",
    "[behavioral:new] Records survive a restart",
    "[behavioral:preserve] Existing records keep their identifiers",
    "[behavioral:new] The hook classifies each payload",
    "[behavioral:preserve] A hook failure never blocks the caller",
    "[behavioral:new] The history command lists records newest first",
    "[static/structural] The user guide documents the history command",
    "[manual/visual] The operator approves the dry run",
    "[manual/visual] An end-to-end check on a fresh host passes",
]
DONE_WHEN = "\n".join(f"- {i}" for i in ITEMS)

BRIEF = "# Brief\n\n## Problem\nRecords are lost.\n\n## Implementation Plan\n1. Store.\n2. Hook.\n"


class Env:
    def __init__(self, tmpdir: str, closing: list | None = None):
        self.runner = CliRunner()
        self.runner.env = {
            "BLOON_DB_PATH": str(Path(tmpdir) / "test.db"),
            "BLOON_CONFIG_PATH": str(Path(tmpdir) / "config.yaml"),
            "BLOON_LOG_PATH": str(Path(tmpdir) / "errors.log"),
            "BLOON_AUTO_SYNC": "0",
        }
        self.work = Path(tmpdir) / "work"
        self.work.mkdir()
        config: dict = {"repo": "example"}
        if closing is not None:
            config["task"] = {"decompose": {"closing_subtasks": closing}}
        import yaml

        (self.work / "project-config.yaml").write_text(yaml.safe_dump(config))

    def run(self, *args: str, ok: bool = True):
        old = os.getcwd()
        try:
            os.chdir(self.work)
            result = self.runner.invoke(main, list(args))
        finally:
            os.chdir(old)
        if ok:
            assert result.exit_code == 0, (result.output, result.stderr)
        return result

    def json(self, *args: str):
        return json.loads(self.run(*args, "--json").stdout)

    def write(self, name: str, content: str) -> str:
        path = self.work / name
        path.write_text(content)
        return str(path)

    def packet(self, task: str = "pd-1") -> dict:
        return self.json("decompose", task)

    def ids(self, task: str = "pd-1") -> list[str]:
        return [i["id"] for i in self.packet(task)["items"]]

    def plan_file(self, plan: dict, name: str = "plan.json") -> str:
        return "@" + self.write(name, json.dumps(plan))

    def children(self, task: str = "pd-1") -> dict[str, dict]:
        return {c["id"]: c for c in self.json("subtasks", task)}


def blockers(e: Env, task: str) -> set[str]:
    """IDs of tasks with a ``blocks`` link into ``task``."""
    links = e.json("show", task)["links"]
    return {
        link["source_task_id"]
        for link in links
        if link["link_type"] == "blocks" and link["target_task_id"] == task
    }


@contextmanager
def env(closing: list | None = None, items: str = DONE_WHEN) -> Iterator[Env]:
    with tempfile.TemporaryDirectory() as tmpdir:
        e = Env(tmpdir, closing=closing)
        e.run("add", "Parent task", "-p", "product", "--prefix", "pd")
        e.run("edit", "pd-1", "--done-when", items)
        yield e


def good_plan(e: Env) -> dict:
    p = e.packet()
    ids = [i["id"] for i in p["items"]]
    return {
        "task": "pd-1",
        "basis": {"items_hash": p["items_hash"]},
        "parent_items": [ids[9]],
        "units": [
            {
                "key": "recon",
                "title": "Recon: write path",
                "kind": "recon",
                "items": [ids[0]],
                "status": "done",
                "evidence": ["/tmp/example/report.md"],
            },
            {
                "key": "store",
                "title": "Record store",
                "kind": "implementation",
                "items": ids[1:4],
                "blocked_by": ["recon"],
                "files": ["src/example/store.py"],
                "sections": ["Implementation Plan"],
                "commands": ["uv run pytest tests/test_store.py"],
                "proof": "tests/test_store.py passes",
            },
            {
                "key": "hook",
                "title": "Hook classification",
                "kind": "build",
                "items": ids[4:6],
                "blocked_by": ["approve"],
                "files": ["src/example/store.py"],
            },
            {
                "key": "history",
                "title": "History command and its guide",
                "kind": "implementation",
                "items": ids[6:8],
                "blocked_by": ["store"],
            },
            {
                "key": "approve",
                "title": "Operator approves the dry run",
                "kind": "operator",
                "items": [ids[8]],
                "blocked_by": ["store"],
            },
        ],
    }


# ---------------------------------------------------------------------------
# Coaching packet
# ---------------------------------------------------------------------------


def test_bare_decompose_prints_coaching_packet_json():
    with env() as e:
        e.write("brief.md", BRIEF)
        e.run("attachment", "add", "pd-1", "brief.md", "--primary")
        packet = e.packet()
        assert packet["mode"] == "coach"
        assert packet["item_count"] == 10
        assert all(i["id"].startswith("i-") for i in packet["items"])
        assert packet["items"][0]["tag"] == "recon"
        assert packet["primary_attachment"]["filename"] == "brief.md"
        assert packet["primary_attachment"]["implementation_plan"]["heading"] == (
            "Implementation Plan"
        )
        assert packet["subtasks"] == []
        assert packet["last_plan"] is None
        assert any("One concern per unit" in r for r in packet["rules"])
        assert "units[].kind" in packet["schema"]
        assert packet["example"]["basis"]["items_hash"] == packet["items_hash"]
        assert "--units @" in packet["submit"]["preview"]
        assert packet["submit"]["execute"].endswith("--execute")
        # Coaching never creates anything.
        assert e.children() == {}


def test_bare_decompose_prints_coaching_packet_text():
    with env() as e:
        out = e.run("decompose", "pd-1").output
        for heading in ("## Items (10", "## Unit rules", "## Plan schema", "## Submit"):
            assert heading in out
        assert "bloon decompose pd-1 --units @/tmp/pd-1-plan.json" in out
        assert "No primary attachment" in out


@pytest.mark.parametrize("closing", [None, []], ids=["defaults", "empty"])
def test_coaching_explains_one_unit_option(closing):
    with env(closing=closing) as e:
        out = e.run("decompose", "pd-1").stdout
        packet = e.packet()
        rule = (
            "If the plan has one unit, consider keeping one task with its done_when criteria. "
            "A one-unit plan adds new closing subtasks only when the project config sets "
            "a closing list."
        )
        assert rule in out
        assert rule in packet["rules"]
        assert bool(packet["closing_subtasks"]) == (closing is None)
        assert ("## Closing subtask candidates" in out) == (closing is None)


def test_item_ids_are_stable_across_runs_and_formatting():
    with env() as e:
        first = e.ids()
        assert e.ids() == first
        # Bullet style, checkbox state, emphasis and case do not change identity.
        reformatted = "\n".join(f"* [ ] {i.upper()}" for i in ITEMS)
        e.run("edit", "pd-1", "--done-when", reformatted)
        assert e.ids() == first
        # Words do.
        e.run("edit", "pd-1", "--done-when", DONE_WHEN.replace("newest first", "oldest first"))
        changed = e.ids()
        assert changed[6] != first[6]
        assert changed[:6] == first[:6]


def test_duplicate_items_get_distinct_ids():
    with env(items="- [static/structural] Same item\n- [static/structural] Same item") as e:
        ids = e.ids()
        assert len(set(ids)) == 2
        assert ids[1] == ids[0] + "-2"


def test_bare_execute_is_refused_and_creates_nothing():
    with env() as e:
        result = e.run("decompose", "pd-1", "--execute", ok=False)
        assert result.exit_code != 0
        assert "--units" in result.stderr and "--per-item" in result.stderr
        assert e.children() == {}


def test_units_and_per_item_are_exclusive():
    with env() as e:
        result = e.run("decompose", "pd-1", "--per-item", "--units", "{}", ok=False)
        assert result.exit_code == 2


# ---------------------------------------------------------------------------
# Validation: refusals
# ---------------------------------------------------------------------------


def _refusal(e: Env, plan: dict) -> set[str]:
    result = e.run(
        "decompose", "pd-1", "--units", e.plan_file(plan), "--execute", "--json", ok=False
    )
    assert result.exit_code == 1
    assert result.stdout == ""
    doc = json.loads(result.stderr)
    assert e.children() == {}, "a refused plan must create nothing"
    return {err["code"] for err in doc["errors"]}


def test_refuses_uncovered_item():
    with env() as e:
        plan = good_plan(e)
        plan["units"][1]["items"].pop()
        assert _refusal(e, plan) == {"uncovered_item"}


def test_refuses_item_covered_twice_including_parent_items():
    with env() as e:
        plan = good_plan(e)
        plan["units"][2]["items"].append(plan["units"][1]["items"][0])
        assert _refusal(e, plan) == {"item_covered_twice"}
        plan = good_plan(e)
        plan["parent_items"].append(plan["units"][0]["items"][0])
        assert _refusal(e, plan) == {"item_covered_twice"}


def test_refuses_dependency_cycle():
    with env() as e:
        plan = good_plan(e)
        plan["units"][0]["blocked_by"] = ["approve"]
        assert _refusal(e, plan) == {"dependency_cycle"}
        plan = good_plan(e)
        plan["units"][1]["blocked_by"] = ["store"]
        assert _refusal(e, plan) == {"dependency_cycle"}


def test_refuses_cycle_through_outside_tasks():
    with env() as e:
        e.run("add", "Outside one", "-p", "other", "--prefix", "ot")
        e.run("add", "Outside two", "-p", "other")
        e.run("link", "ot-1", "blocks", "ot-2")
        plan = good_plan(e)
        plan["units"][0]["blocked_by"] = ["ot-2"]
        plan["units"][4]["blocks"] = ["ot-1"]
        assert _refusal(e, plan) == {"dependency_cycle"}


def test_refuses_dangling_link():
    with env() as e:
        plan = good_plan(e)
        plan["units"][3]["blocked_by"] = ["store", "nope-99"]
        assert _refusal(e, plan) == {"dangling_link"}


def test_refuses_unit_without_done_when():
    with env() as e:
        plan = good_plan(e)
        plan["units"].append({"key": "empty", "title": "Empty", "kind": "docs"})
        assert _refusal(e, plan) == {"unit_without_done_when"}


def test_refuses_stale_item_set():
    with env() as e:
        plan = good_plan(e)
        e.run("edit", "pd-1", "--done-when", DONE_WHEN + "\n- [behavioral:new] One more item")
        codes = _refusal(e, plan)
        assert "stale_items" in codes
        plan = good_plan(e)
        del plan["basis"]
        assert "stale_items" in _refusal(e, plan)


def test_refuses_unknown_kind():
    with env() as e:
        plan = good_plan(e)
        plan["units"][1]["kind"] = "wizardry"
        assert _refusal(e, plan) == {"schema"}


def test_text_refusal_lists_problems_on_stderr():
    with env() as e:
        plan = good_plan(e)
        plan["units"][1]["items"].pop()
        result = e.run("decompose", "pd-1", "--units", e.plan_file(plan), ok=False)
        assert result.exit_code == 1
        assert "uncovered_item" in result.stderr
        assert result.stdout == ""


# ---------------------------------------------------------------------------
# Validation: warnings
# ---------------------------------------------------------------------------


def _warnings(e: Env, plan: dict) -> dict[str, list[dict]]:
    doc = e.json("decompose", "pd-1", "--units", e.plan_file(plan))
    assert doc["mode"] == "preview"
    out: dict[str, list[dict]] = {}
    for w in doc["warnings"]:
        out.setdefault(w["code"], []).append(w)
    return out


def _numbered(n: int) -> str:
    return "\n".join(f"- [behavioral:new] Numbered item {k}" for k in range(1, n + 1))


def _plan_from_groups(e: Env, groups: list[list[int]], extra: dict | None = None) -> dict:
    extra = extra or {}
    p = e.packet()
    ids = [i["id"] for i in p["items"]]
    return {
        "basis": {"items_hash": p["items_hash"]},
        "units": [
            {
                "key": f"u{n}",
                "title": f"Unit {n}",
                "kind": "implementation",
                "items": [ids[i] for i in g],
            }
            | extra.get(n, {})
            for n, g in enumerate(groups)
        ],
    }


def test_accepted_plan_has_no_warnings():
    with env() as e:
        assert _warnings(e, good_plan(e)) == {}


def test_warns_fragmented_by_units_per_item():
    with env(items=_numbered(10)) as e:
        # 6 units for 10 items: 0.6 per item, two items each for four of them.
        plan = _plan_from_groups(e, [[0, 1], [2, 3], [4, 5], [6, 7], [8], [9]])
        assert "fragmented" in _warnings(e, plan)
        # 5 units for 10 items is exactly 0.5: not fragmented.
        plan = _plan_from_groups(e, [[0, 1], [2, 3], [4, 5], [6, 7], [8, 9]])
        assert "fragmented" not in _warnings(e, plan)


def test_warns_fragmented_when_most_units_hold_one_item():
    with env(items=_numbered(6)) as e:
        plan = _plan_from_groups(e, [[0], [1], [2, 3, 4, 5]])
        assert "fragmented" in _warnings(e, plan)


def test_warns_oversized_unit_over_twelve_items():
    with env(items=_numbered(14)) as e:
        plan = _plan_from_groups(e, [list(range(13)), [13]])
        assert [w["unit"] for w in _warnings(e, plan)["oversized_unit"]] == ["u0"]
        plan = _plan_from_groups(e, [list(range(12)), [12, 13]])
        assert "oversized_unit" not in _warnings(e, plan)


def test_warns_more_than_twelve_direct_units():
    with env(items=_numbered(26)) as e:
        groups = [[2 * k, 2 * k + 1] for k in range(13)]
        assert "wide_fanout" in _warnings(e, _plan_from_groups(e, groups))
        groups = [[2 * k, 2 * k + 1] for k in range(11)] + [[22, 23, 24, 25]]
        assert "wide_fanout" not in _warnings(e, _plan_from_groups(e, groups))


def test_warns_unordered_units_sharing_a_file_only_when_unordered():
    with env(items=_numbered(4)) as e:
        shared = {"files": ["src/example/shared.py"]}
        plan = _plan_from_groups(e, [[0, 1], [2, 3]], {0: shared, 1: shared})
        assert "unordered_shared_file" in _warnings(e, plan)
        plan = _plan_from_groups(
            e, [[0, 1], [2, 3]], {0: shared, 1: shared | {"blocked_by": ["u0"]}}
        )
        assert "unordered_shared_file" not in _warnings(e, plan)


def test_warns_untagged_items_and_extra_criteria():
    with env(items="- Untagged item one\n- [static/structural] Tagged item two") as e:
        p = e.packet()
        plan = {
            "basis": {"items_hash": p["items_hash"]},
            "units": [
                {
                    "key": "a",
                    "title": "Unit A",
                    "kind": "implementation",
                    "items": [i["id"] for i in p["items"]],
                    "extra_done_when": ["no tag here"],
                }
            ],
        }
        untagged = _warnings(e, plan)["untagged_item"]
        assert len(untagged) == 2


def test_items_accept_one_based_numbers():
    with env(items=_numbered(3)) as e:
        p = e.packet()
        plan = {
            "basis": {"items_hash": p["items_hash"]},
            "units": [{"key": "a", "title": "All", "kind": "implementation", "items": [1, "2", 3]}],
        }
        doc = e.json("decompose", "pd-1", "--units", e.plan_file(plan))
        assert doc["units"][0]["items"] == [i["id"] for i in p["items"]]


# ---------------------------------------------------------------------------
# Execute
# ---------------------------------------------------------------------------


def test_execute_creates_units_with_verbatim_items_links_and_plan_version():
    with env(closing=[]) as e:
        e.write("brief.md", BRIEF)
        e.run("attachment", "add", "pd-1", "brief.md", "--primary")
        before = e.json("show", "pd-1")["done_when"]
        plan = good_plan(e)
        plan["units"][1]["extra_done_when"] = ["[manual/visual] The store runs on a fresh host"]
        doc = e.json("decompose", "pd-1", "--units", e.plan_file(plan), "--execute")
        assert doc["mode"] == "execute"
        by_key = {u["key"]: u for u in doc["units"]}
        store = e.json("show", by_key["store"]["subtask"])
        # Verbatim item subset, plus unit-only criteria.
        assert store["done_when"].split("\n") == [f"- {i}" for i in ITEMS[1:4]] + [
            "- [manual/visual] The store runs on a fresh host"
        ]
        assert "Start context" in store["description"]
        assert "tests/test_store.py passes" in store["description"]
        assert "brief.md" in store["description"]
        assert {"unit", "implementation"} <= set(store["tags"])
        # The parent keeps its whole contract, including parent_items.
        assert e.json("show", "pd-1")["done_when"] == before
        assert doc["parent_items"] == [plan["parent_items"][0]]
        # Links follow blocked_by.
        assert blockers(e, by_key["hook"]["subtask"]) == {by_key["approve"]["subtask"]}
        assert blockers(e, by_key["approve"]["subtask"]) == {by_key["store"]["subtask"]}
        # Waves and ready set.
        assert doc["waves"] == [["recon"], ["store"], ["history", "approve"], ["hook"]]
        assert by_key["store"]["ready_now"] is True
        assert by_key["hook"]["ready_now"] is False
        # Plan attached as version 1.
        atts = e.json("attachment", "list", "pd-1")
        plans = [a for a in atts if a.get("label") == "decompose-plan"]
        assert [a["filename"] for a in plans] == ["decompose-plan-v1.json"]
        assert doc["plan_attachment"]["version"] == 1


def test_execute_records_status_with_evidence_and_gate_tag():
    with env(closing=[]) as e:
        doc = e.json("decompose", "pd-1", "--units", e.plan_file(good_plan(e)), "--execute")
        by_key = {u["key"]: u for u in doc["units"]}
        recon = by_key["recon"]["subtask"]
        assert e.json("show", recon)["status"] == "done"
        comments = e.run("comments", recon).output
        assert "/tmp/example/report.md" in comments
        approve = e.json("show", by_key["approve"]["subtask"])
        assert "gate" in approve["tags"] and "operator" in approve["tags"]
        assert "only the operator closes" in approve["description"]


def test_gate_unit_is_closed_only_with_operator_flag():
    with env(closing=[]) as e:
        doc = e.json("decompose", "pd-1", "--units", e.plan_file(good_plan(e)), "--execute")
        gate = next(u["subtask"] for u in doc["units"] if u["key"] == "approve")
        result = e.run("done", gate, ok=False)
        assert result.exit_code == 1
        assert "gate unit" in result.stderr
        assert e.json("show", gate)["status"] == "open"
        e.run("done", gate, "--operator")
        assert e.json("show", gate)["status"] == "done"


def test_links_to_issues_outside_the_tree():
    with env(closing=[]) as e:
        e.run("add", "Outside upstream", "-p", "other", "--prefix", "ot")
        e.run("add", "Outside downstream", "-p", "other")
        plan = good_plan(e)
        plan["units"][1]["blocked_by"] = ["recon", "ot-1"]
        plan["units"][4]["blocks"] = ["ot-2"]
        doc = e.json("decompose", "pd-1", "--units", e.plan_file(plan), "--execute")
        by_key = {u["key"]: u for u in doc["units"]}
        assert "ot-1" in blockers(e, by_key["store"]["subtask"])
        assert by_key["approve"]["subtask"] in blockers(e, "ot-2")
        assert by_key["store"]["ready_now"] is False


def test_conditional_and_needs_brief_units():
    with env(closing=[]) as e:
        plan = good_plan(e)
        plan["units"][3]["conditional"] = "the operator's layout decision"
        plan["units"][2]["needs_brief"] = True
        doc = e.json("decompose", "pd-1", "--units", e.plan_file(plan), "--execute")
        by_key = {u["key"]: u for u in doc["units"]}
        history = e.json("show", by_key["history"]["subtask"])
        assert "conditional" in history["tags"]
        assert "layout decision" in e.run("comments", history["id"]).output
        hook = e.json("show", by_key["hook"]["subtask"])
        assert "needs-brief" in hook["tags"]
        assert "Needs a brief" in hook["description"]
        assert by_key["history"]["ready_now"] is False


def test_duplicate_guard_without_refresh():
    with env(closing=[]) as e:
        plan = e.plan_file(good_plan(e))
        e.run("decompose", "pd-1", "--units", plan, "--execute")
        result = e.run("decompose", "pd-1", "--units", plan, "--execute", ok=False)
        assert result.exit_code == 1
        assert "--refresh" in result.stderr


# ---------------------------------------------------------------------------
# Closing subtasks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "unit_kind", "expected_actions"),
    [
        ("default", "implementation", {}),
        ("user", "implementation", {}),
        ("invalid", "implementation", {}),
        ("project", "implementation", {"Review": "create", "Documentation": "create"}),
        ("disabled", "review", {"Review": "skip"}),
        ("empty", "implementation", {}),
    ],
)
def test_single_unit_advice_and_closing_actions(source, unit_kind, expected_actions):
    project_lists = {
        "project": DEFAULT_CLOSING_SUBTASKS,
        "disabled": [DEFAULT_CLOSING_SUBTASKS[0], DEFAULT_CLOSING_SUBTASKS[1] | {"enabled": False}],
        "empty": [],
    }
    with env(closing=project_lists.get(source)) as e:
        if source in {"user", "invalid", "empty"}:
            config = Path(e.runner.env["BLOON_CONFIG_PATH"])
            config.write_text(
                json.dumps({"task": {"decompose": {"closing_subtasks": DEFAULT_CLOSING_SUBTASKS}}})
            )
        if source == "invalid":
            e.write("project-config.yaml", "task: {decompose: {closing_subtasks: invalid}}")
        plan = _plan_from_groups(e, [list(range(len(ITEMS)))], {0: {"kind": unit_kind}})
        args = ("decompose", "pd-1", "--units", e.plan_file(plan))
        advice = "This plan has one unit. Consider keeping one task with its done_when criteria."
        out = e.run(*args).stdout
        assert f"single_unit: {advice}" in " ".join(out.split())
        preview = e.json(*args)
        assert preview["mode"] == "preview"
        assert [(w["code"], w["message"]) for w in preview["warnings"]] == [("single_unit", advice)]
        assert {c["title"].split(":")[0]: c["action"] for c in preview["closing_subtasks"]} == (
            expected_actions
        )
        assert e.children() == {}
        assert e.packet()["last_plan"] is None

        applied = e.json(*args, "--execute")
        unit_id = applied["units"][0]["subtask"]
        closers = [c for c in applied["closing_subtasks"] if c["action"] == "create"]
        assert {c["title"].split(":")[0] for c in closers} == {
            name for name, action in expected_actions.items() if action == "create"
        }
        assert set(e.children()) == {unit_id, *(c["subtask"] for c in closers)}
        for closer in closers:
            assert blockers(e, closer["subtask"]) == {unit_id}


def test_closing_subtasks_added_once_blocked_by_every_unit_and_deduped_by_kind():
    closing = [
        {"id": "review", "title": "Review: example review"},
        {"id": "documentation", "title": "Documentation: example docs check"},
        {"id": "qa", "title": "QA: example check", "kind": "verification"},
    ]
    with env(closing=closing) as e:
        plan = good_plan(e)
        plan["units"][3]["kind"] = "docs"
        doc = e.json("decompose", "pd-1", "--units", e.plan_file(plan), "--execute")
        actions = {c["title"].split(":")[0]: c for c in doc["closing_subtasks"]}
        assert actions["Documentation"]["action"] == "skip"
        assert actions["Review"]["action"] == "create"
        assert actions["QA"]["action"] == "create"
        # Every unit blocks the closers; the recon unit was created done, so its
        # link was released to relates-to like any completed blocker's.
        unit_ids = {u["subtask"] for u in doc["units"] if u["status"] != "done"}
        assert blockers(e, actions["Review"]["subtask"]) == unit_ids
        assert blockers(e, actions["QA"]["subtask"]) == unit_ids
        titles = [c["title"] for c in e.children().values()]
        assert sum(t.startswith("Review:") for t in titles) == 1
        assert not any(t.startswith("Documentation:") for t in titles)
        # A verification unit replaces the configured QA closer.
        plan["units"][0]["kind"] = "verification"
        preview = e.json("decompose", "pd-1", "--units", e.plan_file(plan), "--refresh")
        qa = next(c for c in preview["closing_subtasks"] if c["title"].startswith("QA:"))
        assert qa["action"] == "skip"


# ---------------------------------------------------------------------------
# Refresh
# ---------------------------------------------------------------------------


def _applied(e: Env) -> dict[str, str]:
    doc = e.json("decompose", "pd-1", "--units", e.plan_file(good_plan(e)), "--execute")
    return {u["key"]: u["subtask"] for u in doc["units"]}


def test_refresh_grows_and_shrinks_with_inherited_closers():
    with env(items=_numbered(4)) as e:
        one = e.plan_file(_plan_from_groups(e, [[0, 1, 2, 3]]), "one.json")
        two = e.plan_file(_plan_from_groups(e, [[0, 1], [2, 3]]), "two.json")
        args = ("decompose", "pd-1", "--units")
        initial = e.json(*args, one, "--execute")
        unit_id = initial["units"][0]["subtask"]
        assert initial["created"] == [unit_id]

        grown = e.json(*args, two, "--refresh", "--execute")
        assert "single_unit" not in {w["code"] for w in grown["warnings"]}
        kept_unit, added_unit = [u["subtask"] for u in grown["units"]]
        assert kept_unit == unit_id
        review, docs = [c["subtask"] for c in grown["closing_subtasks"]]
        assert set(grown["created"]) == {added_unit, review, docs}
        for closer in (review, docs):
            assert blockers(e, closer) == {unit_id, added_unit}

        e.run("edit", review, "--status", "in_progress")
        e.run("delete", docs, "--force")
        shrunk = e.json(*args, one, "--refresh", "--execute")
        assert shrunk["created"] == []
        assert [(c["action"], c["subtask"]) for c in shrunk["closing_subtasks"]] == [
            ("keep", review)
        ]
        assert set(e.children()) == {unit_id, review}
        assert e.children()[review]["status"] == "in_progress"
        assert blockers(e, review) == {unit_id}
        attachment = e.run("attachment", "show", shrunk["plan_attachment"]["hash"])
        record = json.loads(attachment.stdout)["applied"]
        assert [c["subtask"] for c in record["closing"]] == [review]
        assert record["links"] == [[unit_id, review]]

        regrown = e.json(*args, two, "--refresh", "--execute")
        assert regrown["units"][0]["subtask"] == unit_id
        new_unit = regrown["units"][1]["subtask"]
        kept_review, new_docs = regrown["closing_subtasks"]
        assert (kept_review["action"], kept_review["subtask"]) == ("keep", review)
        assert new_docs["action"] == "create" and new_docs["subtask"] != docs
        assert set(regrown["created"]) == {new_unit, new_docs["subtask"]}
        for closer in (review, new_docs["subtask"]):
            assert blockers(e, closer) == {unit_id, new_unit}
        repeated = e.json(*args, two, "--refresh", "--execute")
        assert repeated["created"] == []
        assert set(e.children()) == {unit_id, new_unit, review, new_docs["subtask"]}


def test_refresh_packet_reports_ownership_and_changes():
    with env(closing=[]) as e:
        subs = _applied(e)
        e.run("edit", "pd-1", "--done-when", DONE_WHEN + "\n- [behavioral:new] Brand new item")
        packet = e.json("decompose", "pd-1", "--refresh")
        assert packet["refresh"] is True
        assert packet["last_plan"]["version"] == 1
        owners = {i["id"]: i["owner"] for i in packet["items"]}
        new_id = packet["items"][-1]["id"]
        assert owners[new_id] is None
        assert packet["changes_since_last_plan"]["added"] == [new_id]
        assert packet["changes_since_last_plan"]["uncovered"] == [new_id]
        assert owners[packet["items"][1]["id"]]["subtask"] == subs["store"]
        assert owners[packet["items"][9]["id"]] == "parent"


def test_refresh_updates_owner_keeps_manual_and_versions_plan():
    with env(closing=[]) as e:
        subs = _applied(e)
        e.run("add", "Manual follow-up", "--parent", "pd-1", "-p", "product")
        manual = max(e.children(), key=lambda i: int(i.split("-")[1]))
        new = DONE_WHEN + "\n- [behavioral:new] Brand new item"
        e.run("edit", "pd-1", "--done-when", new)
        plan = good_plan(e)
        new_id = e.ids()[-1]
        plan["units"][3]["items"].append(new_id)  # history unit now owns it
        doc = e.json("decompose", "pd-1", "--units", e.plan_file(plan), "--refresh", "--execute")
        by_key = {u["key"]: u for u in doc["units"]}
        assert by_key["history"]["subtask"] == subs["history"]
        assert by_key["history"]["action"] == "update"
        assert by_key["store"]["action"] == "keep"
        history = e.json("show", subs["history"])
        assert history["done_when"].endswith("- [behavioral:new] Brand new item")
        assert manual in e.children()
        assert [m["id"] for m in doc["manual_subtasks"]] == [manual]
        names = [a["filename"] for a in e.json("attachment", "list", "pd-1")]
        assert names.count("decompose-plan-v2.json") == 1


def test_refresh_needs_confirm_for_in_progress_and_done_units():
    with env(closing=[]) as e:
        subs = _applied(e)
        e.run("edit", subs["store"], "--status", "in_progress")
        plan = good_plan(e)
        moved = plan["units"][1]["items"].pop()
        plan["units"][2]["items"].append(moved)
        plan["units"][0]["title"] = "Recon: write path, renamed"  # recon is done
        planf = e.plan_file(plan)
        preview = e.json("decompose", "pd-1", "--units", planf, "--refresh")
        flagged = {c["subtask"] for c in preview["needs_confirm"]}
        assert flagged == {subs["store"], subs["recon"]}
        before = e.json("show", subs["store"])["done_when"]
        result = e.run("decompose", "pd-1", "--units", planf, "--refresh", "--execute", ok=False)
        assert result.exit_code == 1
        assert "--confirm" in result.stderr
        assert e.json("show", subs["store"])["done_when"] == before
        e.run("decompose", "pd-1", "--units", planf, "--refresh", "--execute", "--confirm")
        assert e.json("show", subs["store"])["done_when"] != before
        assert e.json("show", subs["store"])["status"] == "in_progress"


def test_refresh_deletes_dropped_open_unit_but_protects_landed_work():
    with env(closing=[]) as e:
        subs = _applied(e)
        plan = good_plan(e)
        hook = plan["units"].pop(2)
        plan["units"][1]["items"] += hook["items"]
        plan["units"][3]["blocked_by"] = ["history"]
        planf = e.plan_file(plan)
        doc = e.json("decompose", "pd-1", "--units", planf, "--refresh", "--execute")
        assert [d["subtask"] for d in doc["deleted"]] == [subs["hook"]]
        assert subs["hook"] not in e.children()
        # Dropping a done unit needs confirmation.
        plan2 = good_plan(e)
        recon = plan2["units"].pop(0)
        plan2["units"][0]["items"] = recon["items"] + plan2["units"][0]["items"]
        plan2["units"][0]["blocked_by"] = []
        hook2 = plan2["units"].pop(1)
        plan2["units"][0]["items"] += hook2["items"]
        plan2["units"][2]["blocked_by"] = ["history"]
        result = e.run(
            "decompose",
            "pd-1",
            "--units",
            e.plan_file(plan2, "p2.json"),
            "--refresh",
            "--execute",
            ok=False,
        )
        assert result.exit_code == 1
        assert subs["recon"] in e.children()


def test_refresh_matches_existing_hand_made_subtasks():
    with env(closing=[]) as e:
        e.run("decompose", "pd-1", "--per-item", "--execute")
        children = e.children()
        first = next(c for c in children.values() if c["title"] == ITEMS[0])
        plan = good_plan(e)
        plan["units"][0]["existing"] = first["id"]
        doc = e.json("decompose", "pd-1", "--units", e.plan_file(plan), "--refresh")
        recon = next(u for u in doc["units"] if u["key"] == "recon")
        assert recon["subtask"] == first["id"]
        # Per-item subtasks the plan does not claim are reported, not deleted.
        assert len(doc["manual_subtasks"]) == 9
        assert doc["deleted"] == []


def test_refresh_leaves_landed_descriptions_alone_when_only_the_brief_is_renamed():
    with env(closing=[]) as e:
        e.write("brief.md", BRIEF)
        e.run("attachment", "add", "pd-1", "brief.md", "--primary")
        subs = _applied(e)
        e.run("edit", subs["store"], "--status", "in_progress")
        e.write("renamed-brief.md", BRIEF + "\n## Risks\nNone.\n")
        e.run("attachment", "add", "pd-1", "renamed-brief.md", "--primary")
        doc = e.json("decompose", "pd-1", "--units", e.plan_file(good_plan(e)), "--refresh")
        by_key = {u["key"]: u for u in doc["units"]}
        assert doc["needs_confirm"] == []
        assert by_key["store"]["action"] == "keep"
        assert by_key["recon"]["action"] == "keep"  # done
        assert by_key["history"]["action"] == "update"  # open: description follows the brief


def test_refresh_is_idempotent():
    with env(closing=[]) as e:
        _applied(e)
        doc = e.json("decompose", "pd-1", "--units", e.plan_file(good_plan(e)), "--refresh")
        assert {u["action"] for u in doc["units"]} == {"keep"}
        assert doc["needs_confirm"] == [] and doc["deleted"] == []


# ---------------------------------------------------------------------------
# Nudges
# ---------------------------------------------------------------------------


def _nudge(result) -> bool:
    return "Definition changed" in result.output


def test_nudge_when_done_when_first_set_on_add_and_edit():
    with tempfile.TemporaryDirectory() as tmpdir:
        e = Env(tmpdir)
        r = e.run("add", "Task", "-p", "product", "--prefix", "pd", "--done-when", DONE_WHEN)
        assert _nudge(r) and "bloon decompose pd-1" in r.output
        e.run("add", "Other", "-p", "product")
        r = e.run("edit", "pd-2", "--done-when", DONE_WHEN)
        assert _nudge(r)
        doc = e.json("edit", "pd-2", "--done-when", DONE_WHEN + "\n- [static/structural] Extra")
        assert doc["decompose_nudge"]["command"] == "bloon decompose pd-2"


def test_nudge_quiet_on_typo_formatting_and_status_edits():
    with env() as e:
        typo = DONE_WHEN.replace("concurrent", "concurent")
        assert not _nudge(e.run("edit", "pd-1", "--done-when", typo))
        assert not _nudge(e.run("edit", "pd-1", "--done-when", DONE_WHEN.replace("- ", "* ")))
        assert not _nudge(e.run("edit", "pd-1", "--status", "in_progress"))
        assert not _nudge(e.run("edit", "pd-1", "--priority", "1"))


def test_nudge_on_item_added_removed_or_reworded():
    with env() as e:
        assert _nudge(e.run("edit", "pd-1", "--done-when", DONE_WHEN + "\n- [recon] New one"))
        assert _nudge(e.run("edit", "pd-1", "--done-when", "\n".join(DONE_WHEN.split("\n")[:5])))
        reworded = "\n".join(DONE_WHEN.split("\n")[:4] + ["- [behavioral:new] Something else"])
        assert _nudge(e.run("edit", "pd-1", "--done-when", reworded))


def test_nudge_after_subtasks_exist_suggests_refresh_and_names_owners():
    with env(closing=[]) as e:
        subs = _applied(e)
        lines = DONE_WHEN.split("\n")
        lines[2] = "- [behavioral:new] Records survive a restart and a power loss"
        doc = e.json("edit", "pd-1", "--done-when", "\n".join(lines))
        nudge = doc["decompose_nudge"]
        assert nudge["command"] == "bloon decompose pd-1 --refresh"
        assert any(o.startswith(subs["store"]) for o in nudge["owners"])


def test_nudge_on_material_description_rewrite_only():
    base = "\n".join(
        f"Line {n} explains one part of the problem in some detail." for n in range(10)
    )
    with env() as e:
        r = e.run("edit", "pd-1", "--description", base)
        assert _nudge(r)  # first real description
        small = base.replace("Line 3 explains", "Line 3 explain")  # typo
        assert not _nudge(e.run("edit", "pd-1", "--description", small))
        one_line = small.replace(
            "Line 5 explains one part of the problem in some detail.", "Totally different text."
        )
        assert not _nudge(e.run("edit", "pd-1", "--description", one_line))  # 10%
        rewritten = "\n".join(one_line.split("\n")[:6] + ["New A.", "New B.", "New C.", "New D."])
        assert _nudge(e.run("edit", "pd-1", "--description", rewritten))


def test_nudge_on_primary_attachment_added_or_replaced_only():
    with env() as e:
        e.write("brief.md", BRIEF)
        e.write("brief2.md", BRIEF + "\n## Risks\nMore.\n")
        r = e.run("attachment", "add", "pd-1", "brief.md", "--primary")
        assert _nudge(r) and "primary attachment added" in r.output
        assert not _nudge(e.run("attachment", "add", "pd-1", "brief.md", "--primary"))
        r = e.run("attachment", "add", "pd-1", "brief2.md", "--primary")
        assert "primary attachment replaced" in r.output
        assert not _nudge(e.run("attachment", "add", "pd-1", "brief.md", "--label", "notes"))


def test_dump_lists_but_does_not_inline_plan_versions():
    with env(closing=[]) as e:
        _applied(e)
        out = e.run("attachment", "dump", "pd-1").output
        assert "decompose-plan-v1.json" in out
        assert '"applied"' not in out


# ---------------------------------------------------------------------------
# Pure rules
# ---------------------------------------------------------------------------


def test_description_change_fraction_ignores_typos_and_formatting():
    from bloon.decompose_plan import description_change_fraction

    text = "alpha line here\nbeta line here\ngamma line here\ndelta line here"
    assert description_change_fraction(text, text.replace("alpha", "alpah")) == 0
    assert description_change_fraction(text, text.replace("alpha line", "**alpha** line")) == 0
    assert description_change_fraction(text, "completely\nnew\ntext") == 1.0


def test_compute_waves_orders_by_dependency():
    from bloon.decompose_plan import compute_waves

    edges = {"a": {"b", "c"}, "b": {"d"}, "c": {"d"}}
    assert compute_waves(["a", "b", "c", "d"], edges) == [["a"], ["b", "c"], ["d"]]


@pytest.mark.parametrize(
    "alias, kind",
    [
        ("recon", "research"),
        ("build", "implementation"),
        ("proof", "verification"),
        ("decision", "operator"),
        ("Docs", "docs"),
        ("review", "review"),
    ],
)
def test_kind_aliases(alias, kind):
    from bloon.decompose_plan import normalize_kind

    assert normalize_kind(alias) == kind
