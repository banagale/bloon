"""Behavioral tests for the repository post-merge reinstall hook."""

import json
import os
import subprocess
from pathlib import Path

HOOK = Path(__file__).parents[1] / ".githooks" / "post-merge"


def _run_hook(
    tmp_path: Path,
    *,
    valt_source: Path | None = None,
    cloud: bool = False,
    uv_on_path: bool = True,
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_repo = tmp_path / "project"
    fake_repo.mkdir()
    tool_root = tmp_path / "tools"
    args_file = tmp_path / "uv-install-args"
    home = tmp_path / "home"
    home.mkdir()

    git_script = fake_bin / "git"
    git_script.write_text(
        "#!/bin/bash\n"
        'if [[ "$*" == "rev-parse --abbrev-ref HEAD" ]]; then echo main; '
        'elif [[ "$*" == "rev-parse --show-toplevel" ]]; then echo "$FAKE_REPO"; '
        "else exit 2; fi\n"
    )
    uv_script = fake_bin / "uv" if uv_on_path else home / ".local" / "bin" / "uv"
    uv_script.parent.mkdir(parents=True, exist_ok=True)
    uv_script.write_text(
        "#!/bin/bash\n"
        'if [[ "$*" == "tool dir" ]]; then echo "$FAKE_TOOL_ROOT"; exit 0; fi\n'
        'if [[ "$1 $2" == "tool install" ]]; then printf "%s\\n" "${@:3}" > "$ARGS_FILE"; '
        "exit 0; fi\n"
        "exit 2\n"
    )
    git_script.chmod(0o755)
    uv_script.chmod(0o755)

    if cloud:
        config = home / ".config" / "bloon" / "cloud.json"
        config.parent.mkdir(parents=True)
        config.write_text("{}")

    env = {
        **os.environ,
        "PATH": f"{fake_bin}:/usr/bin:/bin",
        "HOME": str(home),
        "FAKE_REPO": str(fake_repo),
        "FAKE_TOOL_ROOT": str(tool_root),
        "ARGS_FILE": str(args_file),
    }
    if valt_source is not None:
        env["BLOON_VALT_PATH"] = str(valt_source)

    result = subprocess.run(
        [str(HOOK)],
        cwd=fake_repo,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    args = args_file.read_text().splitlines() if args_file.exists() else []
    return result, args


def test_post_merge_preserves_explicit_valt_source(tmp_path):
    valt_source = tmp_path / "valt"
    valt_source.mkdir()
    (valt_source / "pyproject.toml").write_text('[project]\nname = "valt"\n')

    _, args = _run_hook(tmp_path, valt_source=valt_source)

    assert args[-2:] == ["--with-editable", str(valt_source)]


def test_post_merge_recovers_installed_valt_source(tmp_path):
    valt_source = tmp_path / "valt"
    valt_source.mkdir()
    (valt_source / "pyproject.toml").write_text('[project]\nname = "valt"\n')
    dist_info = (
        tmp_path
        / "tools"
        / "bloon"
        / "lib"
        / "python3.13"
        / "site-packages"
        / "valt-0.1.0.dist-info"
    )
    dist_info.mkdir(parents=True)
    (dist_info / "direct_url.json").write_text(json.dumps({"url": valt_source.as_uri()}))

    _, args = _run_hook(tmp_path)

    assert args[-2:] == ["--with-editable", str(valt_source)]


def test_post_merge_repairs_cloud_install_from_sibling_checkout(tmp_path):
    valt_source = tmp_path / "valt"
    valt_source.mkdir()
    (valt_source / "pyproject.toml").write_text('[project]\nname = "valt"\n')

    _, args = _run_hook(tmp_path, cloud=True)

    assert args[-2:] == ["--with-editable", str(valt_source)]


def test_post_merge_does_not_strip_configured_cloud_without_valt_source(tmp_path):
    result, args = _run_hook(tmp_path, cloud=True)

    assert args == []
    assert "bloon was not reinstalled" in result.stdout


def test_post_merge_rejects_invalid_explicit_valt_source(tmp_path):
    missing_source = tmp_path / "missing-valt"

    result, args = _run_hook(tmp_path, valt_source=missing_source)

    assert args == []
    assert f"valt source is unavailable at {missing_source}" in result.stdout


def test_post_merge_repairs_stale_installed_source_from_sibling(tmp_path):
    sibling_source = tmp_path / "valt"
    sibling_source.mkdir()
    (sibling_source / "pyproject.toml").write_text('[project]\nname = "valt"\n')
    dist_info = (
        tmp_path
        / "tools"
        / "bloon"
        / "lib"
        / "python3.13"
        / "site-packages"
        / "valt-0.1.0.dist-info"
    )
    dist_info.mkdir(parents=True)
    stale_source = tmp_path / "moved-valt"
    (dist_info / "direct_url.json").write_text(json.dumps({"url": stale_source.as_uri()}))

    _, args = _run_hook(tmp_path)

    assert args[-2:] == ["--with-editable", str(sibling_source)]


def test_post_merge_finds_uv_outside_non_login_path(tmp_path):
    valt_source = tmp_path / "valt"
    valt_source.mkdir()
    (valt_source / "pyproject.toml").write_text('[project]\nname = "valt"\n')

    _, args = _run_hook(tmp_path, valt_source=valt_source, uv_on_path=False)

    assert args[-2:] == ["--with-editable", str(valt_source)]
