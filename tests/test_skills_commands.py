"""Tests for `bloon skills` CLI commands."""

import json
import re
import tempfile
from pathlib import Path

from click.testing import CliRunner

from bloon.cli import main
from bloon.cli.skills import (
    _ensure_symlink,
    discover_skills,
    get_skills_source_dir,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_fake_skills(root: Path) -> list[str]:
    """Create a fake skills/ tree with valid SKILL.md frontmatter."""
    names = ["alpha", "beta", "gamma"]
    for name in names:
        d = root / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Skill {name} for testing.\n---\n# {name}\n"
        )
    return names


def _runner_in_home(home: Path) -> CliRunner:
    runner = CliRunner()
    runner.env = {"HOME": str(home)}
    return runner


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def test_get_skills_source_dir_returns_real_skills():
    src = get_skills_source_dir()
    assert src.exists()
    skills = discover_skills(src)
    names = {s["name"] for s in skills}
    # Every shipped bloon skill should be discoverable.
    assert {"bloon", "start", "execute", "triage", "work-alignment", "bloon-resume"} <= names


def test_ready_skill_replaced_shadow_everywhere():
    """/ready is the only name: no shadow skill, link or /shadow command mention."""
    src = get_skills_source_dir()
    names = {s["name"] for s in discover_skills(src)}
    assert "ready" in names
    assert "shadow" not in names

    root = src.parent
    docs = [
        root / "README.md",
        root / "AGENTS.md",
        *(root / "docs").rglob("*.md"),
        *src.rglob("*.md"),
        *(root / "src").rglob("*.py"),
    ]
    # `ticket/shadow` (the noun) is fine; `/shadow` as a command or path is not.
    stale = re.compile(r"(?<![\w])/shadow\b|skills/shadow\b")
    hits = [str(p.relative_to(root)) for p in docs if stale.search(p.read_text())]
    assert hits == []


def test_shipped_skills_name_no_private_review_skill():
    """Review skills come from the user's or project's config, never from shipped text."""
    src = get_skills_source_dir()
    private = re.compile(r"/review-(?:prep|loop)\b")
    files = [*src.rglob("*.md"), *(src.parent / "src").rglob("*.py")]
    assert [str(p) for p in files if private.search(p.read_text())] == []


def test_discover_skills_parses_description(tmp_path):
    _make_fake_skills(tmp_path)
    skills = discover_skills(tmp_path)
    assert [s["name"] for s in skills] == ["alpha", "beta", "gamma"]
    assert skills[0]["description"] == "Skill alpha for testing."


# ---------------------------------------------------------------------------
# Symlink primitive
# ---------------------------------------------------------------------------


def test_ensure_symlink_creates_link(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    target = tmp_path / "home" / ".claude" / "skills" / "alpha"
    action = _ensure_symlink(target, src, force=False)
    assert action.status == "created"
    assert target.is_symlink()
    assert target.resolve() == src.resolve()


def test_ensure_symlink_is_idempotent(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    target = tmp_path / "target"
    _ensure_symlink(target, src, force=False)
    second = _ensure_symlink(target, src, force=False)
    assert second.status == "ok"


def test_ensure_symlink_retargets_wrong_link(tmp_path):
    src_old = tmp_path / "old"
    src_old.mkdir()
    src_new = tmp_path / "new"
    src_new.mkdir()
    target = tmp_path / "target"
    target.symlink_to(src_old)

    action = _ensure_symlink(target, src_new, force=False)
    assert action.status == "updated"
    assert target.resolve() == src_new.resolve()


def test_ensure_symlink_blocks_on_real_file(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    target = tmp_path / "target"
    target.write_text("hand-written")

    action = _ensure_symlink(target, src, force=False)
    assert action.status == "blocked"
    assert target.is_file()  # untouched


def test_ensure_symlink_force_replaces_real_file(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    target = tmp_path / "target"
    target.write_text("hand-written")

    action = _ensure_symlink(target, src, force=True)
    assert action.status == "created"
    assert target.is_symlink()


def test_ensure_symlink_force_refuses_to_delete_real_directory(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    (target / "important.txt").write_text("do not delete")

    action = _ensure_symlink(target, src, force=True)
    assert action.status == "blocked"
    assert target.is_dir()
    assert (target / "important.txt").exists()


# ---------------------------------------------------------------------------
# CLI: install / status / list
# ---------------------------------------------------------------------------


def test_skills_list_runs():
    runner = CliRunner()
    result = runner.invoke(main, ["skills", "list", "--json"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    names = {s["name"] for s in data["skills"]}
    assert "bloon" in names
    assert "start" in names


def test_skills_install_dry_run_predicts_created_on_fresh_home():
    with tempfile.TemporaryDirectory() as tmp:
        runner = _runner_in_home(Path(tmp))
        result = runner.invoke(main, ["skills", "install", "--dry-run", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        # No real symlinks created in the fake home.
        assert not (Path(tmp) / ".claude" / "skills").exists()
        statuses = {a["status"] for a in data["actions"]}
        assert statuses == {"created"}


def test_skills_install_dry_run_predicts_ok_after_install():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        runner = _runner_in_home(home)
        runner.invoke(main, ["skills", "install"])

        result = runner.invoke(main, ["skills", "install", "--dry-run", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        statuses = {a["status"] for a in data["actions"]}
        assert statuses == {"ok"}


def test_skills_install_dry_run_predicts_updated_for_wrong_target():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        elsewhere = home / "elsewhere"
        elsewhere.mkdir()
        skills_dir = home / ".claude" / "skills"
        skills_dir.mkdir(parents=True)
        (skills_dir / "bloon").symlink_to(elsewhere)

        runner = _runner_in_home(home)
        result = runner.invoke(main, ["skills", "install", "--dry-run", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        bloon_action = next(a for a in data["actions"] if a["target"].endswith("/bloon"))
        assert bloon_action["status"] == "updated"
        # Real filesystem unchanged - still points at elsewhere.
        assert (skills_dir / "bloon").resolve() == elsewhere.resolve()


def test_skills_install_creates_links_and_umbrella():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        runner = _runner_in_home(home)
        result = runner.invoke(main, ["skills", "install", "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["ok"] is True

        claude_skills = home / ".claude" / "skills"
        assert claude_skills.is_dir()
        names = {p.name for p in claude_skills.iterdir()}
        assert {"bloon", "start", "execute"} <= names
        for name in names:
            link = claude_skills / name
            assert link.is_symlink()
            assert link.resolve().exists()

        umbrella = home / ".agents" / "skills"
        assert umbrella.is_symlink()
        assert umbrella.resolve() == claude_skills.resolve()

        # Legacy umbrella not created by default.
        assert not (home / ".codex" / "skills").exists()


def test_skills_install_codex_legacy_flag_creates_legacy_umbrella():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        runner = _runner_in_home(home)
        result = runner.invoke(main, ["skills", "install", "--codex-legacy", "--json"])
        assert result.exit_code == 0, result.output
        legacy = home / ".codex" / "skills"
        assert legacy.is_symlink()
        assert legacy.resolve() == (home / ".claude" / "skills").resolve()


def test_skills_install_claude_only_skips_umbrella():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        runner = _runner_in_home(home)
        result = runner.invoke(main, ["skills", "install", "--claude-only", "--json"])
        assert result.exit_code == 0, result.output
        assert not (home / ".agents").exists()
        assert (home / ".claude" / "skills" / "bloon").is_symlink()


def test_skills_install_is_idempotent():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        runner = _runner_in_home(home)
        first = runner.invoke(main, ["skills", "install", "--json"])
        assert first.exit_code == 0
        second = runner.invoke(main, ["skills", "install", "--json"])
        assert second.exit_code == 0
        statuses = {a["status"] for a in json.loads(second.output)["actions"]}
        assert statuses == {"ok"}


def test_skills_install_blocks_on_real_file_without_force():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        target = home / ".claude" / "skills"
        target.mkdir(parents=True)
        # Pre-existing real file at one of the skill paths.
        (target / "bloon").write_text("user wrote this by hand")

        runner = _runner_in_home(home)
        result = runner.invoke(main, ["skills", "install", "--json"])
        assert result.exit_code == 1
        data = json.loads(result.output)
        blocked = [a for a in data["actions"] if a["status"] == "blocked"]
        assert blocked
        assert (target / "bloon").is_file()


def test_skills_install_force_replaces_existing_file():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        target = home / ".claude" / "skills"
        target.mkdir(parents=True)
        (target / "bloon").write_text("user wrote this by hand")

        runner = _runner_in_home(home)
        result = runner.invoke(main, ["skills", "install", "--force", "--json"])
        assert result.exit_code == 0
        assert (target / "bloon").is_symlink()


def test_skills_status_reports_state_after_install():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        runner = _runner_in_home(home)
        runner.invoke(main, ["skills", "install"])

        status = runner.invoke(main, ["skills", "status", "--json"])
        assert status.exit_code == 0
        data = json.loads(status.output)
        for row in data["skills"]:
            assert row["matches"] is True
            assert row["dangling"] is False
        agents = next(u for u in data["umbrellas"] if u["label"] == "agents")
        assert agents["ok"] is True


def test_skills_uninstall_removes_links_and_umbrella():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        runner = _runner_in_home(home)
        runner.invoke(main, ["skills", "install", "--codex-legacy"])

        assert (home / ".claude" / "skills" / "bloon").is_symlink()
        assert (home / ".agents" / "skills").is_symlink()

        result = runner.invoke(main, ["skills", "uninstall", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        statuses = {a["status"] for a in data["actions"]}
        assert "removed" in statuses

        assert not (home / ".claude" / "skills" / "bloon").exists()
        assert not (home / ".agents" / "skills").exists()
        assert not (home / ".codex" / "skills").exists()


def test_skills_uninstall_keep_umbrella_preserves_umbrella():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        runner = _runner_in_home(home)
        runner.invoke(main, ["skills", "install"])

        result = runner.invoke(main, ["skills", "uninstall", "--keep-umbrella", "--json"])
        assert result.exit_code == 0
        assert not (home / ".claude" / "skills" / "bloon").exists()
        assert (home / ".agents" / "skills").is_symlink()


def test_skills_uninstall_skips_non_bloon_symlinks():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        elsewhere = Path(tmp) / "elsewhere"
        elsewhere.mkdir()
        skills_dir = home / ".claude" / "skills"
        skills_dir.mkdir(parents=True)
        (skills_dir / "bloon").symlink_to(elsewhere)  # not bloon-owned

        runner = _runner_in_home(home)
        result = runner.invoke(main, ["skills", "uninstall", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        bloon_action = next(a for a in data["actions"] if a["target"].endswith("/bloon"))
        assert bloon_action["status"] == "skipped"
        assert (skills_dir / "bloon").is_symlink()  # untouched


def test_skills_uninstall_skips_real_directory():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        skills_dir = home / ".claude" / "skills"
        skills_dir.mkdir(parents=True)
        real = skills_dir / "bloon"
        real.mkdir()
        (real / "important.txt").write_text("user content")

        runner = _runner_in_home(home)
        result = runner.invoke(main, ["skills", "uninstall", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        bloon_action = next(a for a in data["actions"] if a["target"].endswith("/bloon"))
        assert bloon_action["status"] == "skipped"
        assert (real / "important.txt").exists()


def test_skills_uninstall_dry_run():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        runner = _runner_in_home(home)
        runner.invoke(main, ["skills", "install"])

        result = runner.invoke(main, ["skills", "uninstall", "--dry-run", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        statuses = {a["status"] for a in data["actions"]}
        assert "would-remove" in statuses
        # Nothing actually removed.
        assert (home / ".claude" / "skills" / "bloon").is_symlink()


def test_ensure_symlink_returns_error_on_oserror(tmp_path, monkeypatch):
    src = tmp_path / "src"
    src.mkdir()
    target = tmp_path / "target"

    def boom(self, *args, **kwargs):
        raise OSError("filesystem does not support symlinks")

    monkeypatch.setattr(Path, "symlink_to", boom)
    action = _ensure_symlink(target, src, force=False)
    assert action.status == "error"
    assert "filesystem does not support symlinks" in action.note


def test_skills_install_exits_nonzero_on_oserror(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        runner = _runner_in_home(home)

        original = Path.symlink_to
        calls = {"n": 0}

        def fail_first_call(self, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("simulated FS without symlink support")
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Path, "symlink_to", fail_first_call)
        result = runner.invoke(main, ["skills", "install", "--json"])
        assert result.exit_code == 1
        data = json.loads(result.output)
        statuses = [a["status"] for a in data["actions"]]
        assert "error" in statuses


def test_discover_skills_handles_malformed_frontmatter(tmp_path):
    bad = tmp_path / "broken"
    bad.mkdir()
    (bad / "SKILL.md").write_text("---\nname: broken\ndescription: : : :\n---\n")
    good = tmp_path / "good"
    good.mkdir()
    (good / "SKILL.md").write_text("---\nname: good\ndescription: A working skill.\n---\n")
    skills = discover_skills(tmp_path)
    names = {s["name"] for s in skills}
    assert names == {"broken", "good"}
    by_name = {s["name"]: s for s in skills}
    assert by_name["good"]["description"] == "A working skill."
    # Malformed entry must not crash and must yield empty description.
    assert by_name["broken"]["description"] == ""


def test_skills_install_continues_when_one_target_blocked():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        skills_dir = home / ".claude" / "skills"
        skills_dir.mkdir(parents=True)
        # Real directory at one of the per-skill targets.
        blocker = skills_dir / "bloon"
        blocker.mkdir()
        (blocker / "user-content.md").write_text("hand-written")

        runner = _runner_in_home(home)
        result = runner.invoke(main, ["skills", "install", "--json"])
        assert result.exit_code == 1
        data = json.loads(result.output)

        actions_by_target = {Path(a["target"]).name: a for a in data["actions"]}
        assert actions_by_target["bloon"]["status"] == "blocked"
        assert actions_by_target["start"]["status"] == "created"
        # Real content at the blocked target must be untouched.
        assert (blocker / "user-content.md").exists()


def test_skills_install_umbrella_blocked_does_not_prevent_per_skill_links():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        agents = home / ".agents"
        agents.mkdir()
        (agents / "skills").mkdir()  # real dir at umbrella target

        runner = _runner_in_home(home)
        result = runner.invoke(main, ["skills", "install", "--json"])
        assert result.exit_code == 1
        data = json.loads(result.output)

        actions_by_target = {a["target"]: a for a in data["actions"]}
        umbrella_target = str(home / ".agents" / "skills")
        assert actions_by_target[umbrella_target]["status"] == "blocked"
        # Per-skill links are still created.
        assert (home / ".claude" / "skills" / "bloon").is_symlink()
        assert (home / ".claude" / "skills" / "start").is_symlink()


def test_skills_install_blocked_dir_message_suggests_mv():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        skills_dir = home / ".claude" / "skills"
        skills_dir.mkdir(parents=True)
        (skills_dir / "bloon").mkdir()

        runner = _runner_in_home(home)
        result = runner.invoke(main, ["skills", "install", "--force", "--json"])
        assert result.exit_code == 1
        data = json.loads(result.output)
        bloon_action = next(a for a in data["actions"] if a["target"].endswith("/bloon"))
        assert bloon_action["status"] == "blocked"
        assert "mv" in bloon_action["note"]
        assert ".backup" in bloon_action["note"]


def test_skills_status_reports_dangling_link():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        skills_dir = home / ".claude" / "skills"
        skills_dir.mkdir(parents=True)
        (skills_dir / "bloon").symlink_to(home / "does-not-exist")

        runner = _runner_in_home(home)
        result = runner.invoke(main, ["skills", "status", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        bloon_row = next(r for r in data["skills"] if r["name"] == "bloon")
        assert bloon_row["dangling"] is True
