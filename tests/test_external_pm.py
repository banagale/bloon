"""Tests for external PM adapter."""

import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from bloon.external_pm import (
    ExternalIssue,
    ExternalPMConfig,
    find_shadow_for_external_id,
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
            from bloon.db import init_db, create_task, add_ref

            conn = get_db()
            init_db(conn)

            # Register project
            conn.execute(
                "INSERT INTO projects (name, prefix, next_seq) VALUES (?, ?, ?)",
                ("test", "te", 2)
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
            from bloon.db import init_db, create_task, add_ref

            conn = get_db()
            init_db(conn)

            # Register project
            conn.execute(
                "INSERT INTO projects (name, prefix, next_seq) VALUES (?, ?, ?)",
                ("test", "te", 2)
            )

            # Create shadow for PROJ-1234
            create_task(conn, id="te-1", title="Shadow", project="test")
            add_ref(conn, "te-1", "linear", "PROJ-1234")
            conn.commit()

            # Mock fetch returns two issues
            mock_fetch.return_value = [
                ExternalIssue(id="PROJ-1234", title="Already shadowed", status="in_progress"),
                ExternalIssue(id="PROJ-5678", title="Not shadowed", status="in_progress"),
            ]

            config = ExternalPMConfig(pm_type="linear", team="PROJ")
            unshadowed = get_unshadowed_issues(conn, config, "in_progress")

            # Only PROJ-5678 should be returned (1234 is already shadowed)
            assert len(unshadowed) == 1
            assert unshadowed[0].id == "PROJ-5678"

            del os.environ["BLOON_DB_PATH"]
