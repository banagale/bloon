"""Safe edits: tag guard, per-field diffs, field history and revert."""

import json
import sqlite3
import tempfile
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import main


@pytest.fixture
def runner():
    with tempfile.TemporaryDirectory() as tmpdir:
        r = CliRunner()
        r.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db"), "CLAUDE_SESSION_ID": ""}
        r.db_path = Path(tmpdir) / "test.db"
        yield r


def _run(runner, *args):
    return runner.invoke(main, list(args), catch_exceptions=False)


def _add(runner, title="Example task", tags="one,two"):
    args = ["add", title, "-p", "product", "--prefix", "pd"]
    if tags:
        args += ["--tags", tags]
    result = _run(runner, *args)
    assert result.exit_code == 0, result.output
    return result


def _task(runner, task_id="pd-1"):
    result = _run(runner, "show", task_id, "--json")
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def _db(runner):
    conn = sqlite3.connect(runner.db_path)
    conn.row_factory = sqlite3.Row
    return conn


# -- tag guard ---------------------------------------------------------------


def test_add_tags_sets_tags_on_new_task(runner):
    _add(runner, tags="one,two")
    assert _task(runner)["tags"] == ["one", "two"]


def test_bare_tags_that_drop_existing_tags_is_refused(runner):
    _add(runner)
    result = _run(runner, "edit", "pd-1", "--tags", "three")
    assert result.exit_code != 0
    assert "one, two" in result.output
    assert "bloon edit pd-1 --add-tag three" in result.output
    assert "bloon edit pd-1 --replace-tags three" in result.output
    assert _task(runner)["tags"] == ["one", "two"]


def test_bare_tag_alias_is_guarded_too(runner):
    _add(runner)
    result = _run(runner, "edit", "pd-1", "--tag", "three")
    assert result.exit_code != 0
    assert _task(runner)["tags"] == ["one", "two"]


def test_refusal_json_names_dropped_tags_and_commands(runner):
    _add(runner)
    result = _run(runner, "edit", "pd-1", "--tags", "two,three", "--json")
    assert result.exit_code != 0
    doc = json.loads(result.output.strip().splitlines()[-1])
    assert doc["would_drop"] == ["one"]
    assert doc["current_tags"] == ["one", "two"]
    assert doc["add_command"] == "bloon edit pd-1 --add-tag three"
    assert doc["replace_command"] == "bloon edit pd-1 --replace-tags two,three"


def test_empty_bare_tags_is_refused_when_tags_exist(runner):
    _add(runner)
    result = _run(runner, "edit", "pd-1", "--tags", "")
    assert result.exit_code != 0
    assert _task(runner)["tags"] == ["one", "two"]


def test_superset_bare_tags_behaves_as_add(runner):
    _add(runner)
    result = _run(runner, "edit", "pd-1", "--tags", "two,one,three")
    assert result.exit_code == 0, result.output
    assert _task(runner)["tags"] == ["one", "two", "three"]


def test_bare_tags_on_untagged_task_adds(runner):
    _add(runner, tags=None)
    result = _run(runner, "edit", "pd-1", "--tags", "one")
    assert result.exit_code == 0, result.output
    assert _task(runner)["tags"] == ["one"]


def test_replace_tags_overwrites_and_empty_clears(runner):
    _add(runner)
    assert _run(runner, "edit", "pd-1", "--replace-tags", "three").exit_code == 0
    assert _task(runner)["tags"] == ["three"]
    assert _run(runner, "edit", "pd-1", "--replace-tags", "").exit_code == 0
    assert _task(runner)["tags"] == []


def test_replace_tags_cannot_combine_with_other_tag_flags(runner):
    _add(runner)
    result = _run(runner, "edit", "pd-1", "--replace-tags", "a", "--add-tag", "b")
    assert result.exit_code != 0
    assert _task(runner)["tags"] == ["one", "two"]


def test_add_and_rm_tag_accept_comma_lists_and_repeats(runner):
    _add(runner)
    result = _run(
        runner,
        "edit",
        "pd-1",
        "--add-tag",
        "three,four",
        "--add-tag",
        "five",
        "--rm-tag",
        "one,four",
    )
    assert result.exit_code == 0, result.output
    assert _task(runner)["tags"] == ["two", "three", "five"]


def test_rm_tag_that_is_not_present_is_reported(runner):
    _add(runner)
    result = _run(runner, "edit", "pd-1", "--rm-tag", "absent")
    assert result.exit_code == 0
    assert "Not tagged on pd-1: absent" in result.output
    assert _task(runner)["tags"] == ["one", "two"]


# -- diffs -------------------------------------------------------------------


def test_edit_prints_per_field_diff(runner):
    _add(runner)
    result = _run(runner, "edit", "pd-1", "--add-tag", "three", "--title", "Renamed task")
    assert result.exit_code == 0
    assert "title: Example task -> Renamed task" in result.output
    assert "tags: one, two -> one, two, three  (+three)" in result.output
    assert "priority" not in result.output


def test_edit_json_includes_changes(runner):
    _add(runner)
    result = _run(runner, "edit", "pd-1", "--rm-tag", "one", "--priority", "p0", "--json")
    doc = json.loads(result.output)
    assert doc["id"] == "pd-1"
    assert {"field": "tags", "before": ["one", "two"], "after": ["two"]} in doc["changes"]
    priority = next(c for c in doc["changes"] if c["field"] == "priority")
    assert priority["after"] == 0
    assert {c["field"] for c in doc["changes"]} == {"tags", "priority"}


def test_multiline_done_when_diff_is_line_level_and_untruncated(runner):
    _add(runner)
    long_line = "- " + "a very long criterion " * 10
    criteria = long_line + "\n- second"
    result = _run(runner, "edit", "pd-1", "--done-when", criteria)
    assert result.exit_code == 0
    assert "chars]" not in result.output
    assert "..." not in result.output
    assert long_line.strip() in result.output.replace("\n", "")
    result = _run(runner, "edit", "pd-1", "--done-when", long_line + "\n- third")
    assert "- - second" in result.output
    assert "+ - third" in result.output
    assert "(1 unchanged line)" in result.output
    doc = json.loads(_run(runner, "edit", "pd-1", "--description", "Body", "--json").output)
    assert doc["changes"] == [{"field": "description", "before": None, "after": "Body"}]


def test_parent_and_expectations_appear_in_diff(runner):
    _add(runner)
    _add(runner, title="Umbrella", tags=None)
    result = _run(runner, "edit", "pd-1", "--parent", "pd-2", "--needs-pr")
    assert "parent: (none) -> pd-2" in result.output
    assert "expectations: (none) -> needs_pr" in result.output


def test_noop_edit_writes_nothing(runner):
    _add(runner)
    before = _task(runner)["updated_at"]
    result = _run(runner, "edit", "pd-1", "--add-tag", "one", "--json")
    assert json.loads(result.output)["changes"] == []
    assert _task(runner)["updated_at"] == before
    assert _run(runner, "history", "pd-1", "--json").exit_code == 0
    assert json.loads(_run(runner, "history", "pd-1", "--json").output)["changes"] == []


# -- history and revert ------------------------------------------------------


def test_history_lists_field_changes_newest_first(runner):
    _add(runner)
    _run(runner, "edit", "pd-1", "--add-tag", "three")
    _run(runner, "edit", "pd-1", "--title", "Renamed")
    _run(runner, "edit", "pd-1", "--status", "in_progress")
    doc = json.loads(_run(runner, "history", "pd-1", "--json").output)
    fields = [c["field"] for c in doc["changes"]]
    assert fields == ["status", "title", "tags"]
    assert doc["changes"][2]["before"] == ["one", "two"]
    text = _run(runner, "history", "pd-1").output
    assert "tags: one, two -> one, two, three" in text
    assert "via edit" in text


def test_history_field_filter_accepts_spellings(runner):
    _add(runner)
    _run(runner, "edit", "pd-1", "--done-when", "- first")
    _run(runner, "edit", "pd-1", "--title", "Renamed")
    for spelling in ("done-when", "done_when", "DONE_WHEN"):
        doc = json.loads(_run(runner, "history", "pd-1", "--field", spelling, "--json").output)
        assert [c["field"] for c in doc["changes"]] == ["done_when"]
    result = _run(runner, "history", "pd-1", "--field", "bogus")
    assert result.exit_code != 0
    assert "Valid fields" in result.output


def test_revert_restores_value_before_latest_change(runner):
    _add(runner)
    _run(runner, "edit", "pd-1", "--replace-tags", "three")
    result = _run(runner, "revert", "pd-1", "--field", "tags")
    assert result.exit_code == 0, result.output
    assert "tags: three -> one, two" in result.output
    assert _task(runner)["tags"] == ["one", "two"]


def test_revert_twice_redoes(runner):
    _add(runner)
    _run(runner, "edit", "pd-1", "--replace-tags", "three")
    _run(runner, "revert", "pd-1", "--field", "tags")
    _run(runner, "revert", "pd-1", "--field", "tags")
    assert _task(runner)["tags"] == ["three"]


def test_revert_event_selector(runner):
    _add(runner)
    _run(runner, "edit", "pd-1", "--title", "Second")
    _run(runner, "edit", "pd-1", "--title", "Third")
    changes = json.loads(_run(runner, "history", "pd-1", "--json").output)["changes"]
    oldest = changes[-1]["event_id"]
    result = _run(runner, "revert", "pd-1", "--field", "title", "--event", str(oldest))
    # The field moved on since that event, so it needs --force.
    assert result.exit_code != 0
    assert "--force" in result.output
    result = _run(
        runner, "revert", "pd-1", "--field", "title", "--event", str(oldest), "--force", "--json"
    )
    assert result.exit_code == 0, result.output
    doc = json.loads(result.output)
    assert doc["title"] == "Example task"
    assert doc["changes"] == [{"field": "title", "before": "Third", "after": "Example task"}]
    assert doc["reverted_event"] == oldest


def test_revert_refuses_when_field_changed_outside_history(runner):
    _add(runner)
    _run(runner, "edit", "pd-1", "--done-when", "- first")
    conn = _db(runner)
    conn.execute("UPDATE tasks SET done_when = '- pulled from elsewhere' WHERE id = 'pd-1'")
    conn.commit()
    conn.close()
    result = _run(runner, "revert", "pd-1", "--field", "done_when")
    assert result.exit_code != 0
    assert _task(runner)["done_when"] == "- pulled from elsewhere"


def test_revert_without_history_fails(runner):
    _add(runner)
    result = _run(runner, "revert", "pd-1", "--field", "owner")
    assert result.exit_code != 0
    assert "this machine" in result.output


def test_revert_goes_through_update_path(runner):
    _add(runner)
    _run(runner, "edit", "pd-1", "--description", "First")
    before = _task(runner)["updated_at"]
    _run(runner, "revert", "pd-1", "--field", "description")
    after = _task(runner)
    assert after["description"] is None
    assert after["updated_at"] > before
    history = json.loads(_run(runner, "history", "pd-1", "--json").output)["changes"]
    assert history[0]["source"] == "revert"


def test_revert_parent_and_status(runner):
    _add(runner)
    _add(runner, title="Umbrella", tags=None)
    _run(runner, "edit", "pd-1", "--parent", "pd-2")
    _run(runner, "revert", "pd-1", "--field", "parent")
    assert _task(runner)["parent_id"] is None
    _run(runner, "edit", "pd-1", "--status", "in_progress")
    _run(runner, "undo", "pd-1", "--field", "status")
    assert _task(runner)["status"] == "open"


# -- other replace-all paths are recoverable ---------------------------------


def test_decompose_define_is_recorded(runner):
    _add(runner)
    _run(runner, "edit", "pd-1", "--done-when", "- original")
    assert _run(runner, "decompose", "pd-1", "--define", "- replaced").exit_code == 0
    _run(runner, "revert", "pd-1", "--field", "done_when")
    assert _task(runner)["done_when"] == "- original"


def test_block_unblock_recorded(runner):
    _add(runner)
    _run(runner, "block", "pd-1", "--by", "external thing")
    changes = json.loads(_run(runner, "history", "pd-1", "--json").output)["changes"]
    assert changes[0]["field"] == "blocked_by"


def test_comment_edit_keeps_previous_body(runner):
    _add(runner)
    _run(runner, "comment", "pd-1", "Original comment")
    _run(runner, "comment", "pd-1", "--edit", "1", "Replacement")
    log = json.loads(_run(runner, "log", "pd-1", "--json").output)
    edited = next(e for e in log if e["event_type"] == "comment_edited")
    assert edited["metadata"]["from"] == "Original comment"
    assert "was: Original comment" in _run(runner, "log", "pd-1").output
    _run(runner, "comment", "pd-1", "--delete", "1")
    log = json.loads(_run(runner, "log", "pd-1", "--json").output)
    deleted = next(e for e in log if e["event_type"] == "comment_deleted")
    assert deleted["metadata"]["body"] == "Replacement"


def test_queue_set_reports_what_it_replaced(runner):
    _add(runner)
    _add(runner, title="Second", tags=None)
    _add(runner, title="Third", tags=None)
    added = _run(runner, "queue", "add", "pd-1")
    assert added.exit_code == 0, added.output
    _run(runner, "queue", "add", "pd-2")
    listed = _run(runner, "queue", "list", "-p", "product")
    assert "pd-2" in listed.output, listed.output
    result = _run(runner, "queue", "set", "pd-3", "-p", "product")
    assert result.exit_code == 0, result.output
    assert "bloon queue set pd-1 pd-2" in result.output
    doc = json.loads(_run(runner, "queue", "set", "pd-1", "-p", "product", "--json").output)
    assert doc["previous"] == ["pd-3"]


def test_re_adding_a_ref_keeps_its_description(runner):
    _add(runner)
    _run(runner, "ref", "pd-1", "--add", "url:https://example.test/doc|Design notes")
    _run(runner, "ref", "pd-1", "--add", "url:https://example.test/doc")
    refs = json.loads(_run(runner, "show", "pd-1", "--json").output)["refs"]
    assert refs[0]["description"] == "Design notes"
    _run(runner, "ref", "pd-1", "--add", "url:https://example.test/doc|Revised notes")
    refs = json.loads(_run(runner, "show", "pd-1", "--json").output)["refs"]
    assert refs[0]["description"] == "Revised notes"
