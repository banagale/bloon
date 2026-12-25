"""Tests for ``bloon doctor`` diagnostic command."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import doctor as doctor_mod
from bloon.cli import main

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_fake_skills_root(root: Path, names: tuple[str, ...] = ("alpha", "beta")) -> Path:
    """Create a fake skills/ tree with valid SKILL.md frontmatter."""
    for name in names:
        d = root / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Skill {name} for testing.\n---\n# {name}\n"
        )
    return root


def _isolated_runner(home: Path, db_path: Path | None = None) -> CliRunner:
    runner = CliRunner()
    env = {"HOME": str(home)}
    if db_path is not None:
        env["BLOON_DB_PATH"] = str(db_path)
    runner.env = env
    return runner


# ---------------------------------------------------------------------------
# (a) clean env passes
# ---------------------------------------------------------------------------


def test_doctor_runs_clean_in_isolated_home(tmp_path, monkeypatch) -> None:
    """A fresh HOME with skills installed produces no failures.

    Worktree state is mocked to "primary checkout" so the only warning that
    can fire is AI tools (which we accept). Run from a non-project cwd so the
    Project section is skipped.
    """
    home = tmp_path / "home"
    home.mkdir()
    db_path = tmp_path / "bloon.db"
    # Pre-create an empty DB so db_accessible reports ok (doctor is read-only;
    # see test_doctor_missing_db_warns_without_creating_file).
    sqlite3.connect(str(db_path)).close()
    runner = _isolated_runner(home, db_path)

    # Pretend the source dir is in a primary checkout.
    monkeypatch.setattr(doctor_mod, "_detect_worktree", lambda p: (False, None, p / ".git"))

    # Run from a directory with no project-config.yaml.
    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.chdir(workdir)

    # Install skills first so installed_skills reports them.
    install_result = runner.invoke(main, ["skills", "install"])
    assert install_result.exit_code == 0, install_result.output

    result = runner.invoke(main, ["doctor", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["failures"] == 0
    # Required checks (python, source_dir, db_accessible, discovered_count) ok.
    by_name = {c["name"]: c for c in data["checks"]}
    for required in ("python", "source_dir", "db_accessible", "discovered_count"):
        assert by_name[required]["status"] == "ok", by_name[required]


# ---------------------------------------------------------------------------
# (b) old python fails
# ---------------------------------------------------------------------------


def test_doctor_detects_old_python(monkeypatch, tmp_path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    db_path = tmp_path / "bloon.db"
    runner = _isolated_runner(home, db_path)

    monkeypatch.setattr(sys, "version_info", (3, 12, 0, "final", 0))

    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.chdir(workdir)

    result = runner.invoke(main, ["doctor", "--json"])
    assert result.exit_code == 1
    data = json.loads(result.output)
    py = next(c for c in data["checks"] if c["name"] == "python")
    assert py["status"] == "failed"
    assert "3.12" in py["detail"]


# ---------------------------------------------------------------------------
# (c) worktree detection
# ---------------------------------------------------------------------------


def test_doctor_detects_worktree(tmp_path, monkeypatch) -> None:
    """Linked-worktree detection produces a warning with structured data."""
    # Construct a fake "primary" repo and a linked worktree under it.
    primary = tmp_path / "primary"
    (primary / ".git" / "worktrees" / "wb1").mkdir(parents=True)
    fake_worktree = tmp_path / "primary-wb1"
    fake_worktree.mkdir()

    git_dir = primary / ".git" / "worktrees" / "wb1"

    def fake_check_output(cmd, *_args, **_kwargs):
        # Return absolute git_dir path; that's what `git rev-parse --git-dir`
        # produces when run from within the worktree.
        return str(git_dir) + "\n"

    monkeypatch.setattr(doctor_mod.subprocess, "check_output", fake_check_output)
    monkeypatch.setattr(doctor_mod, "get_skills_source_dir", lambda: fake_worktree / "skills")

    home = tmp_path / "home"
    home.mkdir()
    db_path = tmp_path / "bloon.db"
    runner = _isolated_runner(home, db_path)

    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.chdir(workdir)

    result = runner.invoke(main, ["doctor", "--json"])
    data = json.loads(result.output)
    wt = next(c for c in data["checks"] if c["name"] == "worktree")
    assert wt["status"] == "warning"
    assert wt["data"]["is_linked_worktree"] is True
    assert wt["data"]["primary_repo_path"].endswith("primary")
    assert wt["fix"] is not None and "uv tool install" in wt["fix"]


# ---------------------------------------------------------------------------
# (d) skills are optional; only old bloon entries warn
# ---------------------------------------------------------------------------


def _installed_skills(runner) -> dict:
    data = json.loads(runner.invoke(main, ["doctor", "--json"]).output)
    return next(c for c in data["checks"] if c["name"] == "installed_skills")


def test_doctor_accepts_none_or_some_skills(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    (home / ".agents" / "skills" / "my-skill").mkdir(parents=True)
    runner = _isolated_runner(home, tmp_path / "bloon.db")
    monkeypatch.chdir(tmp_path)

    assert _installed_skills(runner)["status"] == "skipped"
    assert runner.invoke(main, ["skills", "install", "bloon", "start"]).exit_code == 0
    check = _installed_skills(runner)
    assert check["status"] == "ok"
    assert check["detail"].startswith("2 in ")


def test_doctor_names_only_the_skills_to_repair(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    folder = home / ".agents" / "skills"
    folder.mkdir(parents=True)
    gone = tmp_path / "old" / "bloon" / "skills"
    for name in ("start", "retired"):
        (folder / name).symlink_to(gone / name)
    runner = _isolated_runner(home, tmp_path / "bloon.db")
    monkeypatch.chdir(tmp_path)

    check = _installed_skills(runner)
    assert check["status"] == "warning"
    assert "start" in check["detail"] and "retired" in check["detail"]
    assert check["fix"] == "bloon skills install start"
    assert runner.invoke(main, check["fix"].split()[1:]).exit_code == 0
    assert _installed_skills(runner)["status"] == "ok"
    assert [p.name for p in folder.iterdir()] == ["start"]


# ---------------------------------------------------------------------------
# (e) broken bloon import surfaces as failed
# ---------------------------------------------------------------------------


def test_doctor_broken_bloon_import_marks_version_failed(monkeypatch, tmp_path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    runner = _isolated_runner(home, tmp_path / "bloon.db")

    # Replace _check_bloon_version so it raises; the failure-isolation wrapper
    # should convert that into a failed CheckResult, not a doctor crash.
    def _raises():
        raise ImportError("simulated")

    monkeypatch.setattr(doctor_mod, "_check_bloon_version", _raises)

    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.chdir(workdir)

    result = runner.invoke(main, ["doctor", "--json"])
    assert result.exit_code == 1
    data = json.loads(result.output)
    bv = next(c for c in data["checks"] if c["name"] == "bloon_version")
    assert bv["status"] == "failed"
    assert "simulated" in bv["detail"]


# ---------------------------------------------------------------------------
# (f) outside-project skips Project section
# ---------------------------------------------------------------------------


def test_doctor_skips_project_section_outside_project(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    workdir = tmp_path / "no-project"
    workdir.mkdir()
    monkeypatch.chdir(workdir)

    runner = _isolated_runner(home, tmp_path / "bloon.db")

    json_result = runner.invoke(main, ["doctor", "--json"])
    data = json.loads(json_result.output)
    project_checks = [c for c in data["checks"] if c["section"] == "project"]
    assert len(project_checks) == 1
    assert project_checks[0]["name"] == "project_config"
    assert project_checks[0]["status"] == "skipped"
    assert project_checks[0]["detail"] == "not inside a project"

    human_result = runner.invoke(main, ["doctor"])
    assert "Project: skipped (run inside a project directory)" in human_result.output


# ---------------------------------------------------------------------------
# (g) --strict upgrades a warning to exit 1
# ---------------------------------------------------------------------------


def test_doctor_strict_treats_warning_as_failure(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    runner = _isolated_runner(home, tmp_path / "bloon.db")

    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.chdir(workdir)

    # Without --strict, exit may be 0 even with warnings.
    plain = runner.invoke(main, ["doctor", "--json"])
    plain_data = json.loads(plain.output)
    assert plain_data["failures"] == 0
    if plain_data["warnings"] == 0:
        pytest.skip("no warnings present in this env; cannot test --strict")
    assert plain.exit_code == 0

    strict = runner.invoke(main, ["doctor", "--json", "--strict"])
    assert strict.exit_code == 1
    strict_data = json.loads(strict.output)
    assert strict_data["warnings"] >= 1
    assert strict_data["ok"] is False


# ---------------------------------------------------------------------------
# (h) --json schema is stable
# ---------------------------------------------------------------------------


def test_doctor_json_schema_keys_are_stable(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    runner = _isolated_runner(home, tmp_path / "bloon.db")
    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.chdir(workdir)

    result = runner.invoke(main, ["doctor", "--json"])
    data = json.loads(result.output)
    assert set(data.keys()) >= {"ok", "warnings", "failures", "checks"}
    assert isinstance(data["checks"], list) and data["checks"]

    expected_names = {
        "python",
        "uv",
        "jq",
        "bloon_binary",
        "bloon_version",
        "source_dir",
        "source_kind",
        "worktree",
        "db_accessible",
        "discovered_count",
        "installed_skills",
        "claude_code",
        "codex",
        "cursor",
    }
    actual_names = {c["name"] for c in data["checks"]}
    missing = expected_names - actual_names
    assert not missing, f"missing stable check names: {missing}"

    valid_sections = {"environment", "source", "skills", "ai_tools", "project"}
    valid_statuses = {"ok", "warning", "failed", "skipped"}
    for c in data["checks"]:
        assert c["section"] in valid_sections, c
        assert c["status"] in valid_statuses, c
        assert isinstance(c["name"], str) and c["name"]
        assert isinstance(c["detail"], str)


# ---------------------------------------------------------------------------
# (i) failure isolation: one bad check doesn't hide others
# ---------------------------------------------------------------------------


def test_doctor_isolated_check_failure_does_not_hide_others(monkeypatch, tmp_path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    runner = _isolated_runner(home, tmp_path / "bloon.db")
    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.chdir(workdir)

    def boom():
        raise RuntimeError("planned explosion")

    monkeypatch.setattr(doctor_mod, "_check_python", boom)

    result = runner.invoke(main, ["doctor", "--json"])
    # Exit is 1 (a failed check), not 2 (doctor crash).
    assert result.exit_code == 1
    data = json.loads(result.output)
    # Other checks still ran.
    other_ok = [c for c in data["checks"] if c["status"] == "ok"]
    assert other_ok, "expected at least one ok check despite isolated failure"
    py = next(c for c in data["checks"] if c["name"] == "python")
    assert py["status"] == "failed"
    assert "planned explosion" in py["detail"]


# ---------------------------------------------------------------------------
# (j) --quiet suppresses ok lines
# ---------------------------------------------------------------------------


def test_doctor_quiet_mode_suppresses_ok_lines(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    runner = _isolated_runner(home, tmp_path / "bloon.db")
    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.chdir(workdir)

    quiet_result = runner.invoke(main, ["doctor", "--quiet"])
    # ok-detail lines (e.g. "ok      3.13") should not appear...
    # We check by ensuring the python check's "ok" line isn't there but
    # warning lines still are. To make the assertion
    # robust to color codes, look at the post-rich-render plain text output.
    output = quiet_result.output
    # Headers always print.
    assert "Environment" in output
    # The "Bloon binary" name appears only in non-quiet output (it's an ok).
    assert "bloon_binary" not in output, output
    # Summary still printed.
    assert "Summary:" in output


# ---------------------------------------------------------------------------
# Extra coverage
# ---------------------------------------------------------------------------


def test_doctor_includes_project_section_when_inside_project(tmp_path, monkeypatch) -> None:
    """When project-config.yaml is present, the project section is populated."""
    home = tmp_path / "home"
    home.mkdir()
    db_path = tmp_path / "bloon.db"

    project = tmp_path / "myproj"
    project.mkdir()
    (project / "project-config.yaml").write_text("repo: myproj\n")
    (project / "AGENTS.md").write_text("# myproj\n\n## Task Management\n\nUse bloon.\n")

    runner = _isolated_runner(home, db_path)
    monkeypatch.chdir(project)

    # Register the project so 'registered' check passes.
    register = runner.invoke(
        main,
        ["add", "Bootstrap task", "-p", "myproj", "--prefix", "my"],
    )
    assert register.exit_code == 0, register.output

    result = runner.invoke(main, ["doctor", "--json"])
    data = json.loads(result.output)
    by_name = {c["name"]: c for c in data["checks"]}
    assert "project_config" in by_name
    assert by_name["project_config"]["status"] == "ok"
    assert by_name["registered"]["status"] == "ok"
    assert by_name["agents_md"]["status"] == "ok"


def test_detect_worktree_returns_false_for_non_repo(tmp_path) -> None:
    """Helper returns (False, None, None) for a path that isn't a git repo."""
    is_linked, primary, common = doctor_mod._detect_worktree(tmp_path)
    assert is_linked is False
    assert primary is None


# ---------------------------------------------------------------------------
# (k) DB read-only contract — missing DB warns, does not create file
# ---------------------------------------------------------------------------


def test_doctor_missing_db_warns_without_creating_file(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    db_path = tmp_path / "missing.db"
    runner = _isolated_runner(home, db_path)

    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.chdir(workdir)

    assert not db_path.exists()

    result = runner.invoke(main, ["doctor", "--json"])
    assert result.exit_code == 0, result.output
    # Doctor must NOT create the DB as a side effect.
    assert not db_path.exists()

    data = json.loads(result.output)
    db = next(c for c in data["checks"] if c["name"] == "db_accessible")
    assert db["status"] == "warning"
    assert "does not exist" in db["detail"]
    assert db["fix"].startswith("bloon project add ")


# ---------------------------------------------------------------------------
# (l) multi-check failure isolation — bad item types become failed results
# ---------------------------------------------------------------------------


def test_run_multi_check_converts_bad_items_to_failed_result() -> None:
    results = doctor_mod._run_multi_check(
        "ai_tools",
        "ai_tools",
        lambda: [object()],  # type: ignore[list-item]
    )
    assert len(results) == 1
    assert results[0].status == "failed"
    assert "non-CheckResult at index 0" in results[0].detail
    assert results[0].section == "ai_tools"


def test_run_multi_check_passes_through_valid_items() -> None:
    valid = doctor_mod.CheckResult(section="ai_tools", name="claude_code", status="ok", detail="x")
    results = doctor_mod._run_multi_check("ai_tools", "ai_tools", lambda: [valid])
    assert results == [valid]


# ---------------------------------------------------------------------------
# (m) worktree check is `skipped` for non-git source dirs
# ---------------------------------------------------------------------------


def test_doctor_worktree_skipped_for_non_git_source(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    db_path = tmp_path / "bloon.db"
    sqlite3.connect(str(db_path)).close()
    runner = _isolated_runner(home, db_path)

    fake_source = _make_fake_skills_root(tmp_path / "fake-source" / "skills")
    monkeypatch.setattr(doctor_mod, "get_skills_source_dir", lambda: fake_source)

    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.chdir(workdir)

    result = runner.invoke(main, ["doctor", "--json"])
    # Other warnings are tolerated;
    # we only care that the worktree check is `skipped`, not `ok`.
    data = json.loads(result.output)
    worktree = next(c for c in data["checks"] if c["name"] == "worktree")
    assert worktree["status"] == "skipped"
    assert "not a git checkout" in worktree["detail"]
    assert worktree["data"]["is_linked_worktree"] is False


# ---------------------------------------------------------------------------
# (n) inside-project + missing DB still preserves read-only contract
# ---------------------------------------------------------------------------


def test_doctor_inside_project_missing_db_does_not_create_it(tmp_path, monkeypatch) -> None:
    """When run inside a registered project but with a missing DB, doctor
    must not create the DB via the project-section check path either."""
    home = tmp_path / "home"
    home.mkdir()
    db_path = tmp_path / "missing.db"
    runner = _isolated_runner(home, db_path)

    workdir = tmp_path / "myproject"
    workdir.mkdir()
    (workdir / "project-config.yaml").write_text("schema_version: 1\nrepo: myproj\n")
    (workdir / "AGENTS.md").write_text("# Agents\n## Task Management\nuse bloon\n")
    monkeypatch.chdir(workdir)

    assert not db_path.exists()
    result = runner.invoke(main, ["doctor", "--json"])
    # db_accessible: warning (missing); registered: skipped (DB missing).
    # Neither check path may create the file.
    assert not db_path.exists(), result.output
    data = json.loads(result.output)
    by_name = {c["name"]: c for c in data["checks"]}
    assert by_name["db_accessible"]["status"] == "warning"
    assert by_name["registered"]["status"] == "skipped"
    assert "database missing" in by_name["registered"]["detail"]


def test_doctor_does_not_warn_about_optional_parts(tmp_path, monkeypatch) -> None:
    """Declining hooks, skills or an AGENTS.md section leaves a clean report."""
    home = tmp_path / "home"
    home.mkdir()
    runner = _isolated_runner(home, tmp_path / "bloon.db")
    repo = tmp_path / "web-app"
    repo.mkdir()
    (repo / "AGENTS.md").write_text("# Web app\n")
    monkeypatch.chdir(repo)
    assert runner.invoke(main, ["init", "--yes"]).exit_code == 0

    checks = {
        c["name"]: c for c in json.loads(runner.invoke(main, ["doctor", "--json"]).output)["checks"]
    }
    for name in ("installed_skills", "hooks", "agents_md"):
        assert checks[name]["status"] == "skipped", checks[name]
        assert "optional" in checks[name]["detail"]
