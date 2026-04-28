"""Tests for `bloon skills` CLI commands."""

import json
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
