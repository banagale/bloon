"""Tests for `bloon skills` CLI commands."""

import json
import os
import re
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.cli.skills import (
    MARKER,
    discover_skills,
    get_skills_source_dir,
    install_entry,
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
# Install: where skills go
# ---------------------------------------------------------------------------


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A throwaway home for someone who has Claude Code."""
    path = tmp_path / "home"
    (path / ".claude").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(path))
    return path


def _run(*args, code=0):
    result = CliRunner().invoke(main, ["skills", *map(str, args), "--json"])
    assert result.exit_code == code, result.output
    return json.loads(result.output)


def _statuses(data):
    return {
        (Path(a["target"]).parent.parent.name, a["skill"]): a["status"] for a in data["actions"]
    }


SOURCE = get_skills_source_dir()
ALL = {s["name"] for s in discover_skills(SOURCE)}


def test_list_gives_the_folder_of_each_skill():
    data = _run("list")
    assert {s["name"] for s in data["skills"]} == ALL
    assert all((Path(s["path"]) / "SKILL.md").is_file() for s in data["skills"])


def test_install_adds_entries_to_an_existing_agents_folder(home):
    """A real ~/.agents/skills holding other skills is the normal case, not an error."""
    mine = home / ".agents" / "skills" / "my-skill"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text("mine")

    data = _run("install")

    assert data["ok"] is True
    assert set(_statuses(data).values()) == {"created"}
    for folder in (home / ".claude" / "skills", home / ".agents" / "skills"):
        assert not folder.is_symlink()
        for name in ALL:
            assert (folder / name).is_symlink()
            assert (folder / name).resolve() == SOURCE / name
    assert (mine / "SKILL.md").read_text() == "mine"
    assert not (home / ".codex").exists()


def test_install_without_claude_code_leaves_no_claude_folder(home):
    (home / ".claude").rmdir()
    data = _run("install", "bloon")
    assert data["dirs"] == [str(home / ".agents" / "skills")]
    assert not (home / ".claude").exists()


@pytest.mark.parametrize("linked", [".claude", ".agents"])
def test_install_treats_linked_folders_as_one(home, linked):
    """Either folder may be a link to the other, even before the real one exists."""
    real = home / (".agents" if linked == ".claude" else ".claude") / "skills"
    link = home / linked / "skills"
    link.parent.mkdir(exist_ok=True)
    link.symlink_to(real)

    data = _run("install", "bloon", "start")

    assert len(data["actions"]) == 2
    assert link.is_symlink()
    assert {p.name for p in real.iterdir()} == {"bloon", "start"}
    assert set(_statuses(_run("install", "bloon", "start")).values()) == {"ok"}
    assert {r["state"] for r in _run("status")["dirs"][0]["skills"]} == {"linked", "missing"}


def test_install_only_the_named_skills(home):
    data = _run("install", "/bloon", "$start", "bloon")
    assert [s["name"] for s in data["skills"]] == ["bloon", "start"]
    assert {p.name for p in (home / ".agents" / "skills").iterdir()} == {"bloon", "start"}


def test_install_refuses_an_unknown_name(home):
    result = CliRunner().invoke(main, ["skills", "install", "bloon", "nope"])
    assert result.exit_code == 2
    assert "nope" in result.output and "bloon-resume" in result.output
    assert not (home / ".agents").exists()


def test_install_dir_replaces_the_defaults(home, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _run("install", "bloon", "--dir", "one/skills", "--dir", tmp_path / "two")
    assert (tmp_path / "one" / "skills" / "bloon").resolve() == SOURCE / "bloon"
    assert (tmp_path / "two" / "bloon").is_symlink()
    assert not (home / ".agents").exists()


def test_dry_run_changes_nothing(home):
    data = _run("install", "--dry-run")
    assert set(_statuses(data).values()) == {"created"}
    assert list(home.iterdir()) == [home / ".claude"]
    assert not list((home / ".claude").iterdir())


# ---------------------------------------------------------------------------
# Install: the user's own skills
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("force", [[], ["--force"]])
def test_install_never_replaces_a_users_own_skill(home, force):
    folder = home / ".claude" / "skills"
    (folder / "start").mkdir(parents=True)
    (folder / "start" / "SKILL.md").write_text("mine")
    (folder / "triage").write_text("a file of mine")

    data = _run("install", *force, "--dir", folder, code=1)

    statuses = _statuses(data)
    assert {n for (_, n), s in statuses.items() if s == "blocked"} == {"start", "triage"}
    assert {n for (_, n), s in statuses.items() if s == "created"} == ALL - {"start", "triage"}
    assert (folder / "start" / "SKILL.md").read_text() == "mine"
    assert (folder / "triage").read_text() == "a file of mine"


def test_install_leaves_a_users_own_link_unless_forced(home, tmp_path):
    mine = tmp_path / "dotfiles" / "skills" / "start"
    mine.mkdir(parents=True)
    folder = home / ".claude" / "skills"
    folder.mkdir()
    (folder / "start").symlink_to(mine)

    data = _run("install", "start", "--dir", folder, code=1)
    assert "--force" in data["actions"][0]["note"]
    assert (folder / "start").resolve() == mine

    _run("install", "start", "--dir", folder, "--force")
    assert (folder / "start").resolve() == SOURCE / "start"
    assert mine.is_dir()


def test_blocked_message_says_the_rest_work(home):
    folder = home / ".agents" / "skills"
    (folder / "start").mkdir(parents=True)
    result = CliRunner().invoke(main, ["skills", "install", "start", "bloon", "--dir", str(folder)])
    assert result.exit_code == 1
    assert "1 done, 1 left out" in result.output
    assert "mv " not in result.output


# ---------------------------------------------------------------------------
# Links from other bloon installs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("exists", [True, False])
def test_install_repoints_a_link_from_another_bloon(home, tmp_path, exists):
    other = tmp_path / "site-packages" / "bloon"
    if exists:
        (other / "cli").mkdir(parents=True)
        (other / "cli" / "skills.py").touch()
        (other / "skills" / "start").mkdir(parents=True)
    folder = home / ".agents" / "skills"
    folder.mkdir(parents=True)
    (folder / "start").symlink_to(other / "skills" / "start")

    states = {r["name"]: r["state"] for r in _run("status", "--dir", folder)["dirs"][0]["skills"]}
    assert states["start"] == "stale-link"
    data = _run("install", "start", "--dir", folder)
    assert data["actions"][0]["status"] == "updated"
    assert (folder / "start").resolve() == SOURCE / "start"


def test_install_removes_skills_bloon_no_longer_ships(home, tmp_path):
    folder = home / ".agents" / "skills"
    folder.mkdir(parents=True)
    (folder / "retired").symlink_to(tmp_path / "bloon" / "skills" / "retired")
    (folder / "broken").symlink_to(tmp_path / "elsewhere" / "broken")

    states = {r["name"]: r["state"] for r in _run("status", "--dir", folder)["dirs"][0]["skills"]}
    assert states["retired"] == "retired" and "broken" not in states
    data = _run("install", "bloon", "--dir", folder)
    assert _statuses(data)[(".agents", "retired")] == "removed"
    assert {p.name for p in folder.iterdir()} == {"bloon", "broken"}


def test_install_reports_a_filesystem_error(home, monkeypatch):
    def boom(self, *args, **kwargs):
        raise OSError("links are not supported here")

    monkeypatch.setattr(Path, "symlink_to", boom)
    data = _run("install", "bloon", code=1)
    assert {a["status"] for a in data["actions"]} == {"error"}
    assert "not supported" in data["actions"][0]["note"]


# ---------------------------------------------------------------------------
# Copies
# ---------------------------------------------------------------------------


def test_copy_writes_real_files_whose_links_all_resolve(home, tmp_path):
    folder = tmp_path / "copies"
    _run("install", "bloon", "start", "--copy", "--dir", folder)

    links = 0
    for page in folder.rglob("*.md"):
        assert not page.is_symlink()
        for link in re.findall(r"\]\(([^)\s#]+)", page.read_text()):
            links += 1
            if link.startswith("https://github.com/banagale/bloon/blob/v"):
                path = link.split("/blob/", 1)[1].split("/", 1)[1]
                assert (SOURCE.parent / path).exists(), link
            elif "://" not in link:
                resolved = Path(os.path.normpath(page.parent / link))
                assert resolved.exists() and resolved.is_relative_to(folder), link
    assert links > 10
    assert "](../start/SKILL.md)" in (folder / "bloon" / "SKILL.md").read_text()


def test_copy_is_refreshed_as_a_copy(home, tmp_path):
    folder = tmp_path / "copies"
    _run("install", "bloon", "--copy", "--dir", folder)
    assert _run("install", "bloon", "--dir", folder)["actions"][0]["status"] == "ok"

    marker = folder / "bloon" / MARKER
    old = json.loads(marker.read_text())
    marker.write_text(json.dumps({**old, "source": "from an older version"}))
    states = _run("status", "--dir", folder)["dirs"][0]["skills"]
    assert next(r["state"] for r in states if r["name"] == "bloon") == "stale-copy"

    assert _run("install", "bloon", "--dir", folder)["actions"][0]["status"] == "updated"
    assert not (folder / "bloon").is_symlink()
    assert json.loads(marker.read_text()) == old


def test_an_edited_copy_is_kept_unless_forced(home, tmp_path):
    folder = tmp_path / "copies"
    _run("install", "bloon", "--copy", "--dir", folder)
    page = folder / "bloon" / "SKILL.md"
    original = page.read_text()
    page.write_text("edited")

    assert _run("install", "bloon", "--dir", folder, code=1)["actions"][0]["status"] == "blocked"
    assert _run("uninstall", "bloon", "--dir", folder)["actions"][0]["status"] == "skipped"
    assert page.read_text() == "edited"
    assert _run("install", "bloon", "--dir", folder, "--force")["ok"] is True
    assert page.read_text() == original


def test_copy_failure_keeps_the_current_entry(tmp_path, monkeypatch):
    target = tmp_path / "skills" / "bloon"
    assert install_entry(target, SOURCE / "bloon").status == "created"

    def boom(self, *args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_bytes", boom)
    assert install_entry(target, SOURCE / "bloon", copy=True).status == "error"
    assert target.resolve() == SOURCE / "bloon"


# ---------------------------------------------------------------------------
# Uninstall
# ---------------------------------------------------------------------------


def test_uninstall_removes_only_what_bloon_installed(home, tmp_path):
    folder = home / ".agents" / "skills"
    (folder / "start").mkdir(parents=True)
    (folder / "ready").symlink_to(tmp_path)
    _run("install", "bloon", "triage")
    _run("install", "tdd", "--copy")

    dry = _run("uninstall", "--dry-run")
    assert _statuses(dry)[(".agents", "bloon")] == "removed"
    assert (folder / "bloon").exists()

    statuses = _statuses(_run("uninstall"))
    assert statuses[(".agents", "tdd")] == statuses[(".claude", "bloon")] == "removed"
    assert statuses[(".agents", "start")] == statuses[(".agents", "ready")] == "skipped"
    assert {p.name for p in folder.iterdir()} == {"start", "ready"}
    assert (home / ".claude" / "skills").is_dir()


def test_uninstall_never_deletes_the_bundled_skills(home):
    """A skills folder that is a link to bloon's own folder holds the originals."""
    folder = home / ".agents" / "skills"
    folder.parent.mkdir()
    folder.symlink_to(SOURCE)
    assert _statuses(_run("install", "bloon", "--dir", folder)) == {(".agents", "bloon"): "ok"}
    assert _run("uninstall", "bloon", "--dir", folder)["actions"][0]["status"] == "skipped"
    assert (SOURCE / "bloon" / "SKILL.md").is_file()


# ---------------------------------------------------------------------------
# Discovery of odd files
# ---------------------------------------------------------------------------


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
