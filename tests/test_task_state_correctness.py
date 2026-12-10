"""Regression tests for the task-state and blocker correctness cluster.

Covers:
- H5: non-terminal (open OR in_progress) blockers exclude a task from ready;
  only done/archived/closed blockers release it.
- H6/M14: block --by validates real registered-prefix ID shapes and existence,
  rejecting unknown IDs, self-blocks, and cycles.
- H7: database focus is anchored at the project root, so focus set in a
  subdirectory is visible from the project root.
- M8: edit --status accepts only valid statuses (case-insensitive).
- M9: add --done-when and decompose --define reject whitespace-only criteria.
- M13: done on a parent with open children warns rather than silently
  succeeding.
- M15: init autofocus does not overwrite an explicit focus.
"""

import json
import os
import tempfile
from pathlib import Path

from click.testing import CliRunner

from bloon.cli.common import focused_task_id, set_focus_for_cwd
from bloon.cli.main import main
from bloon.db import create_project, create_task, get_connection, init_db
from bloon.ids import is_valid_id


def _extract_task_id(output):
    """Extract task ID from CLI output (handles 'Registered project' messages)."""
    for line in output.strip().splitlines():
        if line.startswith("Created "):
            return line.split(":")[0].replace("Created ", "").strip()
    return None


def _mk_task(runner, title, **kwargs):
    args = ["add", title, "-p", "product", "--prefix", "pd"]
    for key, value in kwargs.items():
        args.extend([f"--{key.replace('_', '-')}", value])
    result = runner.invoke(main, args)
    assert result.exit_code == 0, result.output
    return _extract_task_id(result.output)


# ---------------------------------------------------------------------------
# H5: in_progress blockers keep a task out of ready
# ---------------------------------------------------------------------------


def test_in_progress_blocker_keeps_task_blocked():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}

        blocked = _mk_task(runner, "Dependent task")
        blocker = _mk_task(runner, "Blocking task")

        assert runner.invoke(main, ["block", blocked, "--by", blocker]).exit_code == 0

        # Blocker in_progress must still block the dependent.
        assert runner.invoke(main, ["edit", blocker, "--status", "in_progress"]).exit_code == 0

        result = runner.invoke(main, ["ready", "--global", "--json"])
        ids = {t["id"] for t in json.loads(result.output)}
        assert blocked not in ids

        blocked_result = runner.invoke(main, ["blocked", "--global", "--json"])
        blocked_ids = {t["id"] for t in json.loads(blocked_result.output)}
        assert blocked in blocked_ids


def test_done_blocker_releases_task():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}

        blocked = _mk_task(runner, "Dependent task")
        blocker = _mk_task(runner, "Blocking task")
        assert runner.invoke(main, ["block", blocked, "--by", blocker]).exit_code == 0

        # Only a terminal blocker releases the dependent.
        assert runner.invoke(main, ["done", blocker]).exit_code == 0

        result = runner.invoke(main, ["ready", "--global", "--json"])
        ids = {t["id"] for t in json.loads(result.output)}
        assert blocked in ids


# ---------------------------------------------------------------------------
# H6 / M14: block --by validation
# ---------------------------------------------------------------------------


def test_is_valid_id_recognizes_real_and_legacy_shapes():
    assert is_valid_id("pd-7")
    assert is_valid_id("bl-605")
    assert is_valid_id("bl-a1b2")  # legacy hash shape
    assert not is_valid_id("PD-7")  # uppercase prefix is not a task ID
    assert not is_valid_id("waiting on vendor")
    assert not is_valid_id("release-x")
    # Prefix-constrained recognition: unregistered prefix is not an ID.
    assert is_valid_id("pd-7", {"pd"})
    assert not is_valid_id("zz-7", {"pd"})


def test_block_by_unknown_task_id_rejected():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}
        task = _mk_task(runner, "Real task")

        # Looks like a registered-prefix ID but does not exist.
        result = runner.invoke(main, ["block", task, "--by", "pd-999"])
        assert result.exit_code != 0
        assert "no such task exists" in result.output


def test_block_by_freeform_string_accepted():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}
        task = _mk_task(runner, "Real task")

        result = runner.invoke(main, ["block", task, "--by", "waiting on vendor"])
        assert result.exit_code == 0, result.output


def test_self_block_rejected():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}
        task = _mk_task(runner, "Real task")

        result = runner.invoke(main, ["block", task, "--by", task])
        assert result.exit_code != 0
        assert "cannot block itself" in result.output


def test_block_cycle_rejected():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}
        a = _mk_task(runner, "Task A")
        b = _mk_task(runner, "Task B")

        # a blocked by b (b blocks a).
        assert runner.invoke(main, ["block", a, "--by", b]).exit_code == 0
        # b blocked by a would close a cycle.
        result = runner.invoke(main, ["block", b, "--by", a])
        assert result.exit_code != 0
        assert "cycle" in result.output.lower()


# ---------------------------------------------------------------------------
# H7: database focus anchored at project root
# ---------------------------------------------------------------------------


def test_focus_anchored_at_project_root():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "proj"
        root.mkdir()
        (root / "project-config.yaml").write_text("repo: proj\n")
        deep = root / "src" / "deep"
        deep.mkdir(parents=True)
        conn = get_connection(Path(tmp) / "test.db")
        init_db(conn)
        create_project(conn, "product", "pd")
        create_task(conn, "pd-1", "Example task", "product")

        old_cwd = os.getcwd()
        try:
            os.chdir(deep)
            set_focus_for_cwd(conn, "pd-1")
            assert not (root / ".claude" / "current-task").exists()

            # Visible from the project root.
            os.chdir(root)
            assert focused_task_id(conn) == "pd-1"
        finally:
            os.chdir(old_cwd)
            conn.close()


# ---------------------------------------------------------------------------
# M8: edit --status validation
# ---------------------------------------------------------------------------


def test_edit_status_rejects_invalid():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}
        task = _mk_task(runner, "Real task")

        result = runner.invoke(main, ["edit", task, "--status", "finished"])
        assert result.exit_code != 0


def test_edit_status_case_insensitive():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}
        task = _mk_task(runner, "Real task")

        result = runner.invoke(main, ["edit", task, "--status", "Done"])
        assert result.exit_code == 0, result.output

        shown = runner.invoke(main, ["show", task, "--json"])
        assert json.loads(shown.output)["status"] == "done"


# ---------------------------------------------------------------------------
# M9: whitespace-only criteria rejected
# ---------------------------------------------------------------------------


def test_add_done_when_whitespace_rejected():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}
        result = runner.invoke(
            main,
            ["add", "Task", "-p", "product", "--prefix", "pd", "--done-when", "   "],
        )
        assert result.exit_code != 0


def test_decompose_define_whitespace_rejected():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}
        task = _mk_task(runner, "Real task")

        result = runner.invoke(main, ["decompose", task, "--define", "   "])
        assert result.exit_code != 0

        # done_when was not set, so phase was not advanced.
        shown = runner.invoke(main, ["show", task, "--json"])
        assert not (json.loads(shown.output).get("done_when") or "").strip()


# ---------------------------------------------------------------------------
# M13: done on a parent with open children warns
# ---------------------------------------------------------------------------


def test_done_parent_with_open_children_warns():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}
        parent = _mk_task(runner, "Parent")
        child = _mk_task(runner, "Child", parent=parent)

        result = runner.invoke(main, ["done", parent])
        assert result.exit_code == 0
        assert "open child" in result.output
        assert child in result.output


def test_done_parent_force_silences_warning():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}
        parent = _mk_task(runner, "Parent")
        _mk_task(runner, "Child", parent=parent)

        result = runner.invoke(main, ["done", parent, "--force"])
        assert result.exit_code == 0
        assert "open child" not in result.output


# ---------------------------------------------------------------------------
# M15: init autofocus does not overwrite an explicit focus
# ---------------------------------------------------------------------------


def test_init_autofocus_preserves_explicit_focus():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {
            "BLOON_DB_PATH": str(Path(tmpdir) / "test.db"),
            "BLOON_CONFIG_PATH": str(Path(tmpdir) / "config.yaml"),
        }
        with runner.isolated_filesystem():
            Path("project-config.yaml").write_text(
                "schema_version: 1\nrepo: product\ntask:\n  autofocus: true\n"
            )
            high = _mk_task(runner, "High priority", priority="1")
            other = _mk_task(runner, "Other task", priority="2")

            # Explicitly focus the lower-priority task.
            assert runner.invoke(main, ["focus", other]).exit_code == 0

            result = runner.invoke(main, ["init", "--json"])
            assert result.exit_code == 0
            data = json.loads(result.output)
            # Autofocus must not clobber the explicit focus with the P1 task.
            assert data["focus"] is None or data["focus"]["task_id"] != high
            status = runner.invoke(main, ["status", "--json"])
            assert status.exit_code == 0
            assert json.loads(status.output)["current_focus"] == other


def _link_env(tmpdir):
    return {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db"), "BLOON_AUTO_SYNC": "0"}


def test_link_blocks_self_rejected():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = _link_env(tmpdir)
        runner.invoke(main, ["add", "A", "-p", "product", "--prefix", "pd"])
        result = runner.invoke(main, ["link", "pd-1", "blocks", "pd-1"])
        assert result.exit_code != 0
        assert "cannot block itself" in result.output


def test_link_blocks_cycle_rejected_direct_and_multi_hop():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = _link_env(tmpdir)
        for title in ("A", "B", "C"):
            runner.invoke(main, ["add", title, "-p", "product", "--prefix", "pd"])
        assert runner.invoke(main, ["link", "pd-1", "blocks", "pd-2"]).exit_code == 0
        assert runner.invoke(main, ["link", "pd-2", "blocks", "pd-3"]).exit_code == 0
        direct = runner.invoke(main, ["link", "pd-2", "blocks", "pd-1"])
        assert direct.exit_code != 0
        assert "cycle" in direct.output.lower()
        multi = runner.invoke(main, ["link", "pd-3", "blocks", "pd-1"])
        assert multi.exit_code != 0
        assert "cycle" in multi.output.lower()
        # Non-cycle links and other link types are unaffected.
        assert runner.invoke(main, ["link", "pd-1", "blocks", "pd-3"]).exit_code == 0
        assert runner.invoke(main, ["link", "pd-3", "relates-to", "pd-1"]).exit_code == 0


def _setup_three(runner):
    for title in ("A", "B", "C"):
        runner.invoke(main, ["add", title, "-p", "product", "--prefix", "pd"])


def test_show_states_close_reason():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = _link_env(tmpdir)
        _setup_three(runner)
        runner.invoke(main, ["done", "pd-1", "--duplicate-of", "pd-3"])
        runner.invoke(main, ["done", "pd-2", "--wontfix"])
        runner.invoke(main, ["done", "pd-3"])
        assert "duplicate of pd-3" in runner.invoke(main, ["show", "pd-1"]).output
        assert "won't fix" in runner.invoke(main, ["show", "pd-2"]).output
        assert "Closed:" not in runner.invoke(main, ["show", "pd-3"]).output


def test_unblock_without_from_lists_blockers_and_all_clears():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = _link_env(tmpdir)
        _setup_three(runner)
        runner.invoke(main, ["link", "pd-1", "blocks", "pd-3"])
        runner.invoke(main, ["block", "pd-3", "--by", "vendor reply"])
        bare = runner.invoke(main, ["unblock", "pd-3"])
        assert bare.exit_code != 0
        assert "pd-1" in bare.output and "vendor reply" in bare.output
        assert "--all" in bare.output
        cleared = runner.invoke(main, ["unblock", "pd-3", "--all"])
        assert cleared.exit_code == 0
        assert "2 blocker" in cleared.output
        assert "no blockers" in runner.invoke(main, ["unblock", "pd-3"]).output
        assert runner.invoke(main, ["unblock", "pd-3", "--all", "--from", "x"]).exit_code != 0


def test_link_warns_when_either_side_done():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = _link_env(tmpdir)
        _setup_three(runner)
        runner.invoke(main, ["done", "pd-1"])
        result = runner.invoke(main, ["link", "pd-1", "blocks", "pd-2"])
        assert result.exit_code == 0
        assert "pd-1 is already done" in result.output
        assert "relates-to" in result.output
        result = runner.invoke(main, ["link", "pd-2", "relates-to", "pd-1"])
        assert "pd-1 is already done" in result.output
        quiet = runner.invoke(main, ["link", "pd-2", "blocks", "pd-3"])
        assert "Warning" not in quiet.output
