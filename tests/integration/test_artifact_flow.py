"""
Integration tests for artifact flow: file creation → detection → attachment.

These tests validate bl-112 and the artifact watcher functionality.
"""

import pytest


class TestArtifactDetectionByFilename:
    """Test artifact detection via filename patterns."""

    def test_task_id_at_start_of_filename_detected(self, integration_env):
        """
        File named bl-xxx-report.md should attach to bl-xxx.

        This tests the primary detection method: task ID at start of filename.
        """
        # Setup: Create task
        task_id = integration_env.create_task("Test task")  # te-1

        # Write artifact with task ID in filename
        artifact_path = integration_env.write_artifact(
            f"{task_id}-research-notes.md",
            "# Research Notes\n\nSome important findings.",
        )

        # Run artifact watcher
        exit_code, stdout, stderr = integration_env.run_artifact_watcher()

        # Verify attachment
        attachments = integration_env.get_attachments(task_id)
        assert len(attachments) == 1, f"Expected 1 attachment, got {len(attachments)}"
        assert task_id in attachments[0]["original_name"]

    def test_session_id_in_filename_detected(self, integration_env):
        """
        File with session UUID in name attaches to session's linked task.
        """
        # Setup: Create task and link session to it
        task_id = integration_env.create_task("Session linked task")
        session_id = integration_env.env["CLAUDE_SESSION_ID"]
        integration_env.create_session(session_id, task_id)

        # Write artifact with session ID in filename
        artifact_path = integration_env.write_artifact(
            f"research-{session_id}.md",
            "# Session Research\n\nFindings from this session.",
        )

        # Run artifact watcher
        integration_env.run_artifact_watcher()

        # Verify attachment via session lookup
        attachments = integration_env.get_attachments(task_id)
        assert len(attachments) == 1, f"Expected 1 attachment via session lookup"

    def test_task_id_must_be_at_start(self, integration_env):
        """
        Task ID in middle of filename should NOT be detected.

        Filename pattern anchors at start: ^[a-z]{2,4}-[0-9]+
        """
        # Setup
        task_id = integration_env.create_task("Test task")

        # Write artifact with task ID NOT at start
        artifact_path = integration_env.write_artifact(
            f"report-for-{task_id}-final.md",
            "# Report\n\nContent.",
        )

        # Run artifact watcher
        integration_env.run_artifact_watcher()

        # Should NOT attach (task ID not at start)
        attachments = integration_env.get_attachments(task_id)
        assert len(attachments) == 0, "Task ID in middle should not be detected"


class TestArtifactDetectionByFrontmatter:
    """Test artifact detection via YAML frontmatter."""

    def test_session_id_in_frontmatter_detected(self, integration_env):
        """
        File with valid session_id in frontmatter attaches to linked task.
        """
        # Setup: Create task and link session
        task_id = integration_env.create_task("Frontmatter test task")
        session_id = integration_env.env["CLAUDE_SESSION_ID"]
        integration_env.create_session(session_id, task_id)

        # Write artifact with session_id in frontmatter
        artifact_path = integration_env.write_artifact(
            "analysis-report.md",
            "# Analysis\n\nDetailed analysis.",
            frontmatter={"session_id": session_id, "date": "2026-02-01"},
        )

        # Run artifact watcher
        integration_env.run_artifact_watcher()

        # Verify attachment via frontmatter session lookup
        attachments = integration_env.get_attachments(task_id)
        assert len(attachments) == 1, "Should attach via frontmatter session_id"

    @pytest.mark.xfail(reason="bl-112: Artifact watcher doesn't check task_id field")
    def test_task_id_in_frontmatter_detected(self, integration_env):
        """
        RED TEST (bl-112): File with task_id in frontmatter should attach directly.

        This is the PRIMARY bl-112 bug - watcher only checks session_id,
        not task_id field in frontmatter.
        """
        # Setup: Create task (no session needed if task_id works)
        task_id = integration_env.create_task("Direct task ID test")

        # Write artifact with task_id in frontmatter
        artifact_path = integration_env.write_artifact(
            "plan-document.md",
            "# Plan\n\nImplementation plan.",
            frontmatter={"task_id": task_id, "status": "draft"},
        )

        # Run artifact watcher
        integration_env.run_artifact_watcher()

        # Expected: Should attach via task_id field
        # Actual: Won't attach (bug)
        attachments = integration_env.get_attachments(task_id)
        assert len(attachments) == 1, "Should attach via frontmatter task_id (bl-112 bug)"

    def test_invalid_session_id_placeholder_not_matched(self, integration_env):
        """
        Session ID "ongoing" (placeholder) should not match any session.
        """
        # Setup: Create task
        task_id = integration_env.create_task("Placeholder test task")

        # Write artifact with placeholder session_id
        artifact_path = integration_env.write_artifact(
            "research-output.md",
            "# Research\n\nOutput.",
            frontmatter={"session_id": "ongoing", "project": "test"},
        )

        # Run artifact watcher
        exit_code, stdout, stderr = integration_env.run_artifact_watcher()

        # Should NOT attach (invalid session_id)
        attachments = integration_env.get_attachments(task_id)
        assert len(attachments) == 0, "Placeholder session_id should not match"

        # Check log for error message
        log_path = integration_env.tmp_path / "artifact-watch.log"
        if log_path.exists():
            log_content = log_path.read_text()
            assert "No task found" in log_content or "No task linked" in log_content


class TestArtifactWatcherBehavior:
    """Test artifact watcher edge cases and behavior."""

    def test_already_processed_file_skipped(self, integration_env):
        """
        Same file shouldn't be processed twice (tracked by MD5 hash).
        """
        # Setup
        task_id = integration_env.create_task("Dedup test task")

        # Write artifact
        artifact_path = integration_env.write_artifact(
            f"{task_id}-report.md",
            "# Report\n\nContent.",
        )

        # Run watcher twice
        integration_env.run_artifact_watcher()
        integration_env.run_artifact_watcher()

        # Should only have one attachment (deduped)
        attachments = integration_env.get_attachments(task_id)
        assert len(attachments) == 1, "File should only be attached once"

    def test_non_md_txt_files_ignored(self, integration_env):
        """
        Only .md and .txt files should be processed.
        """
        # Setup
        task_id = integration_env.create_task("Extension test task")

        # Write non-supported file types
        for ext in [".py", ".json", ".yaml", ".html"]:
            integration_env.write_artifact(
                f"{task_id}-file{ext}",
                "content",
            )

        # Run watcher
        integration_env.run_artifact_watcher()

        # Should have no attachments
        attachments = integration_env.get_attachments(task_id)
        assert len(attachments) == 0, "Non .md/.txt files should be ignored"

    def test_file_with_existing_frontmatter_processed(self, integration_env):
        """
        Files that already have frontmatter should still be processed
        for artifact detection (frontmatter is read, not injected).
        """
        # Setup
        task_id = integration_env.create_task("Existing frontmatter task")
        session_id = integration_env.env["CLAUDE_SESSION_ID"]
        integration_env.create_session(session_id, task_id)

        # Write file with existing frontmatter
        artifact_path = integration_env.write_artifact(
            "existing-frontmatter.md",
            "# Document\n\nContent.",
            frontmatter={"session_id": session_id, "title": "Existing"},
        )

        # Run watcher
        integration_env.run_artifact_watcher()

        # Should attach via frontmatter session_id
        attachments = integration_env.get_attachments(task_id)
        assert len(attachments) == 1


class TestFrontmatterInjection:
    """Test the frontmatter injection hook (PostToolUse on Write)."""

    @pytest.mark.xfail(reason="bl-112: Frontmatter uses hook input, need to verify actual behavior")
    def test_session_id_injected_from_hook_input(self, integration_env):
        """
        Frontmatter injection should use session_id from hook input.

        Note: This tests ACTUAL behavior (session_id from hook JSON),
        not the desired behavior (from $CLAUDE_SESSION_ID env).
        """
        # Create a file in tmp (trigger location)
        file_path = integration_env.write_artifact(
            "new-file.md",
            "# New File\n\nContent without frontmatter.",
        )

        # Simulate PostToolUse(Write) hook
        hook_input = integration_env.simulate_hook_input(
            "PostToolUse",
            tool_name="Write",
            tool_input={"file_path": str(file_path)},
        )

        # Run frontmatter injection hook
        exit_code, stdout, stderr = integration_env.run_hook(
            "bloon-frontmatter-inject.sh",
            hook_input,
        )

        # Check file was modified
        content = file_path.read_text()
        assert content.startswith("---"), "Frontmatter should be injected"
        assert integration_env.env["CLAUDE_SESSION_ID"] in content

    @pytest.mark.xfail(reason="bl-112: Frontmatter doesn't inject task_id field")
    def test_focused_task_id_injected(self, integration_env):
        """
        RED TEST (bl-112): Frontmatter should include task_id from .claude/current-task.

        Expected behavior: If a task is focused, inject task_id field.
        Actual behavior: task_id is not injected (bug).
        """
        # Setup: Focus a task
        task_id = integration_env.create_task("Focused task")
        integration_env.focus_task(task_id)

        # Create file
        file_path = integration_env.write_artifact(
            "focused-output.md",
            "# Output\n\nGenerated while focused on task.",
        )

        # Simulate PostToolUse(Write) hook
        hook_input = integration_env.simulate_hook_input(
            "PostToolUse",
            tool_name="Write",
            tool_input={"file_path": str(file_path)},
        )

        # Run frontmatter injection
        integration_env.run_hook("bloon-frontmatter-inject.sh", hook_input)

        # Check for task_id in frontmatter
        content = file_path.read_text()
        assert f"task_id: {task_id}" in content, "task_id should be injected (bl-112 bug)"

    def test_files_outside_tmp_not_modified(self, integration_env):
        """
        Frontmatter injection should only modify files in /tmp or /private/tmp.
        """
        # Create file outside tmp (in project dir)
        project_file = integration_env.tmp_path / "src" / "code.py"
        project_file.parent.mkdir(parents=True, exist_ok=True)
        project_file.write_text("# Python code\nprint('hello')")

        original_content = project_file.read_text()

        # Simulate hook
        hook_input = integration_env.simulate_hook_input(
            "PostToolUse",
            tool_name="Write",
            tool_input={"file_path": str(project_file)},
        )

        # Run hook
        integration_env.run_hook("bloon-frontmatter-inject.sh", hook_input)

        # File should be unchanged
        assert project_file.read_text() == original_content

    def test_file_with_frontmatter_not_double_injected(self, integration_env):
        """
        Files that already start with --- should not get double frontmatter.
        """
        # Create file with existing frontmatter
        file_path = integration_env.write_artifact(
            "has-frontmatter.md",
            "# Document\n\nContent.",
            frontmatter={"title": "Existing", "date": "2026-01-01"},
        )

        original_content = file_path.read_text()

        # Simulate hook
        hook_input = integration_env.simulate_hook_input(
            "PostToolUse",
            tool_name="Write",
            tool_input={"file_path": str(file_path)},
        )

        # Run hook
        integration_env.run_hook("bloon-frontmatter-inject.sh", hook_input)

        # Content should be unchanged (or minimally changed)
        new_content = file_path.read_text()
        # Should still start with single frontmatter block
        assert new_content.count("---\n") <= 2, "Should not have double frontmatter"
