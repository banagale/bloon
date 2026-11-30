"""Citations provide enough context to identify tasks in human-facing text."""

import json

from click.testing import CliRunner

from bloon.cli import main
from bloon.db import get_connection, update_task


def test_label_batch_alias_and_missing_task(tmp_path):
    runner = CliRunner(env={"BLOON_DB_PATH": str(tmp_path / "test.db"), "BLOON_AUTO_SYNC": "0"})
    result = runner.invoke(main, ["add", "First topic", "-p", "source", "--prefix", "sr"])
    assert result.exit_code == 0
    title = "Second topic with " + "a long description " * 8 + "distinct ending"
    assert runner.invoke(main, ["add", title, "-p", "source"]).exit_code == 0
    assert runner.invoke(main, ["project", "add", "target", "--prefix", "tg"]).exit_code == 0
    assert runner.invoke(main, ["move", "sr-1", "target"]).exit_code == 0

    result = runner.invoke(main, ["label", "SR-1", "sr-2"])
    assert result.exit_code == 0
    assert result.stdout.splitlines() == ["tg-1 (First topic)", f"sr-2 ({title})"]
    assert "sr-1 redirected to tg-1 (moved)" in result.stderr
    result = runner.invoke(main, ["label", "sr-1", "sr-2", "--json"])
    assert json.loads(result.stdout) == [
        {"id": "tg-1", "title": "First topic"},
        {"id": "sr-2", "title": title},
    ]
    result = runner.invoke(main, ["label", "sr-2", "sr-999", "--json"])
    assert result.exit_code != 0
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"] == "Task sr-999 not found"


def test_related_task_titles_are_visible(tmp_path):
    runner = CliRunner(env={"BLOON_DB_PATH": str(tmp_path / "test.db"), "BLOON_AUTO_SYNC": "0"})
    result = runner.invoke(main, ["add", "Parent topic", "-p", "product", "--prefix", "pd"])
    assert result.exit_code == 0
    result = runner.invoke(main, ["add", "Child topic", "-p", "product", "--parent", "pd-1"])
    assert result.exit_code == 0
    assert runner.invoke(main, ["add", "Blocker topic", "-p", "product"]).exit_code == 0
    assert runner.invoke(main, ["link", "pd-3", "blocks", "pd-2"]).exit_code == 0
    conn = get_connection(tmp_path / "test.db")
    update_task(conn, "pd-2", blocked_by="pd-3, external dependency")
    conn.close()

    result = runner.invoke(main, ["show", "pd-2"])
    assert result.exit_code == 0
    assert "pd-1 (Parent topic)" in result.output
    assert "pd-3 (Blocker topic)" in result.output
    result = runner.invoke(main, ["context", "pd-2", "--markdown"])
    assert "**Parent:** pd-1 (Parent topic)" in result.output
    assert "**Blocked by:** pd-3 (Blocker topic), external dependency" in result.output
