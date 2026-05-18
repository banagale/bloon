"""Tests for bl-450: search forgiveness for option-looking queries.

The `search` command auto-reinterprets unknown option-looking tokens as query
text via Click's `ignore_unknown_options=True` plus a variadic UNPROCESSED
positional argument. These tests pin the behavior in both directions:

1. Unknown option-looking queries no longer trigger Click's "No such option"
   error; they are searched for as literal text.
2. Known options (like --json, --limit) continue to be parsed as options, not
   swallowed into the query string.
"""

import json
import tempfile
from pathlib import Path

from click.testing import CliRunner, Result

from bloon.cli import main


def _add_task(
    runner: CliRunner,
    title: str,
    project: str = "testproj",
    prefix: str | None = None,
) -> Result:
    args = ["add", title, "-p", project]
    if prefix is not None:
        args += ["--prefix", prefix]
    result = runner.invoke(main, args)
    assert result.exit_code == 0, result.output
    return result


def test_search_literal_known_option_requires_separator() -> None:
    """Known option names remain options unless passed after ``--``.

    Quoted vs unquoted is indistinguishable to ``CliRunner`` (it takes
    pre-parsed argv), so the only way to actually search for the literal
    text of a *known* option is the canonical Click-safe ``--`` form.
    This pins that contract.
    """
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        _add_task(runner, "Document --json behavior", prefix="te")
        _add_task(runner, "Unrelated task")

        result = runner.invoke(
            main, ["search", "-p", "testproj", "--json", "--", "--json"]
        )
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        titles = [t["title"] for t in data]
        assert "Document --json behavior" in titles
        assert "Unrelated task" not in titles


def test_search_bare_option_looking_query() -> None:
    """An unknown option-looking token is treated as query text."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        _add_task(runner, "Add --primary support", prefix="te")
        _add_task(runner, "Something else")

        result = runner.invoke(
            main, ["search", "--primary", "-p", "testproj", "--json"]
        )
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        titles = [t["title"] for t in data]
        assert "Add --primary support" in titles
        assert "Something else" not in titles


def test_search_multiple_option_looking_terms() -> None:
    """Multiple option-looking tokens coalesce into a single space-joined phrase."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        _add_task(runner, "Doc covers --primary --label combo", prefix="te")
        _add_task(runner, "Only --primary mentioned here")

        result = runner.invoke(
            main, ["search", "--primary", "--label", "-p", "testproj", "--json"]
        )
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        titles = [t["title"] for t in data]
        # The combined phrase "--primary --label" matches the first task only.
        assert "Doc covers --primary --label combo" in titles
        assert "Only --primary mentioned here" not in titles


def test_search_double_dash_separator_still_works() -> None:
    """Canonical form `bloon search -p X --json -- "--primary"` still works."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        _add_task(runner, "Refers to --primary somewhere", prefix="te")
        _add_task(runner, "No match here")

        result = runner.invoke(
            main, ["search", "-p", "testproj", "--json", "--", "--primary"]
        )
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        titles = [t["title"] for t in data]
        assert "Refers to --primary somewhere" in titles
        assert "No match here" not in titles


def test_search_normal_query_unchanged() -> None:
    """A plain-text query like 'auth' still works as before."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        _add_task(runner, "Fix auth bug", prefix="te")
        _add_task(runner, "Unrelated work")

        result = runner.invoke(main, ["search", "auth", "-p", "testproj", "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        titles = [t["title"] for t in data]
        assert "Fix auth bug" in titles
        assert "Unrelated work" not in titles


def test_search_known_options_still_parsed() -> None:
    """`--json` and `--limit 5` must still be parsed as options, not query text.

    This is the load-bearing assertion that we didn't break valid option parsing.
    """
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create multiple matching tasks to exercise --limit.
        _add_task(runner, "auth task one", prefix="te")
        _add_task(runner, "auth task two")
        _add_task(runner, "auth task three")
        _add_task(runner, "auth task four")

        result = runner.invoke(
            main, ["search", "auth", "-p", "testproj", "--json", "--limit", "2"]
        )
        assert result.exit_code == 0, result.output
        # Output must be parseable JSON (proves --json was consumed as option,
        # not appended to query).
        data = json.loads(result.output)
        # --limit 2 must have been applied (proves --limit consumed numeric arg).
        assert isinstance(data, list)
        assert len(data) == 2
        # Every result still matches the actual query 'auth'.
        for task in data:
            assert "auth" in task["title"].lower()


def test_search_empty_query_still_lists_with_filters() -> None:
    """`--has-attachments` with no QUERY still works (no regression)."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        _add_task(runner, "Task without attachments", prefix="te")

        result = runner.invoke(
            main, ["search", "-p", "testproj", "--has-attachments"]
        )
        # No attachments exist; command should succeed and report nothing found.
        assert result.exit_code == 0, result.output
        assert "No tasks matching" in result.output or "tasks with attachments" in result.output
