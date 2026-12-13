"""Tests for bloon error logging and logs command."""

import json
import tempfile
from pathlib import Path

from click.testing import CliRunner

from bloon.cli import main
from bloon.cli.common import (
    MAX_LOG_ENTRIES,
    clear_log,
    get_log_path,
    log_error,
    read_log_entries,
)


def _make_env(tmpdir: str) -> dict:
    """Create env dict with isolated DB and log paths."""
    return {
        "BLOON_DB_PATH": str(Path(tmpdir) / "test.db"),
        "BLOON_LOG_PATH": str(Path(tmpdir) / "errors.log"),
    }


# =============================================================================
# Unit tests for log_error / read_log_entries / clear_log
# =============================================================================


def test_log_error_writes_entry():
    """Test that log_error writes a JSON Lines entry to the log file."""
    log_error(command="show pd-1", error_message="Task pd-1 not found", exit_code=1)

    lines = get_log_path().read_text().splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["command"] == "show pd-1"
    assert entry["error"] == "Task pd-1 not found"
    assert entry["exit_code"] == 1
    assert "timestamp" in entry


def test_log_error_appends():
    """Test that multiple log_error calls append entries."""
    log_error(command="first", error_message="error 1", exit_code=1)
    log_error(command="second", error_message="error 2", exit_code=2)

    entries = read_log_entries()
    assert [entry["command"] for entry in entries] == ["first", "second"]


def test_log_error_with_extra():
    """Test that extra context is included in log entries."""
    log_error(
        command="add",
        error_message="Project not found",
        exit_code=1,
        extra={"project": "nonexistent"},
    )

    entries = read_log_entries()
    assert len(entries) == 1
    assert entries[0]["extra"] == {"project": "nonexistent"}


def test_read_log_entries_with_limit():
    """Test that read_log_entries respects the limit parameter."""
    for i in range(10):
        log_error(command=f"cmd-{i}", error_message=f"error {i}", exit_code=1)

    assert len(read_log_entries()) == 10
    assert [entry["command"] for entry in read_log_entries(limit=3)] == [
        "cmd-7",
        "cmd-8",
        "cmd-9",
    ]


def test_read_log_entries_empty():
    """Test that read_log_entries returns empty list for a fresh log path."""
    assert read_log_entries() == []


def test_clear_log():
    """Test that clear_log clears the log file."""
    log_error(command="test", error_message="test error", exit_code=1)

    assert read_log_entries()
    assert clear_log() is True
    assert read_log_entries() == []


def test_clear_log_nonexistent():
    """Test that clear_log returns False for a fresh log path."""
    assert clear_log() is False


def test_log_rotation():
    """Test that log file is capped at MAX_LOG_ENTRIES."""
    overflow = 50
    total = MAX_LOG_ENTRIES + overflow
    for i in range(total):
        log_error(command=f"cmd-{i}", error_message=f"error {i}", exit_code=1)

    entries = read_log_entries()
    assert len(entries) == MAX_LOG_ENTRIES
    assert entries[0]["command"] == f"cmd-{overflow}"
    assert entries[-1]["command"] == f"cmd-{total - 1}"


def test_get_log_path_default(monkeypatch):
    """Test that get_log_path returns the default path under the isolated home."""
    monkeypatch.delenv("BLOON_LOG_PATH")
    monkeypatch.delenv("BLOON_DB_PATH")
    assert get_log_path() == Path.home() / ".local/share/bloon/errors.log"


def test_get_log_path_env_override(monkeypatch, tmp_path):
    """Test that BLOON_LOG_PATH overrides the default."""
    log_path = tmp_path / "custom-errors.log"
    monkeypatch.setenv("BLOON_LOG_PATH", str(log_path))
    assert get_log_path() == log_path


# =============================================================================
# CLI tests for 'bloon logs' command
# =============================================================================


def test_logs_command_empty():
    """Test bloon logs with no entries."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        env = _make_env(tmpdir)
        result = runner.invoke(main, ["logs"], env=env)
        assert result.exit_code == 0
        assert "No error log entries" in result.output


def test_logs_command_with_entries():
    """Test bloon logs shows entries in a table."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        env = _make_env(tmpdir)

        # Write some entries directly
        log_path = Path(tmpdir) / "errors.log"
        entries = [
            {
                "timestamp": "2026-02-14T10:00:00",
                "command": "show pd-1",
                "error": "Not found",
                "exit_code": 1,
            },
            {
                "timestamp": "2026-02-14T10:01:00",
                "command": "xyzfoo",
                "error": "No such command",
                "exit_code": 2,
            },
        ]
        with open(log_path, "w") as f:
            for entry in entries:
                f.write(json.dumps(entry) + "\n")

        result = runner.invoke(main, ["logs"], env=env)
        assert result.exit_code == 0
        assert "show pd-1" in result.output
        assert "Not found" in result.output
        assert "xyzfoo" in result.output


def test_logs_command_tail():
    """Test bloon logs --tail N."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        env = _make_env(tmpdir)

        log_path = Path(tmpdir) / "errors.log"
        with open(log_path, "w") as f:
            for i in range(10):
                entry = {
                    "timestamp": f"2026-02-14T10:{i:02d}:00",
                    "command": f"cmd-{i}",
                    "error": f"error-{i}",
                    "exit_code": 1,
                }
                f.write(json.dumps(entry) + "\n")

        result = runner.invoke(main, ["logs", "--tail", "3"], env=env)
        assert result.exit_code == 0
        assert "cmd-7" in result.output
        assert "cmd-8" in result.output
        assert "cmd-9" in result.output
        # Earlier entries should not be shown
        assert "cmd-0" not in result.output


def test_logs_command_json():
    """Test bloon logs --json output."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        env = _make_env(tmpdir)

        log_path = Path(tmpdir) / "errors.log"
        entry = {
            "timestamp": "2026-02-14T10:00:00",
            "command": "test",
            "error": "test error",
            "exit_code": 1,
        }
        with open(log_path, "w") as f:
            f.write(json.dumps(entry) + "\n")

        result = runner.invoke(main, ["logs", "--json"], env=env)
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["command"] == "test"


def test_logs_command_clear():
    """Test bloon logs --clear."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        env = _make_env(tmpdir)

        # Create a log file with an entry
        log_path = Path(tmpdir) / "errors.log"
        entry = {
            "timestamp": "2026-02-14T10:00:00",
            "command": "test",
            "error": "test error",
            "exit_code": 1,
        }
        with open(log_path, "w") as f:
            f.write(json.dumps(entry) + "\n")

        result = runner.invoke(main, ["logs", "--clear"], env=env)
        assert result.exit_code == 0
        assert "cleared" in result.output.lower()

        # Verify file is now empty
        assert log_path.read_text().strip() == ""


def test_logs_command_clear_json():
    """Test bloon logs --clear --json."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        env = _make_env(tmpdir)

        log_path = Path(tmpdir) / "errors.log"
        log_path.write_text('{"test": true}\n')

        result = runner.invoke(main, ["logs", "--clear", "--json"], env=env)
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["cleared"] is True


def test_logs_command_path():
    """Test bloon logs --path."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        env = _make_env(tmpdir)

        result = runner.invoke(main, ["logs", "--path"], env=env)
        assert result.exit_code == 0
        assert "errors.log" in result.output


def test_logs_command_path_json():
    """Test bloon logs --path --json."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        env = _make_env(tmpdir)

        result = runner.invoke(main, ["logs", "--path", "--json"], env=env)
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert "path" in data
        assert "errors.log" in data["path"]


def test_error_logging_on_unknown_command():
    """Test that unknown commands are automatically logged."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        env = _make_env(tmpdir)

        # Trigger an error
        result = runner.invoke(main, ["xyznotacommand"], env=env)
        assert result.exit_code != 0

        # Check that it was logged
        result = runner.invoke(main, ["logs", "--json"], env=env)
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert len(data) >= 1
        # The error message should mention the unknown command
        found = any(
            "xyznotacommand" in e.get("error", "") or "xyznotacommand" in e.get("command", "")
            for e in data
        )
        assert found, f"Expected 'xyznotacommand' in log entries, got: {data}"


def test_error_logging_on_task_not_found():
    """Test that task-not-found errors are logged (sys.exit(1) path)."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        env = _make_env(tmpdir)

        # Trigger a task-not-found error
        result = runner.invoke(main, ["show", "nonexist-99"], env=env)
        assert result.exit_code != 0

        # Check that it was logged - the error may capture the command
        # via context args or sys.argv depending on test context
        result = runner.invoke(main, ["logs", "--json"], env=env)
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert len(data) >= 1
        # At minimum, the exit code should indicate an error
        found = any(e.get("exit_code", 0) != 0 for e in data)
        assert found, f"Expected non-zero exit_code in log entries, got: {data}"
