"""The git post-commit hook installs where Git looks for hooks."""

import subprocess
from pathlib import Path

import pytest

from bloon.cli.hooks import get_hooks_source_dir, install_git_hook

GIT_OVERRIDES = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")


@pytest.fixture
def git(monkeypatch):
    for name in GIT_OVERRIDES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

    def run(*args: str, cwd: Path) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=Example", "-c", "user.email=user@example.test", *args],
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    return run


@pytest.fixture
def linked_worktree(tmp_path, git):
    main = tmp_path / "main"
    main.mkdir()
    git("init", "-q", cwd=main)
    git("commit", "-q", "--allow-empty", "-m", "init", cwd=main)
    linked = tmp_path / "linked"
    git("worktree", "add", "-q", str(linked), cwd=main)
    assert (linked / ".git").is_file()
    return main, linked


def test_linked_worktree_installs_into_the_shared_hooks_dir(linked_worktree, monkeypatch):
    main, linked = linked_worktree
    subdirectory = linked / "nested"
    subdirectory.mkdir()
    monkeypatch.chdir(subdirectory)

    result = install_git_hook(get_hooks_source_dir())
    assert result["installed"], result
    hook = main / ".git" / "hooks" / "post-commit"
    assert Path(result["path"]).resolve() == hook.resolve()
    assert str(get_hooks_source_dir() / "bloon-git-post-commit.sh") in hook.read_text()


def test_configured_hooks_path_is_respected(linked_worktree, git, monkeypatch):
    _, linked = linked_worktree
    git("config", "core.hooksPath", ".githooks", cwd=linked)
    monkeypatch.chdir(linked)

    result = install_git_hook(get_hooks_source_dir())
    assert result["installed"], result
    assert Path(result["path"]).resolve() == (linked / ".githooks" / "post-commit").resolve()

    # An existing hook there is kept without --force.
    assert install_git_hook(get_hooks_source_dir())["skipped"]


def test_outside_a_repository_is_not_git(tmp_path, monkeypatch):
    outside = tmp_path / "plain"
    outside.mkdir()
    monkeypatch.chdir(outside)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))

    result = install_git_hook(get_hooks_source_dir())
    assert result == {"installed": False, "skipped": False, "not_git": True}
