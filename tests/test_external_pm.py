"""Tests for external PM adapter."""

import tempfile
from pathlib import Path
from unittest.mock import patch

from bloon.external_pm import (
    STALE_CHECK_BUDGET_SECONDS,
    STALE_CHECK_CAP,
    STALE_STATUS_TIMEOUT_SECONDS,
    ExternalIssue,
    ExternalPMConfig,
    FetchResult,
    find_shadow_for_external_id,
    find_stale_shadows,
    get_external_pm_config,
    get_unshadowed_issues,
    normalize_status,
)


class TestNormalizeStatus:
    """Tests for status normalization."""

    def test_linear_todo_statuses(self):
        assert normalize_status("Backlog", "linear") == "todo"
        assert normalize_status("Todo", "linear") == "todo"
        assert normalize_status("Triage", "linear") == "todo"

    def test_linear_in_progress_statuses(self):
        assert normalize_status("In Progress", "linear") == "in_progress"
        assert normalize_status("In Review", "linear") == "in_progress"
        assert normalize_status("In QA", "linear") == "in_progress"
        assert normalize_status("Ready for QA", "linear") == "in_progress"

    def test_linear_done_statuses(self):
        assert normalize_status("Done", "linear") == "done"
        assert normalize_status("Released", "linear") == "done"
        assert normalize_status("Canceled", "linear") == "done"
        assert normalize_status("Cancelled", "linear") == "done"
        assert normalize_status("Duplicate", "linear") == "done"

    def test_github_statuses(self):
        assert normalize_status("open", "github") == "todo"
        assert normalize_status("closed", "github") == "done"

    def test_fallback_detection(self):
        assert normalize_status("work in progress", "unknown") == "in_progress"
        assert normalize_status("completed", "unknown") == "done"
        assert normalize_status("pending", "unknown") == "todo"


class TestGetExternalPMConfig:
    """Tests for config extraction."""

    def test_no_external_config(self):
        settings = {"task": {"type": "bloon"}}
        assert get_external_pm_config(settings) is None

    def test_empty_external_config(self):
        settings = {"task": {"external": {}}}
        assert get_external_pm_config(settings) is None

    def test_linear_config(self):
        settings = {
            "task": {
                "external": {
                    "linear": {
                        "team": "PROJ",
                        "skill": "linear-integration",
                        "user_id": "123-456",
                    }
                }
            }
        }
        config = get_external_pm_config(settings)
        assert config is not None
        assert config.pm_type == "linear"
        assert config.team == "PROJ"
        assert config.skill == "linear-integration"
        assert config.user_id == "123-456"

    def test_github_config(self):
        settings = {
            "task": {
                "external": {
                    "github": {
                        "repo": "owner/repo",
                        "skill": "github-issues",
                    }
                }
            }
        }
        config = get_external_pm_config(settings)
        assert config is not None
        assert config.pm_type == "github"
        assert config.repo == "owner/repo"


class TestFindShadowForExternalId:
    """Tests for shadow lookup."""

    def test_find_existing_shadow(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            import os

            os.environ["BLOON_DB_PATH"] = str(Path(tmpdir) / "test.db")

            from bloon.cli.common import get_db
            from bloon.db import add_ref, create_task, init_db

            conn = get_db()
            init_db(conn)

            # Register project
            conn.execute(
                "INSERT INTO projects (name, prefix, next_seq) VALUES (?, ?, ?)", ("test", "te", 2)
            )

            # Create task with linear ref
            create_task(conn, id="te-1", title="Shadow task", project="test")
            add_ref(conn, "te-1", "linear", "PROJ-1234")
            conn.commit()

            # Should find existing shadow
            result = find_shadow_for_external_id(conn, "PROJ-1234", "linear")
            assert result == "te-1"

            # Should not find non-existent
            result = find_shadow_for_external_id(conn, "PROJ-9999", "linear")
            assert result is None

            del os.environ["BLOON_DB_PATH"]

    def test_no_shadow_exists(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            import os

            os.environ["BLOON_DB_PATH"] = str(Path(tmpdir) / "test.db")

            from bloon.cli.common import get_db
            from bloon.db import init_db

            conn = get_db()
            init_db(conn)

            result = find_shadow_for_external_id(conn, "PROJ-1234", "linear")
            assert result is None

            del os.environ["BLOON_DB_PATH"]


class TestGetUnshadowedIssues:
    """Tests for finding unshadowed issues."""

    @patch("bloon.external_pm.fetch_assigned_issues")
    def test_filters_already_shadowed(self, mock_fetch):
        with tempfile.TemporaryDirectory() as tmpdir:
            import os

            os.environ["BLOON_DB_PATH"] = str(Path(tmpdir) / "test.db")

            from bloon.cli.common import get_db
            from bloon.db import add_ref, create_task, init_db

            conn = get_db()
            init_db(conn)

            # Register project
            conn.execute(
                "INSERT INTO projects (name, prefix, next_seq) VALUES (?, ?, ?)", ("test", "te", 2)
            )

            # Create shadow for PROJ-1234
            create_task(conn, id="te-1", title="Shadow", project="test")
            add_ref(conn, "te-1", "linear", "PROJ-1234")
            conn.commit()

            # Mock fetch returns FetchResult with two issues
            mock_fetch.return_value = FetchResult(
                issues=[
                    ExternalIssue(id="PROJ-1234", title="Already shadowed", status="in_progress"),
                    ExternalIssue(id="PROJ-5678", title="Not shadowed", status="in_progress"),
                ]
            )

            config = ExternalPMConfig(pm_type="linear", team="PROJ")
            result = get_unshadowed_issues(conn, config, "in_progress")

            # Should succeed
            assert result.success
            # Only PROJ-5678 should be returned (1234 is already shadowed)
            assert len(result.issues) == 1
            assert result.issues[0].id == "PROJ-5678"

            del os.environ["BLOON_DB_PATH"]

    @patch("bloon.external_pm.fetch_assigned_issues")
    def test_propagates_fetch_errors(self, mock_fetch):
        with tempfile.TemporaryDirectory() as tmpdir:
            import os

            os.environ["BLOON_DB_PATH"] = str(Path(tmpdir) / "test.db")

            from bloon.cli.common import get_db
            from bloon.db import init_db

            conn = get_db()
            init_db(conn)

            # Mock fetch returns error
            mock_fetch.return_value = FetchResult(
                error="linearis CLI not found", error_type="cli_not_found"
            )

            config = ExternalPMConfig(pm_type="linear", team="PROJ")
            result = get_unshadowed_issues(conn, config, "in_progress")

            # Should propagate error
            assert not result.success
            assert result.error == "linearis CLI not found"
            assert result.error_type == "cli_not_found"

            del os.environ["BLOON_DB_PATH"]


class TestFindStaleShadows:
    """Tests for stale shadow detection."""

    @patch("bloon.external_pm.get_external_issue_status")
    def test_finds_stale_shadows_project_scoped(self, mock_status):
        with tempfile.TemporaryDirectory() as tmpdir:
            import os

            os.environ["BLOON_DB_PATH"] = str(Path(tmpdir) / "test.db")

            from bloon.cli.common import get_db
            from bloon.db import add_ref, create_task, init_db

            conn = get_db()
            init_db(conn)

            # Register two projects
            conn.execute(
                "INSERT INTO projects (name, prefix, next_seq) VALUES (?, ?, ?)",
                ("project1", "p1", 3),
            )
            conn.execute(
                "INSERT INTO projects (name, prefix, next_seq) VALUES (?, ?, ?)",
                ("project2", "p2", 2),
            )

            # Create shadows in different projects
            create_task(conn, id="p1-1", title="Shadow1", project="project1", status="open")
            add_ref(conn, "p1-1", "linear", "PROJ-111")
            create_task(conn, id="p1-2", title="Shadow2", project="project1", status="open")
            add_ref(conn, "p1-2", "linear", "PROJ-222")
            create_task(conn, id="p2-1", title="Shadow3", project="project2", status="open")
            add_ref(conn, "p2-1", "linear", "PROJ-333")
            conn.commit()

            # Mock: PROJ-111 and PROJ-333 are done, PROJ-222 is in progress
            def mock_get_status(config, ext_id):
                if ext_id == "PROJ-111":
                    return "done"
                if ext_id == "PROJ-333":
                    return "done"
                return "in_progress"

            mock_status.side_effect = mock_get_status

            config = ExternalPMConfig(pm_type="linear", team="PROJ")

            # Check project1 only - should only find PROJ-111
            result = find_stale_shadows(conn, config, project="project1")
            assert result.success
            assert len(result.stale) == 1
            assert result.stale[0][0] == "p1-1"
            assert result.stale[0][1] == "PROJ-111"

            # Check project2 - should find PROJ-333
            result2 = find_stale_shadows(conn, config, project="project2")
            assert result2.success
            assert len(result2.stale) == 1
            assert result2.stale[0][0] == "p2-1"

            del os.environ["BLOON_DB_PATH"]

    @patch("bloon.external_pm.get_external_issue_status")
    def test_respects_check_cap(self, mock_status):
        with tempfile.TemporaryDirectory() as tmpdir:
            import os

            os.environ["BLOON_DB_PATH"] = str(Path(tmpdir) / "test.db")

            from bloon.cli.common import get_db
            from bloon.db import add_ref, create_task, init_db

            conn = get_db()
            init_db(conn)

            # Register project
            conn.execute(
                "INSERT INTO projects (name, prefix, next_seq) VALUES (?, ?, ?)",
                ("test", "te", STALE_CHECK_CAP + 10),
            )

            # Create more shadows than the cap
            for i in range(STALE_CHECK_CAP + 5):
                create_task(
                    conn, id=f"te-{i + 1}", title=f"Shadow{i}", project="test", status="open"
                )
                add_ref(conn, f"te-{i + 1}", "linear", f"PROJ-{i + 1}")
            conn.commit()

            # All issues are done
            mock_status.return_value = "done"

            config = ExternalPMConfig(pm_type="linear", team="PROJ")
            result = find_stale_shadows(conn, config, project="test")

            # Should only check up to the cap
            assert result.checked_count == STALE_CHECK_CAP
            assert result.skipped_count == 5
            assert len(result.stale) == STALE_CHECK_CAP

            del os.environ["BLOON_DB_PATH"]

    def test_time_constants_are_reasonable(self):
        """Verify that time constants are reasonable for SessionStart."""
        # Per-issue timeout should be short
        assert STALE_STATUS_TIMEOUT_SECONDS <= 10, "Per-issue timeout should be ≤10s"

        # Total budget should bound wall-clock time
        assert STALE_CHECK_BUDGET_SECONDS <= 60, "Total budget should be ≤60s"

        # Worst case: cap * timeout should not exceed budget by much
        # (budget is meant to be a hard stop, but this checks reasonable defaults)
        worst_case = STALE_CHECK_CAP * STALE_STATUS_TIMEOUT_SECONDS
        assert worst_case <= STALE_CHECK_BUDGET_SECONDS * 4, (
            f"Worst case {worst_case}s exceeds 4x budget {STALE_CHECK_BUDGET_SECONDS}s"
        )
