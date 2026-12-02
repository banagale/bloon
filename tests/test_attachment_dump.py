"""Tests for ``bloon attachment dump`` and the ``--label`` option on attach.

These tests cover the Batch A deliverables of bl-376:
  - ``bloon attachment add --label <value>`` persists the label and surfaces
    it through ``bloon show <task> --json``.
  - ``bloon attachment dump <task-id>`` emits a deterministic markdown
    document suitable for injection into /execute subagent prompts.

The dump command's behaviors under test:
  empty task, over-budget truncation, binary filtering, primary-label
  ordering, CRLF normalization, attachment-list failure handling,
  substantive-comment filter, and 5-comment cap.
"""

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.cli.attachments import (
    BASELINE_CONTEXT_BUDGET,
    DUMP_DEFAULT_BUDGET,
    DUMP_MAX_COMMENTS,
    DUMP_SUBSTANTIVE_COMMENT_MIN_CHARS,
    ELEVATED_CONTEXT_BUDGET,
)


def _extract_task_id(output: str) -> str:
    """Extract task ID from CLI output emitted by ``bloon add``."""
    for line in output.splitlines():
        if "Created" in line:
            parts = line.split()
            return parts[1].rstrip(":")
    return output.split()[1].rstrip(":")


def _make_task(runner: CliRunner, title: str, *, prefix: str = "dm") -> str:
    """Create a task and return its ID."""
    result = runner.invoke(main, ["add", title, "-p", "dump", "--prefix", prefix])
    assert result.exit_code == 0, result.output
    return _extract_task_id(result.output)


# ---------------------------------------------------------------------------
# --label persistence (bl-385)
# ---------------------------------------------------------------------------


def test_attachment_add_label_persisted_via_show_json():
    """``attachment add --label primary`` round-trips through ``show --json``."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _make_task(runner, "Label persistence test")

        test_file = Path(tmpdir) / "primary.md"
        test_file.write_text("primary briefing content")

        result = runner.invoke(
            main,
            ["attachment", "add", task_id, str(test_file), "--label", "primary"],
        )
        assert result.exit_code == 0, result.output

        result = runner.invoke(main, ["show", task_id, "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert "attachments" in data
        assert len(data["attachments"]) == 1
        assert data["attachments"][0]["label"] == "primary"
        assert data["attachments"][0]["filename"] == "primary.md"


# ---------------------------------------------------------------------------
# attachment dump (bl-387)
# ---------------------------------------------------------------------------


def test_dump_empty_task():
    """Task with no description, no comments, no attachments emits a manifest."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _make_task(runner, "Empty task")

        result = runner.invoke(main, ["attachment", "dump", task_id])
        assert result.exit_code == 0, result.output
        out = result.output

        assert f"## Bloon task context for {task_id}: Empty task" in out
        assert "### Bloon context manifest" in out
        assert "- Description: omitted (empty)" in out
        assert "- Comments: 0 of 0 loaded" in out
        assert "- Attachments: none" in out
        # Ensure no body sections were rendered.
        assert "### Description" not in out
        assert "### Comments" not in out
        assert "### Attachments" not in out


def test_dump_over_budget_truncation():
    """Attachment larger than remaining budget is truncated and annotated."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _make_task(runner, "Truncation test")

        # 2000 bytes of ASCII; budget of 500 will force a truncation.
        big = Path(tmpdir) / "big.md"
        big.write_text("A" * 2000)

        result = runner.invoke(main, ["attachment", "add", task_id, str(big), "--primary"])
        assert result.exit_code == 0, result.output

        result = runner.invoke(main, ["attachment", "dump", task_id, "--budget", "500"])
        assert result.exit_code == 0, result.output
        out = result.output

        assert "(truncated at budget)" in out
        manifest = out.rsplit("### Bloon context manifest", 1)[1]
        assert (
            "- Attachment: big.md, label=primary "
            "(2000 bytes, truncated at budget (500 bytes included))"
        ) in manifest
        # The included body should be smaller than the original 2000 bytes.
        # Isolate the body between the `#### big.md` header and the
        # `(truncated at budget)` marker and count payload bytes.
        body_start = out.index("#### big.md")
        body_start = out.index("\n\n", body_start) + 2
        body_end = out.index("(truncated at budget)", body_start)
        body = out[body_start:body_end]
        # The body is all "A" characters plus surrounding newlines.
        a_count = body.count("A")
        assert a_count < 2000
        assert a_count <= 500


def test_dump_reads_compressed_inline_attachment():
    """Dump should inject decompressed text for zstd-compressed inline blobs."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _make_task(runner, "Compressed dump test")

        payload = "compressed dump context line\n" * 40
        briefing = Path(tmpdir) / "brief.md"
        briefing.write_text(payload)

        result = runner.invoke(main, ["attachment", "add", task_id, str(briefing)])
        assert result.exit_code == 0, result.output

        result = runner.invoke(main, ["attachment", "list", task_id, "--json"])
        assert result.exit_code == 0, result.output
        listed = json.loads(result.output)
        assert listed[0]["compression"] == "zstd"

        result = runner.invoke(main, ["attachment", "dump", task_id])
        assert result.exit_code == 0, result.output
        assert payload.strip() in result.output


def test_dump_binary_filtered():
    """Binary attachments (e.g. PDF, PNG) are excluded from body injection."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _make_task(runner, "Binary filter test")

        pdf = Path(tmpdir) / "brief.pdf"
        # Minimal PDF header bytes; content is not a valid PDF but the mime
        # detection / extension check treats this as binary.
        pdf.write_bytes(b"%PDF-1.4\n%binary-bytes\n")

        result = runner.invoke(
            main,
            ["attachment", "add", task_id, str(pdf), "--type", "application/pdf"],
        )
        assert result.exit_code == 0, result.output

        result = runner.invoke(main, ["attachment", "dump", task_id])
        assert result.exit_code == 0, result.output
        out = result.output

        # Body should NOT appear in an attachments section because no
        # text-like attachment exists.
        assert "### Attachments" not in out
        # Manifest must still mention the skipped PDF with reason.
        assert "brief.pdf" in out
        assert "skipped: binary" in out


def test_dump_primary_label_ordering():
    """A single primary-labeled attachment sorts first; others follow newest-first."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _make_task(runner, "Primary order test")

        # Attach three files. The second one gets label=primary. The third
        # is most recent but should still sort AFTER primary.
        f_old = Path(tmpdir) / "old.md"
        f_old.write_text("older notes")
        f_primary = Path(tmpdir) / "primary.md"
        f_primary.write_text("canonical briefing")
        f_new = Path(tmpdir) / "new.md"
        f_new.write_text("latest jottings")

        assert runner.invoke(main, ["attachment", "add", task_id, str(f_old)]).exit_code == 0
        assert (
            runner.invoke(
                main,
                [
                    "attachment",
                    "add",
                    task_id,
                    str(f_primary),
                    "--label",
                    "primary",
                ],
            ).exit_code
            == 0
        )
        assert runner.invoke(main, ["attachment", "add", task_id, str(f_new)]).exit_code == 0

        result = runner.invoke(main, ["attachment", "dump", task_id])
        assert result.exit_code == 0, result.output
        out = result.output

        # primary.md must appear first in the Attachments section.
        atts_idx = out.index("### Attachments")
        manifest_idx = out.index("### Bloon context manifest")
        atts_section = out[atts_idx:manifest_idx]
        pos_primary = atts_section.index("primary.md")
        pos_new = atts_section.index("new.md")
        pos_old = atts_section.index("old.md")
        assert pos_primary < pos_new
        assert pos_primary < pos_old
        # newest-first for the non-primary remainder: new.md before old.md
        assert pos_new < pos_old


def test_dump_crlf_normalization():
    """CRLF line endings in attachment bodies are converted to LF on injection."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _make_task(runner, "CRLF test")

        crlf_file = Path(tmpdir) / "crlf.md"
        crlf_file.write_bytes(b"line one\r\nline two\r\nline three\r\n")

        result = runner.invoke(main, ["attachment", "add", task_id, str(crlf_file)])
        assert result.exit_code == 0, result.output

        result = runner.invoke(main, ["attachment", "dump", task_id])
        assert result.exit_code == 0, result.output
        out = result.output

        # No raw \r\n sequence should survive in the rendered body.
        assert "\r\n" not in out
        # The normalized lines should be present.
        assert "line one\nline two\nline three" in out


def test_dump_attachment_list_failure():
    """If attachment loading raises, dump continues with description + manifest note."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _make_task(runner, "Attachment failure test")

        # Give the task a description so we can verify it still renders.
        result = runner.invoke(
            main,
            ["edit", task_id, "--description", "This is a durable description."],
        )
        assert result.exit_code == 0, result.output

        with patch(
            "bloon.cli.attachments.get_task_attachments",
            side_effect=RuntimeError("boom"),
        ):
            result = runner.invoke(main, ["attachment", "dump", task_id])

        assert result.exit_code == 0, result.output
        out = result.output

        assert "### Description" in out
        assert "This is a durable description." in out
        assert "### Bloon context manifest" in out
        assert "Attachments: list failed: RuntimeError: boom" in out


def test_dump_attachment_content_read_failure():
    """If one attachment's content read raises, dump still finishes and the
    manifest reports the failure per-attachment instead of aborting the whole
    command. This is what makes ``/execute`` context loading best-effort."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _make_task(runner, "Content read failure test")

        text_file = Path(tmpdir) / "brief.md"
        text_file.write_text("briefing body")

        result = runner.invoke(main, ["attachment", "add", task_id, str(text_file)])
        assert result.exit_code == 0, result.output

        with patch(
            "bloon.cli.attachments.get_attachment_content",
            side_effect=RuntimeError("boom"),
        ):
            result = runner.invoke(main, ["attachment", "dump", task_id])

        assert result.exit_code == 0, result.output
        out = result.output
        assert "### Bloon context manifest" in out
        assert "brief.md" in out
        assert "skipped: content read failed: RuntimeError: boom" in out


def test_dump_attachment_same_timestamp_deterministic():
    """Attachments sharing an ``added_at`` timestamp must render in a stable
    order. The secondary sort key (``hash``) guarantees determinism regardless
    of DB iteration order."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _make_task(runner, "Deterministic ordering test")

        # Two attachments with identical timestamps. Hashes chosen so the
        # hash-descending tiebreaker orders "bravo" before "alpha".
        same_ts = "2026-01-01T00:00:00Z"
        attachments = [
            {
                "hash": "a" * 64,
                "filename": "alpha.md",
                "label": None,
                "size": 5,
                "mime_type": "text/markdown",
                "added_at": same_ts,
            },
            {
                "hash": "b" * 64,
                "filename": "bravo.md",
                "label": None,
                "size": 5,
                "mime_type": "text/markdown",
                "added_at": same_ts,
            },
        ]

        with (
            patch(
                "bloon.cli.attachments.get_task_attachments",
                return_value=attachments,
            ),
            patch(
                "bloon.cli.attachments.get_attachment_content",
                side_effect=lambda _conn, h, _db: b"bravo" if h.startswith("b") else b"alpha",
            ),
        ):
            result = runner.invoke(main, ["attachment", "dump", task_id])

        assert result.exit_code == 0, result.output
        out = result.output
        atts_section = out[out.index("### Attachments") : out.index("### Bloon context manifest")]
        # Hash-desc tiebreaker -> "b..." beats "a..." within the same timestamp.
        assert atts_section.index("bravo.md") < atts_section.index("alpha.md")


def test_dump_comment_substantive_filter():
    """Comments below the substantive threshold are excluded from the dump."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _make_task(runner, "Substantive filter test")

        # 10 comments: 3 substantive (>=100 chars), 7 short.
        long_body = "x" * (DUMP_SUBSTANTIVE_COMMENT_MIN_CHARS + 10)
        for idx in range(10):
            if idx < 3:
                body = long_body
            else:
                body = "short"
            result = runner.invoke(main, ["comment", task_id, body])
            assert result.exit_code == 0, result.output

        result = runner.invoke(main, ["attachment", "dump", task_id])
        assert result.exit_code == 0, result.output
        out = result.output

        # Only the substantive comments should be counted in the dump
        # (3 of 10 total). Short comments are silently filtered.
        assert "Comments: 3 of 10 loaded" in out


def test_dump_comment_newest_first_cap_5():
    """When more than 5 substantive comments exist, the newest 5 are loaded."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _make_task(runner, "Comment cap test")

        # 7 substantive comments; each gets a unique identifier so we can
        # verify newest-first ordering in the rendered body.
        for idx in range(7):
            body = f"comment-{idx} " + ("x" * DUMP_SUBSTANTIVE_COMMENT_MIN_CHARS)
            result = runner.invoke(main, ["comment", task_id, body])
            assert result.exit_code == 0, result.output

        result = runner.invoke(
            main,
            ["attachment", "dump", task_id, "--budget", str(DUMP_DEFAULT_BUDGET)],
        )
        assert result.exit_code == 0, result.output
        out = result.output

        assert f"Comments: {DUMP_MAX_COMMENTS} of 7 loaded" in out

        # The oldest two (comment-0, comment-1) must NOT appear in a loaded
        # Comments body section.
        comments_idx = out.index("### Comments")
        attachments_or_manifest_candidates = [
            out.find("### Attachments", comments_idx),
            out.find("### Bloon context manifest", comments_idx),
        ]
        end_idx = min(i for i in attachments_or_manifest_candidates if i != -1)
        comments_section = out[comments_idx:end_idx]
        assert "comment-0" not in comments_section
        assert "comment-1" not in comments_section
        # The newest five (2..6) should appear.
        for idx in range(2, 7):
            assert f"comment-{idx}" in comments_section

        # Newest-first ordering within the Comments section: comment-6 before
        # comment-2.
        assert comments_section.index("comment-6") < comments_section.index("comment-2")


# ---------------------------------------------------------------------------
# attachment recommend-budget (bl-451 look-ahead policy)
# ---------------------------------------------------------------------------


def test_recommend_budget_no_attachments_returns_baseline() -> None:
    """Fresh task with no attachments returns the baseline budget."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _make_task(runner, "Baseline task")

        result = runner.invoke(main, ["attachment", "recommend-budget", task_id, "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["budget"] == BASELINE_CONTEXT_BUDGET
        assert "baseline" in data["reason"].lower()
        assert data["signals"]["has_single_primary"] is False
        assert data["signals"]["text_attachment_count"] == 0
        assert data["signals"]["config_override"] is None


def test_recommend_budget_single_primary_returns_elevated() -> None:
    """Task with one --label primary attachment elevates to 32KB."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _make_task(runner, "Primary attachment task")

        spec = Path(tmpdir) / "canonical-spec.md"
        spec.write_text("canonical brief content")
        result = runner.invoke(
            main,
            ["attachment", "add", task_id, str(spec), "--label", "primary"],
        )
        assert result.exit_code == 0, result.output

        result = runner.invoke(main, ["attachment", "recommend-budget", task_id, "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["budget"] == ELEVATED_CONTEXT_BUDGET
        assert "primary" in data["reason"].lower()
        assert data["signals"]["has_single_primary"] is True


def test_recommend_budget_multiple_text_attachments_returns_elevated() -> None:
    """Two or more text-like attachments (no primary) elevates to 32KB."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _make_task(runner, "Multi-text task")

        for name, body in [
            ("notes.md", "notes body"),
            ("design.txt", "design body"),
            ("plan.md", "plan body"),
        ]:
            f = Path(tmpdir) / name
            f.write_text(body)
            r = runner.invoke(main, ["attachment", "add", task_id, str(f)])
            assert r.exit_code == 0, r.output

        result = runner.invoke(main, ["attachment", "recommend-budget", task_id, "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["budget"] == ELEVATED_CONTEXT_BUDGET
        assert "multiple text attachments" in data["reason"].lower()
        assert "3" in data["reason"]
        assert data["signals"]["has_single_primary"] is False
        assert data["signals"]["text_attachment_count"] == 3


def test_recommend_budget_single_text_attachment_uses_baseline() -> None:
    """Boundary case: a single non-primary text attachment stays at baseline."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _make_task(runner, "Single text task")

        f = Path(tmpdir) / "lonely.md"
        f.write_text("just one")
        r = runner.invoke(main, ["attachment", "add", task_id, str(f)])
        assert r.exit_code == 0, r.output

        result = runner.invoke(main, ["attachment", "recommend-budget", task_id, "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["budget"] == BASELINE_CONTEXT_BUDGET
        assert "baseline" in data["reason"].lower()
        assert data["signals"]["text_attachment_count"] == 1


def test_recommend_budget_config_override_wins(monkeypatch) -> None:
    """project-config.yaml task.execute.context_budget wins over heuristics."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"

        # Write a project-config.yaml with the override AND attachments that
        # would otherwise trigger elevation. The override must still win.
        config_dir = Path(tmpdir) / "proj"
        config_dir.mkdir()
        config_path = config_dir / "project-config.yaml"
        config_path.write_text(
            "schema_version: 1\nrepo: override-test\ntask:\n  execute:\n    context_budget: 20000\n"
        )
        monkeypatch.chdir(config_dir)

        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _make_task(runner, "Override task")

        # Add a primary attachment that would otherwise elevate to 32KB.
        spec = Path(tmpdir) / "canonical.md"
        spec.write_text("canonical")
        r = runner.invoke(
            main,
            ["attachment", "add", task_id, str(spec), "--label", "primary"],
        )
        assert r.exit_code == 0, r.output

        result = runner.invoke(main, ["attachment", "recommend-budget", task_id, "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["budget"] == 20000
        assert "config override" in data["reason"].lower()
        assert data["signals"]["config_override"] == 20000


def test_recommend_budget_json_output_shape() -> None:
    """JSON output contains the documented top-level and signals keys."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _make_task(runner, "JSON shape task")

        result = runner.invoke(main, ["attachment", "recommend-budget", task_id, "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert set(data.keys()) == {"budget", "reason", "signals"}
        assert isinstance(data["budget"], int)
        assert isinstance(data["reason"], str)
        assert set(data["signals"].keys()) == {
            "has_single_primary",
            "text_attachment_count",
            "config_override",
        }


def test_recommend_budget_text_output() -> None:
    """Text output is a single line: '<budget>  <reason>'."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _make_task(runner, "Text output task")

        result = runner.invoke(main, ["attachment", "recommend-budget", task_id])
        assert result.exit_code == 0, result.output
        line = result.output.strip()
        # First whitespace-separated token must parse as int.
        first, _, reason = line.partition(" ")
        assert int(first) == BASELINE_CONTEXT_BUDGET
        assert reason.strip()  # non-empty reason


def test_recommend_budget_unknown_task_exits_nonzero() -> None:
    """A missing task ID produces a non-zero exit and an error message."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Need to ensure a project exists so the task ID has the right shape;
        # use an obviously-missing ID from a known prefix.
        _make_task(runner, "Seed task")
        result = runner.invoke(main, ["attachment", "recommend-budget", "dm-99999"])
        assert result.exit_code != 0


def test_recommend_budget_attachment_list_failure_exits_nonzero() -> None:
    """Attachment-list failures must surface, not silently return baseline.

    Regression test for iter-01 review feedback: the helper previously
    swallowed exceptions from ``get_task_attachments`` and emitted a
    misleading baseline recommendation, hiding DB/filesystem errors from
    ``/execute`` callers that consume the JSON shape.
    """
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _make_task(runner, "Attachment list failure task")

        with patch(
            "bloon.cli.attachments.get_task_attachments",
            side_effect=RuntimeError("boom"),
        ):
            result = runner.invoke(
                main,
                ["attachment", "recommend-budget", task_id, "--json"],
            )

        assert result.exit_code != 0
        assert "Error recommending budget" in result.output
        assert "RuntimeError" in result.output
        assert "boom" in result.output
        assert "baseline" not in result.output.lower()


@pytest.mark.parametrize(
    "yaml_value",
    [
        "true",
        "false",
        "0",
        "-1",
        '"big"',
    ],
)
def test_recommend_budget_ignores_invalid_config_override(monkeypatch, yaml_value: str) -> None:
    """Non-positive-int ``task.execute.context_budget`` values fall back.

    YAML allows bools, zero, negatives, and strings under the same key.
    ``get_execute_context_budget`` only honors positive ints; everything
    else returns ``None`` and the helper picks the baseline. Regression
    coverage requested in iter-01 review.
    """
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _make_task(runner, "Invalid override task")

        config_dir = Path(tmpdir) / "configdir"
        config_dir.mkdir()
        (config_dir / "project-config.yaml").write_text(
            "schema_version: 1\n"
            "repo: override-test\n"
            "task:\n"
            "  execute:\n"
            f"    context_budget: {yaml_value}\n"
        )
        monkeypatch.chdir(config_dir)

        result = runner.invoke(main, ["attachment", "recommend-budget", task_id, "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["budget"] == BASELINE_CONTEXT_BUDGET
        assert data["signals"]["config_override"] is None


def test_dump_includes_done_when_and_counts_it_in_budget():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}
        result = runner.invoke(
            main,
            [
                "add",
                "Criteria",
                "-p",
                "product",
                "--prefix",
                "dm",
                "--done-when",
                "- first\n- second",
            ],
        )
        assert result.exit_code == 0, result.output
        task_id = _extract_task_id(result.output)
        notes = Path(tmpdir) / "notes.md"
        notes.write_text("Z" * 300)
        runner.invoke(main, ["attachment", "add", task_id, str(notes)])

        out = runner.invoke(main, ["attachment", "dump", task_id, "--budget", "100"]).output
        assert "### Done when" in out
        assert "- first\n- second" in out
        assert "- Done when: included" in out
        # done_when (16 bytes) leaves 84 bytes for the attachment body.
        assert out.count("Z") <= 84
        assert "(truncated at budget)" in out


def test_dump_html_reason_is_not_binary():
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}
        task_id = _make_task(runner, "Html skip")
        page = Path(tmpdir) / "page.html"
        page.write_text("<p>hi</p>")
        runner.invoke(main, ["attachment", "add", task_id, str(page)])

        out = runner.invoke(main, ["attachment", "dump", task_id]).output
        assert "page.html" in out
        assert "skipped: not inlined: unsafe markup" in out
        assert "skipped: binary" not in out


def test_show_refuses_binary_on_tty_unless_forced(monkeypatch):
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        runner.env = {"BLOON_DB_PATH": str(Path(tmpdir) / "test.db")}
        task_id = _make_task(runner, "Binary show")
        blob = Path(tmpdir) / "blob.bin"
        blob.write_bytes(b"\x89PNG\x00\x01\x02")
        result = runner.invoke(main, ["attachment", "add", task_id, str(blob)])
        assert result.exit_code == 0, result.output

        piped = runner.invoke(main, ["attachment", "show", task_id, "blob.bin"])
        assert piped.exit_code == 0, piped.output

        monkeypatch.setattr("bloon.cli.attachments._stdout_is_tty", lambda: True)
        refused = runner.invoke(main, ["attachment", "show", task_id, "blob.bin"])
        assert refused.exit_code == 1
        forced = runner.invoke(main, ["attachment", "show", task_id, "blob.bin", "--force"])
        assert forced.exit_code == 0, forced.output
