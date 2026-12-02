"""Project rename keeps task numbers and, on request, old ids (bl-663)."""

import json
import sqlite3
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli.main import main
from bloon.db import (
    create_project,
    create_task_with_next_id,
    get_connection,
    get_project_renames,
    prefix_exists,
    rename_project,
    resolve_task_alias,
)


@pytest.fixture
def runner(tmp_path: Path) -> CliRunner:
    return CliRunner(env={"BLOON_DB_PATH": str(tmp_path / "test.db"), "BLOON_AUTO_SYNC": "0"})


def _db(runner: CliRunner) -> sqlite3.Connection:
    return get_connection(Path(runner.env["BLOON_DB_PATH"]))


def _ok(runner: CliRunner, *argv: str):
    result = runner.invoke(main, list(argv))
    assert result.exit_code == 0, result.output
    return result


def _seed(runner: CliRunner, count: int = 3) -> None:
    """Project alpha/al with tasks al-1..al-N; al-2 is a child of al-1."""
    _ok(runner, "project", "add", "alpha", "--prefix", "al")
    for n in range(1, count + 1):
        argv = ["add", f"Task {n}", "-p", "alpha"]
        if n == 2:
            argv += ["--parent", "al-1"]
        _ok(runner, *argv)


def _rename(runner: CliRunner, *flags: str, old="alpha", new="beta", prefix="be"):
    return runner.invoke(
        main, ["project", "rename", old, new, "--prefix", prefix, "--force", *flags]
    )


def _alias_count(runner: CliRunner) -> int:
    conn = _db(runner)
    try:
        return conn.execute("SELECT COUNT(*) FROM task_aliases").fetchone()[0]
    finally:
        conn.close()


# -- prefix change keeps numbers ---------------------------------------------


def test_prefix_only_change_keeps_numbers(runner):
    _seed(runner)
    result = _rename(runner, "--no-reserve-alias", new="alpha")
    assert result.exit_code == 0, result.output
    data = json.loads(_ok(runner, "show", "be-2", "--json").stdout)
    assert data["project"] == "alpha" and data["parent_id"] == "be-1"
    for n in (1, 3):
        assert json.loads(_ok(runner, "show", f"be-{n}", "--json").stdout)["id"] == f"be-{n}"


def test_name_and_prefix_change_keeps_numbers(runner):
    _seed(runner)
    result = _rename(runner, "--reserve-alias", "--json")
    data = json.loads(result.stdout)
    assert [(m["old"], m["new"]) for m in data["id_mapping"]] == [
        ("al-1", "be-1"),
        ("al-2", "be-2"),
        ("al-3", "be-3"),
    ]
    assert data["new_name"] == "beta" and data["max_seq"] == 3


def test_name_only_rename_needs_no_flag(runner):
    _seed(runner)
    result = runner.invoke(
        main, ["project", "rename", "alpha", "gamma", "--prefix", "al", "--force"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(_ok(runner, "show", "al-1", "--json").stdout)["project"] == "gamma"
    assert _alias_count(runner) == 0


# -- the required choice --------------------------------------------------------


def test_rename_with_tasks_and_no_flag_is_refused_and_changes_nothing(runner):
    _seed(runner)
    result = _rename(runner)
    assert result.exit_code != 0
    assert result.stdout == ""
    err = " ".join(result.stderr.split())
    assert "3 task(s)" in err
    assert "--reserve-alias" in err and "--no-reserve-alias" in err
    assert "al-3" in err  # an example old id
    assert "Recommended for any project already in use" in err
    assert "attachments" in err and "--rewrite-text" in err
    # Nothing changed.
    assert json.loads(_ok(runner, "show", "al-1", "--json").stdout)["project"] == "alpha"
    conn = _db(runner)
    assert get_project_renames(conn) == []
    conn.close()


def test_refusal_is_a_structured_json_error(runner):
    _seed(runner)
    result = _rename(runner, "--json")
    assert result.exit_code != 0
    assert result.stdout == ""
    doc = json.loads(result.stderr)
    assert doc["code"] == "reserve_alias_choice_required"
    assert doc["task_count"] == 3
    assert doc["old_prefix"] == "al" and doc["new_prefix"] == "be"
    assert set(doc["options"]) == {"--reserve-alias", "--no-reserve-alias"}
    assert "error" in doc and "explanation" in doc


def test_empty_project_renames_without_flag_and_reserves_nothing(runner):
    _ok(runner, "project", "add", "alpha", "--prefix", "al")
    result = _rename(runner)
    assert result.exit_code == 0, result.output
    assert _alias_count(runner) == 0
    _ok(runner, "project", "add", "gamma", "--prefix", "al")  # the old prefix is free
    conn = _db(runner)
    [record] = [r for r in get_project_renames(conn) if r["old_name"] == "alpha"]
    assert record["reserved"] == 0 and record["max_seq"] == 0
    conn.close()


# -- --reserve-alias --------------------------------------------------------------


def test_reserve_alias_keeps_old_ids_working_across_commands(runner, tmp_path):
    _seed(runner)
    assert _rename(runner, "--reserve-alias").exit_code == 0
    assert _alias_count(runner) == 3

    result = _ok(runner, "show", "al-1")
    assert "al-1 redirected to be-1 (renamed: prefix al- is now be-)" in result.stderr
    data = json.loads(_ok(runner, "show", "al-1", "--json").stdout)
    assert data["id"] == "be-1" and data["redirected_from"] == "al-1"
    assert "al-1" in data["formerly"]

    result = _ok(runner, "edit", "al-3", "--title", "Edited through old id")
    assert "renamed" in result.stderr
    assert json.loads(_ok(runner, "show", "be-3", "--json").stdout)["title"] == (
        "Edited through old id"
    )
    _ok(runner, "comment", "al-3", "Comment through old id")
    data = json.loads(_ok(runner, "show", "be-3", "--json").stdout)
    assert any(c["body"] == "Comment through old id" for c in data["comments"])

    _ok(runner, "link", "al-3", "blocks", "al-1")
    links = json.loads(_ok(runner, "show", "be-1", "--json").stdout)["links"]
    assert json.dumps(links).count("be-3") >= 1 and "al-3" not in json.dumps(links)

    note = tmp_path / "note.txt"
    note.write_text("attached through an old id")
    _ok(runner, "attach", "al-3", str(note), "--primary")
    data = json.loads(_ok(runner, "attachment", "list", "be-3", "--json").stdout)
    assert len(data) == 1

    context = json.loads(_ok(runner, "context", "al-1", "--json").stdout)
    assert context["task"]["id"] == "be-1"
    context = json.loads(_ok(runner, "context", "al-3", "--json").stdout)
    assert context["task"]["id"] == "be-3"
    assert context["primary_attachment"]["text"] == "attached through an old id"
    assert context["attachments"][0]["hash"] == data[0]["hash"]
    assert any(entry["command"] == "bloon show be-3 --json" for entry in context["omissions"])

    result = _ok(runner, "done", "al-2", "--json")
    assert "be-2" in result.stdout and "al-2" not in result.stdout
    assert result.stderr == ""  # --json carries the resolved id instead of a note
    assert json.loads(_ok(runner, "show", "be-2", "--json").stdout)["status"] == "done"


def test_reserve_alias_focus_from_old_id_sets_the_new_id(runner):
    _seed(runner)
    assert _rename(runner, "--reserve-alias").exit_code == 0
    with runner.isolated_filesystem():
        result = _ok(runner, "focus", "al-1")
        assert "renamed" in result.stderr
    conn = _db(runner)
    rows = [r[0] for r in conn.execute("SELECT task_id FROM focus")]
    conn.close()
    assert rows == ["be-1"]


def test_reserved_prefix_is_refused_for_add_and_rename_naming_the_holder(runner):
    _seed(runner)
    assert _rename(runner, "--reserve-alias").exit_code == 0

    result = runner.invoke(main, ["project", "add", "gamma", "--prefix", "al"])
    assert result.exit_code != 0
    assert "reserved" in result.output and "'alpha' (now 'beta')" in result.output

    result = runner.invoke(main, ["add", "Task", "-p", "gamma", "--prefix", "al"])
    assert result.exit_code != 0
    assert "reserved" in result.output and "'alpha'" in result.output

    _ok(runner, "project", "add", "gamma", "--prefix", "ga")
    result = runner.invoke(
        main, ["project", "rename", "gamma", "gamma", "--prefix", "al", "--force", "--json"]
    )
    assert result.exit_code != 0
    assert "'alpha' (now 'beta')" in json.loads(result.stderr)["error"]

    conn = _db(runner)
    assert prefix_exists(conn, "al")
    with pytest.raises(ValueError, match="reserved"):
        create_project(conn, "delta", "al")
    conn.close()


def test_project_may_return_to_a_prefix_it_reserved(runner):
    _seed(runner)
    assert _rename(runner, "--reserve-alias").exit_code == 0
    result = _rename(runner, "--reserve-alias", old="beta", new="alpha", prefix="al")
    assert result.exit_code == 0, result.output
    assert json.loads(_ok(runner, "show", "al-1", "--json").stdout)["id"] == "al-1"
    data = json.loads(_ok(runner, "show", "be-1", "--json").stdout)
    assert data["id"] == "al-1" and data["redirected_from"] == "be-1"
    conn = _db(runner)
    # No alias points at itself, and only 'be' is reserved now.
    assert (
        conn.execute("SELECT COUNT(*) FROM task_aliases WHERE old_id = new_id").fetchone()[0] == 0
    )
    assert (
        prefix_exists(conn, "be")
        and conn.execute(
            "SELECT COUNT(*) FROM project_renames WHERE old_prefix = 'al' AND reserved = 1"
        ).fetchone()[0]
        == 0
    )
    conn.close()


# -- --no-reserve-alias and reserve-alias after the fact ---------------------------


def test_no_reserve_alias_writes_no_aliases_and_frees_the_prefix(runner):
    _seed(runner)
    assert _rename(runner, "--no-reserve-alias").exit_code == 0
    assert _alias_count(runner) == 0
    assert runner.invoke(main, ["show", "al-1"]).exit_code != 0
    conn = _db(runner)
    assert not prefix_exists(conn, "al")
    conn.close()


@pytest.mark.parametrize("flag", ["--reserve-alias", "--no-reserve-alias"])
def test_every_rename_is_recorded(runner, flag):
    _seed(runner, count=4)
    assert _rename(runner, flag).exit_code == 0
    conn = _db(runner)
    [record] = get_project_renames(conn, "beta")
    conn.close()
    assert (record["old_prefix"], record["new_prefix"], record["max_seq"]) == ("al", "be", 4)
    assert (record["old_name"], record["new_name"]) == ("alpha", "beta")
    assert record["reserved"] == (1 if flag == "--reserve-alias" else 0)


def test_reserve_alias_command_applies_a_past_rename(runner):
    _seed(runner)
    assert _rename(runner, "--no-reserve-alias").exit_code == 0
    _ok(runner, "add", "Created after the rename", "-p", "beta")  # be-4

    data = json.loads(_ok(runner, "project", "reserve-alias", "beta", "--json").stdout)
    assert data["prefixes"] == ["al"] and data["aliases_written"] == 3

    data = json.loads(_ok(runner, "show", "al-2", "--json").stdout)
    assert data["id"] == "be-2"
    assert runner.invoke(main, ["show", "al-4"]).exit_code != 0  # did not exist then
    result = runner.invoke(main, ["project", "add", "gamma", "--prefix", "al"])
    assert result.exit_code != 0 and "reserved" in result.output

    # Running it again has nothing left to do.
    data = json.loads(_ok(runner, "project", "reserve-alias", "beta", "--json").stdout)
    assert data["prefixes"] == [] and data["already_reserved"] == ["al"]


def test_reserve_alias_command_refuses_when_the_prefix_was_taken(runner):
    _seed(runner)
    assert _rename(runner, "--no-reserve-alias").exit_code == 0
    _ok(runner, "project", "add", "gamma", "--prefix", "al")

    result = runner.invoke(main, ["project", "reserve-alias", "beta"])
    assert result.exit_code != 0
    assert "'gamma'" in result.stderr
    assert _alias_count(runner) == 0

    result = runner.invoke(main, ["project", "reserve-alias", "beta", "--json"])
    assert result.exit_code != 0 and "'gamma'" in json.loads(result.stderr)["error"]


def test_reserve_alias_command_follows_a_later_move(runner):
    _seed(runner)
    assert _rename(runner, "--no-reserve-alias").exit_code == 0
    _ok(runner, "project", "add", "gamma", "--prefix", "ga")
    _ok(runner, "move", "be-3", "gamma")
    _ok(runner, "project", "reserve-alias", "beta")
    assert json.loads(_ok(runner, "show", "al-3", "--json").stdout)["id"] == "ga-1"


# -- text rewrite --------------------------------------------------------------------


def test_rewrite_text_rewrites_old_ids_and_reports_a_count(runner, tmp_path):
    _seed(runner)
    _ok(runner, "project", "add", "gamma", "--prefix", "ga")
    _ok(
        runner,
        "add",
        "Other",
        "-p",
        "gamma",
        "--description",
        "Depends on al-1 and AL-3, not al-10",
    )
    _ok(runner, "edit", "al-1", "--done-when", "- al-2 is closed")
    _ok(runner, "comment", "al-3", "See al-1; al-99 is unrelated; xal-1 too")
    note = tmp_path / "attached.md"
    note.write_text("mentions al-1")
    _ok(runner, "attach", "al-1", str(note))

    result = _rename(runner, "--reserve-alias", "--rewrite-text", "--json")
    data = json.loads(result.stdout)
    assert data["text_rewrites"] == 4 and data["text_fields_changed"] == 3

    other = json.loads(_ok(runner, "show", "ga-1", "--json").stdout)
    assert other["description"] == "Depends on be-1 and BE-3, not al-10"
    first = json.loads(_ok(runner, "show", "be-1", "--json").stdout)
    assert "be-2 is closed" in first["done_when"]
    third = json.loads(_ok(runner, "show", "be-3", "--json").stdout)
    assert third["comments"][0]["body"] == "See be-1; al-99 is unrelated; xal-1 too"

    # Attachment contents are never rewritten.
    conn = _db(runner)
    blob = conn.execute("SELECT content FROM attachments").fetchone()[0]
    conn.close()
    assert bytes(blob) == b"mentions al-1"


def test_rewrite_text_text_output_reports_count(runner):
    _seed(runner)
    _ok(runner, "comment", "al-1", "al-2 first")
    result = _rename(runner, "--no-reserve-alias", "--rewrite-text")
    assert result.exit_code == 0, result.output
    assert "Rewrote 1 old id(s)" in result.stdout


def test_without_rewrite_text_free_text_is_untouched(runner):
    _seed(runner)
    _ok(runner, "comment", "al-1", "al-2 first")
    assert _rename(runner, "--reserve-alias").exit_code == 0
    data = json.loads(_ok(runner, "show", "be-1", "--json").stdout)
    assert data["comments"][0]["body"] == "al-2 first"


# -- preserved behaviour ---------------------------------------------------------------


def test_move_aliases_survive_a_reserved_rename(runner):
    _ok(runner, "add", "Moving", "-p", "source", "--prefix", "sr")
    _ok(runner, "project", "add", "alpha", "--prefix", "al")
    _ok(runner, "move", "sr-1", "alpha")  # sr-1 -> al-1
    assert _rename(runner, "--reserve-alias").exit_code == 0
    conn = _db(runner)
    assert resolve_task_alias(conn, "sr-1") == "be-1"
    assert resolve_task_alias(conn, "al-1") == "be-1"
    conn.close()
    result = _ok(runner, "show", "sr-1")
    assert "sr-1 redirected to be-1 (moved)" in result.stderr


def test_db_rename_defaults_to_no_aliases(tmp_path):
    conn = get_connection(tmp_path / "test.db")
    from bloon.db import init_db

    init_db(conn)
    create_project(conn, "alpha", "al")
    create_task_with_next_id(conn, "Task", "alpha")
    renamed = rename_project(conn, "alpha", "beta", "be")
    assert renamed.id_mapping == [("al-1", "be-1")] and not renamed.reserved
    assert resolve_task_alias(conn, "al-1") is None
    conn.close()
