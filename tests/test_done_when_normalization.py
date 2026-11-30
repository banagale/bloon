"""Tests for ``normalize_done_when`` and the bullet-validation path in
``bloon edit --done-when``.

The normalization function defends every done_when intake path against
YAML frontmatter contamination from ``bloon-frontmatter-inject.sh``.
See docs/specs/done-when-normalization.md (and the example briefing at
/tmp/example-briefing.md) for the behavior contract.

Evidence cases E1/E2/E3 model prior failures where the hook's frontmatter
flowed through ``bloon edit --done-when`` into ``bloon decompose`` and
produced garbage subtasks.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.cli.tasks import normalize_done_when

# ---------------------------------------------------------------------------
# Evidence-based fixtures
# ---------------------------------------------------------------------------

# E1: frontmatter with an agent id.
E1_BODY = (
    "- Research drafted\n- Impl-agent dispatched\n- Tests green\n- review-prep run\n- PR opened\n"
)
E1_INPUT = (
    "---\n"
    "session_id: 11111111-1111-1111-1111-111111111111\n"
    "agent_id: main\n"
    "date: 2026-01-01\n"
    "task_id: pd-1\n"
    "---\n"
    "\n" + E1_BODY
)

# E2: frontmatter without an agent id.
E2_BODY = "- Lint fix merged\n- Docs updated\n"
E2_INPUT = (
    "---\n"
    "session_id: 22222222-2222-2222-2222-222222222222\n"
    "date: 2026-01-02\n"
    "task_id: pd-2\n"
    "---\n" + E2_BODY
)

# E3: long body (>20 bullets) to
# confirm we never touch the body even when it's large.
E3_BODY_LINES = [f"- Criterion {i}" for i in range(1, 29)]
E3_BODY = "\n".join(E3_BODY_LINES) + "\n"
E3_INPUT = (
    "---\n"
    "session_id: 33333333-3333-3333-3333-333333333333\n"
    "date: 2026-01-03\n"
    "task_id: pd-3\n"
    "---\n"
    "\n" + E3_BODY
)


# ---------------------------------------------------------------------------
# normalize_done_when — pure unit tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "label,raw,expected",
    [
        ("example_case_1", E1_INPUT, E1_BODY),
        ("example_case_2", E2_INPUT, E2_BODY),
        ("example_case_3", E3_INPUT, E3_BODY),
    ],
)
def test_strips_hook_frontmatter_from_documented_failure_cases(label, raw, expected):
    """Documented failure shapes are normalized cleanly."""
    assert normalize_done_when(raw) == expected


def test_idempotent_on_clean_bullet_input():
    """Normalization is a no-op when there's no frontmatter."""
    clean = "- Tests pass\n- Docs updated\n"
    assert normalize_done_when(clean) == clean
    # And idempotent across multiple passes.
    assert normalize_done_when(normalize_done_when(clean)) == clean


def test_crlf_normalizes_before_stripping():
    """Windows-style line endings don't prevent frontmatter stripping."""
    raw = "---\r\nsession_id: s\r\ndate: 2026-04-21\r\n---\r\n\r\n- Bullet one\r\n- Bullet two\r\n"
    expected = "- Bullet one\n- Bullet two\n"
    assert normalize_done_when(raw) == expected


def test_cr_only_normalizes_before_stripping():
    """Old Mac-style (bare CR) line endings also normalize."""
    raw = "---\rsession_id: s\rdate: 2026-04-21\r---\r- Bullet\r"
    # Each CR normalizes to LF; the trailing CR becomes a trailing LF
    # which we preserve in the body.
    expected = "- Bullet\n"
    assert normalize_done_when(raw) == expected


def test_trailing_newlines_preserved_in_body():
    """The body's trailing newlines survive stripping."""
    raw = "---\nsession_id: s\n---\n- Item\n\n\n"
    assert normalize_done_when(raw) == "- Item\n\n\n"


def test_blank_line_between_frontmatter_and_body():
    """A blank line after the closing '---' is dropped, not kept as gap."""
    raw = "---\nsession_id: s\n---\n\n- Item\n"
    assert normalize_done_when(raw) == "- Item\n"


def test_no_blank_line_between_frontmatter_and_body():
    """Body starting immediately after '---' also works."""
    raw = "---\nsession_id: s\n---\n- Item\n"
    assert normalize_done_when(raw) == "- Item\n"


def test_body_starting_with_horizontal_rule_is_preserved():
    """A leading '---' that IS frontmatter around a body starting with
    another '---' horizontal rule: only the first block is stripped."""
    raw = (
        "---\n"
        "session_id: s\n"
        "---\n"
        "---\n"  # horizontal rule in body
        "- Item\n"
    )
    # After strip we preserve the body verbatim (incl. the horizontal rule).
    assert normalize_done_when(raw) == "---\n- Item\n"


def test_body_leading_dashes_without_frontmatter_untouched():
    """Text that starts with '---' but isn't a valid frontmatter block
    (no closing delimiter) is returned unchanged."""
    raw = "--- not frontmatter, just dashes\n- Item\n"
    assert normalize_done_when(raw) == raw


def test_empty_yaml_block_returned_unchanged():
    """``---\\n---`` with no content between delimiters is malformed
    frontmatter; leave it alone rather than silently eating the dashes."""
    raw = "---\n---\n- Item\n"
    assert normalize_done_when(raw) == raw


def test_malformed_yaml_returned_unchanged():
    """Invalid YAML inside the delimiters is treated as 'not our hook's
    output'; we don't strip and we don't raise."""
    raw = "---\nthis is: not: valid: yaml: [unbalanced\n---\n- Item\n"
    assert normalize_done_when(raw) == raw


def test_non_hook_keys_not_stripped_in_strict_mode():
    """Default (strict) mode only strips frontmatter whose keys are a
    subset of the hook-known set. Arbitrary YAML is preserved."""
    raw = "---\ntitle: My Notes\nauthor: Alice\n---\n- Item\n"
    assert normalize_done_when(raw) == raw


def test_non_hook_keys_stripped_when_broad_true():
    """``broad=True`` opts in to stripping any leading YAML block that
    parses validly within the size cap, regardless of keys."""
    raw = "---\ntitle: My Notes\nauthor: Alice\n---\n- Item\n"
    assert normalize_done_when(raw, broad=True) == "- Item\n"


def test_mixed_keys_stripped_in_strict_mode():
    """Hook output may include additional keys in future versions;
    so long as at least one recognized key is present, strip it."""
    raw = "---\nsession_id: s\nfuture_field: whatever\n---\n- Item\n"
    assert normalize_done_when(raw) == "- Item\n"


def test_oversize_block_not_stripped():
    """Blocks larger than the 4KB cap are treated as intentional content
    (e.g. a large code block delimited with '---') and left alone."""
    # Build a block well over 4KB.
    filler = "x" * 5000
    raw = f"---\nsession_id: s\nnotes: |\n  {filler}\n---\n- Item\n"
    # The block content is >4KB so we don't strip.
    assert normalize_done_when(raw) == raw


def test_yaml_mapping_required_for_strict_strip():
    """A YAML list inside '---' delimiters is valid YAML but not a
    mapping; strict mode leaves it alone."""
    raw = "---\n- one\n- two\n---\n- Item\n"
    assert normalize_done_when(raw) == raw


def test_empty_string_passthrough():
    """Empty input is returned as-is (no IndexError, no crash)."""
    assert normalize_done_when("") == ""


def test_none_body_after_strip_returns_empty():
    """Pure frontmatter with no body after it normalizes to empty."""
    raw = "---\nsession_id: s\n---\n"
    assert normalize_done_when(raw) == ""


def test_frontmatter_with_trailing_blank_lines_only():
    """Pure frontmatter followed only by blank lines normalizes to empty."""
    raw = "---\nsession_id: s\n---\n\n\n\n"
    assert normalize_done_when(raw) == ""


# ---------------------------------------------------------------------------
# bloon edit --done-when — end-to-end validation tests
# ---------------------------------------------------------------------------


def _extract_task_id(output: str) -> str:
    for line in output.splitlines():
        if "Created" in line:
            parts = line.split()
            return parts[1].rstrip(":")
    return output.split()[1].rstrip(":")


def _setup_project_with_task() -> tuple[CliRunner, Path, str]:
    """Return a runner, tmpdir path, and the created task id.

    Callers must keep the TemporaryDirectory alive themselves.
    """
    raise NotImplementedError  # see _with_project


def _invoke(runner: CliRunner, *args: str):
    return runner.invoke(main, list(args))


def test_edit_rejects_prose_done_when_with_precise_error():
    """bl-395: prose input after normalization has no bullets; reject."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert _invoke(runner, "project", "add", "proj", "--prefix", "pr").exit_code == 0
        # Seed a task with a legitimate bullet-formatted done_when so the
        # test can later confirm the failed edit did NOT overwrite the DB.
        assert (
            _invoke(
                runner,
                "add",
                "Task",
                "-p",
                "proj",
                "--done-when",
                "- Seeded bullet\n",
            ).exit_code
            == 0
        )

        result = _invoke(
            runner,
            "edit",
            "pr-1",
            "--done-when",
            "This is a single prose sentence describing work.",
        )
        assert result.exit_code != 0, (
            f"Non-bullet done_when must be rejected at edit time. Output: {result.output!r}"
        )
        assert "bullet-formatted" in result.output
        assert "- <criterion>" in result.output
        assert "1. <criterion>" in result.output

        # And the stored done_when is unchanged.
        show = _invoke(runner, "show", "pr-1", "--json")
        assert show.exit_code == 0
        import json as _json

        stored = _json.loads(show.output)
        assert stored["done_when"] == "- Seeded bullet\n"


def test_edit_rejects_multiline_prose_done_when():
    """Multi-line prose still has no bullet prefix → reject."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert _invoke(runner, "project", "add", "proj", "--prefix", "pr").exit_code == 0
        assert (
            _invoke(
                runner,
                "add",
                "Task",
                "-p",
                "proj",
                "--done-when",
                "- Seeded bullet\n",
            ).exit_code
            == 0
        )

        prose = (
            "All tests classified. Adapter void serialization bug fixed. External review completed."
        )
        result = _invoke(runner, "edit", "pr-1", "--done-when", prose)
        assert result.exit_code != 0
        assert "bullet-formatted" in result.output


def test_edit_accepts_bullet_done_when():
    """Bullet input passes validation and is stored."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert _invoke(runner, "project", "add", "proj", "--prefix", "pr").exit_code == 0
        assert (
            _invoke(
                runner,
                "add",
                "Task",
                "-p",
                "proj",
                "--done-when",
                "- old\n",
            ).exit_code
            == 0
        )

        assert (
            _invoke(
                runner,
                "edit",
                "pr-1",
                "--done-when",
                "- Tests pass\n- Docs updated\n",
            ).exit_code
            == 0
        )

        show = _invoke(runner, "show", "pr-1", "--json")
        import json as _json

        stored = _json.loads(show.output)
        assert "- Tests pass" in stored["done_when"]
        assert "- Docs updated" in stored["done_when"]


def test_edit_accepts_numbered_done_when():
    """Numbered items (1. and 1)) are accepted."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert _invoke(runner, "project", "add", "proj", "--prefix", "pr").exit_code == 0
        assert (
            _invoke(
                runner,
                "add",
                "Task",
                "-p",
                "proj",
                "--done-when",
                "- x\n",
            ).exit_code
            == 0
        )

        assert (
            _invoke(
                runner,
                "edit",
                "pr-1",
                "--done-when",
                "1. First step\n2) Second step\n",
            ).exit_code
            == 0
        )


def test_edit_accepts_checkbox_bullets():
    """Checkbox bullets (- [ ], - [x]) are a bullet variant and accepted."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert _invoke(runner, "project", "add", "proj", "--prefix", "pr").exit_code == 0
        assert (
            _invoke(
                runner,
                "add",
                "Task",
                "-p",
                "proj",
                "--done-when",
                "- x\n",
            ).exit_code
            == 0
        )

        assert (
            _invoke(
                runner,
                "edit",
                "pr-1",
                "--done-when",
                "- [ ] Do a thing\n- [x] Did another thing\n",
            ).exit_code
            == 0
        )


def test_edit_strips_hook_frontmatter_at_save_time():
    """bl-392: frontmatter prepended by the hook is stripped before save."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert _invoke(runner, "project", "add", "proj", "--prefix", "pr").exit_code == 0
        assert (
            _invoke(
                runner,
                "add",
                "Task",
                "-p",
                "proj",
                "--done-when",
                "- x\n",
            ).exit_code
            == 0
        )

        contaminated = E1_INPUT
        result = _invoke(runner, "edit", "pr-1", "--done-when", contaminated)
        assert result.exit_code == 0, result.output

        show = _invoke(runner, "show", "pr-1", "--json")
        import json as _json

        stored = _json.loads(show.output)
        done_when = stored["done_when"]
        assert "---" not in done_when
        assert "session_id" not in done_when
        assert "- Research drafted" in done_when
        assert "- PR opened" in done_when


def test_edit_rejects_pure_frontmatter_input_as_nonbullet_if_body_present():
    """Defence in depth: if somehow a body with no bullets arrives after
    normalization, reject (instead of silently storing garbage)."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert _invoke(runner, "project", "add", "proj", "--prefix", "pr").exit_code == 0
        assert (
            _invoke(
                runner,
                "add",
                "Task",
                "-p",
                "proj",
                "--done-when",
                "- x\n",
            ).exit_code
            == 0
        )

        contaminated_prose = (
            "---\nsession_id: s\ndate: 2026-04-21\n---\n\nThis is some prose, not bullets.\n"
        )
        result = _invoke(
            runner,
            "edit",
            "pr-1",
            "--done-when",
            contaminated_prose,
        )
        assert result.exit_code != 0
        assert "bullet-formatted" in result.output


# ---------------------------------------------------------------------------
# bloon decompose — defensive normalization
# ---------------------------------------------------------------------------


def test_decompose_strips_stored_hook_frontmatter():
    """bl-393: decompose defensively strips historical contamination from
    the stored done_when (values written before edit-time normalization)."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        assert _invoke(runner, "project", "add", "proj", "--prefix", "pr").exit_code == 0
        assert (
            _invoke(
                runner,
                "add",
                "Task",
                "-p",
                "proj",
                "--done-when",
                "- placeholder\n",
            ).exit_code
            == 0
        )

        # Simulate a historical DB row: write the contaminated value
        # directly via the DB helper, bypassing the edit-time check.
        from bloon.db import get_connection, update_task

        conn = get_connection(str(db_path))
        update_task(conn, "pr-1", done_when=E1_INPUT)
        conn.close()

        result = _invoke(runner, "decompose", "pr-1", "--per-item", "--json")
        assert result.exit_code == 0, result.output
        import json as _json

        data = _json.loads(result.output)
        titles = [item["title"] for item in data["items"]]
        # None of the garbage subtasks from the contaminated value.
        assert "---" not in titles
        assert not any(t.startswith("session_id") for t in titles)
        assert not any("agent_id" in t for t in titles)
        # All five legitimate bullets present.
        assert "Research drafted" in titles
        assert "PR opened" in titles
        assert len(titles) == 5
