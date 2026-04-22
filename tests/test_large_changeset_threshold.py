"""Tests for the large-changeset review threshold used by `/execute`.

Covers pd-465: project-config.yaml `task.review.large_changeset_threshold_lines`
controls whether /execute runs a second fresh-conversation /review-prep +
/review-loop pass after round 1 ships. Default 1500; 0 disables; negative or
malformed values fall back to the default.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
import yaml

from bloon.config import (
    DEFAULT_LARGE_CHANGESET_THRESHOLD_LINES,
    get_large_changeset_threshold,
    should_run_second_review_pass,
)


def _write_project_config(tmpdir: Path, payload: dict) -> Path:
    config_path = tmpdir / "project-config.yaml"
    config_path.write_text(yaml.safe_dump(payload))
    return config_path


class TestGetLargeChangesetThreshold:
    """Unit tests for config.get_large_changeset_threshold() resolution."""

    def test_no_config_returns_default(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            result = get_large_changeset_threshold(Path(tmpdir))
        assert result == DEFAULT_LARGE_CHANGESET_THRESHOLD_LINES
        assert result == 1500

    def test_config_without_review_key_returns_default(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_project_config(Path(tmpdir), {"repo": "x"})
            result = get_large_changeset_threshold(Path(tmpdir))
        assert result == 1500

    def test_config_with_task_but_no_review_returns_default(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_project_config(
                Path(tmpdir),
                {"task": {"decompose": {"closing_subtasks": []}}},
            )
            result = get_large_changeset_threshold(Path(tmpdir))
        assert result == 1500

    def test_explicit_value_wins(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_project_config(
                Path(tmpdir),
                {"task": {"review": {"large_changeset_threshold_lines": 100}}},
            )
            result = get_large_changeset_threshold(Path(tmpdir))
        assert result == 100

    def test_zero_is_preserved_as_opt_out(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_project_config(
                Path(tmpdir),
                {"task": {"review": {"large_changeset_threshold_lines": 0}}},
            )
            result = get_large_changeset_threshold(Path(tmpdir))
        assert result == 0

    def test_negative_value_falls_back_to_default(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_project_config(
                Path(tmpdir),
                {"task": {"review": {"large_changeset_threshold_lines": -10}}},
            )
            result = get_large_changeset_threshold(Path(tmpdir))
        assert result == 1500

    def test_non_integer_value_falls_back_to_default(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_project_config(
                Path(tmpdir),
                {"task": {"review": {"large_changeset_threshold_lines": "lots"}}},
            )
            result = get_large_changeset_threshold(Path(tmpdir))
        assert result == 1500

    def test_boolean_value_falls_back_to_default(self):
        """YAML 'yes'/'no' parse as bools; reject them to avoid silent 0/1."""
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_project_config(
                Path(tmpdir),
                {"task": {"review": {"large_changeset_threshold_lines": True}}},
            )
            result = get_large_changeset_threshold(Path(tmpdir))
        assert result == 1500

    def test_review_section_is_not_a_mapping(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_project_config(
                Path(tmpdir),
                {"task": {"review": "some string"}},
            )
            result = get_large_changeset_threshold(Path(tmpdir))
        assert result == 1500

    def test_malformed_yaml_falls_back_to_default(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "project-config.yaml"
            config_path.write_text("task: review: [this: is: bad")
            result = get_large_changeset_threshold(Path(tmpdir))
        assert result == 1500


class TestShouldRunSecondReviewPass:
    """Unit tests for the boundary decision used by /execute Step 3c-review."""

    @pytest.mark.parametrize(
        "threshold,changeset_lines,expected",
        [
            # Core 1499/1500/1501 boundary at the default threshold.
            (1500, 1499, False),
            (1500, 1500, False),
            (1500, 1501, True),
            # Zero-threshold opt-out: never fires regardless of size.
            (0, 0, False),
            (0, 500, False),
            (0, 5000, False),
            (0, 10_000_000, False),
            # Config override fires earlier at a custom threshold.
            (100, 99, False),
            (100, 100, False),
            (100, 101, True),
            (100, 5000, True),
            # Negative thresholds are an invalid state (library normalizes
            # to default before calling), but defensively also return False.
            (-1, 9999, False),
        ],
    )
    def test_decision_matrix(self, threshold, changeset_lines, expected):
        assert (
            should_run_second_review_pass(threshold, changeset_lines)
            is expected
        )

    def test_opt_out_dominates_large_changeset(self):
        """Threshold=0 means no round 2 even for a multi-thousand-line diff."""
        assert should_run_second_review_pass(0, 50_000) is False

    def test_default_threshold_catches_proj_3543_motivating_size(self):
        """The ~1700-line PROJ-9016 changeset must trigger round 2 by default."""
        assert should_run_second_review_pass(
            DEFAULT_LARGE_CHANGESET_THRESHOLD_LINES, 1700
        ) is True
