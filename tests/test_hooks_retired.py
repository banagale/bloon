"""bl-662: the prompt-detect hook is retired, and `hooks install` removes it."""

import json
from pathlib import Path

from click.testing import CliRunner

from bloon.cli import main
from bloon.cli.hooks import (
    HOOK_FILES,
    generate_settings_for_source_hooks,
    is_bloon_hook_command,
    is_retired_bloon_hook_command,
    merge_settings,
)

RETIRED_PROMPT_CMD = "/bin/bash /tmp/example/bloon/hooks/bloon-prompt-detect.sh"
OTHER_PROMPT_CMD = "/bin/bash /tmp/example/other-prompt-hook.sh"


def _commands(settings: dict, hook_type: str) -> list[str]:
    return [h["command"] for e in settings["hooks"][hook_type] for h in e["hooks"]]


def test_prompt_detect_hook_is_not_generated_or_listed():
    settings = generate_settings_for_source_hooks(Path("/tmp/example/hooks"))
    assert "UserPromptSubmit" not in settings["hooks"]
    assert "bloon-prompt-detect.sh" not in json.dumps(settings)
    assert "bloon-prompt-detect.sh" not in HOOK_FILES

    result = CliRunner().invoke(main, ["hooks", "list", "--json"])
    assert result.exit_code == 0, result.output
    assert "bloon-prompt-detect.sh" not in [h["name"] for h in json.loads(result.output)]


def test_retired_hook_command_still_counts_as_bloon_owned():
    assert is_bloon_hook_command(RETIRED_PROMPT_CMD) is True
    assert is_retired_bloon_hook_command(RETIRED_PROMPT_CMD) is True
    assert is_retired_bloon_hook_command("/bin/bash /x/bloon-session-start.sh") is False
    assert is_retired_bloon_hook_command(OTHER_PROMPT_CMD) is False


def test_merge_settings_removes_bloon_handlers_for_types_no_longer_generated():
    """A bloon handler under a hook type the generator dropped is uninstalled.

    Handlers that are not bloon's stay, in that type and in others.
    """
    target = {
        "hooks": {
            "UserPromptSubmit": [
                {"hooks": [{"type": "command", "command": RETIRED_PROMPT_CMD}]},
                {"hooks": [{"type": "command", "command": OTHER_PROMPT_CMD}]},
            ],
            "Notification": [
                {
                    "hooks": [
                        {"type": "command", "command": "/bin/bash /old/bloon-session-wrap.sh"},
                        {"type": "command", "command": "/usr/local/bin/notify-example"},
                    ]
                }
            ],
        }
    }
    source = generate_settings_for_source_hooks(Path("/tmp/example/hooks"))
    merged = merge_settings(target, source, replace_bloon_hooks=True)

    assert _commands(merged, "UserPromptSubmit") == [OTHER_PROMPT_CMD]
    assert _commands(merged, "Notification") == ["/usr/local/bin/notify-example"]
    assert "SessionStart" in merged["hooks"]
    # Input is not mutated.
    assert _commands(target, "UserPromptSubmit") == [RETIRED_PROMPT_CMD, OTHER_PROMPT_CMD]


def test_merge_settings_drops_hook_type_left_empty():
    target = {
        "hooks": {
            "UserPromptSubmit": [{"hooks": [{"type": "command", "command": RETIRED_PROMPT_CMD}]}]
        }
    }
    merged = merge_settings(target, generate_settings_for_source_hooks(Path("/tmp/example")))
    assert "UserPromptSubmit" not in merged["hooks"]


def test_merge_settings_without_replace_keeps_old_types():
    target = {
        "hooks": {
            "UserPromptSubmit": [{"hooks": [{"type": "command", "command": RETIRED_PROMPT_CMD}]}]
        }
    }
    merged = merge_settings(
        target,
        generate_settings_for_source_hooks(Path("/tmp/example")),
        replace_bloon_hooks=False,
    )
    assert _commands(merged, "UserPromptSubmit") == [RETIRED_PROMPT_CMD]


def test_hooks_install_removes_installed_prompt_detect_handler(tmp_path, monkeypatch):
    """`bloon hooks install` cleans up an old UserPromptSubmit prompt-detect entry."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    work = tmp_path / "work"
    claude_dir = work / ".claude"
    claude_dir.mkdir(parents=True)
    monkeypatch.chdir(work)
    (claude_dir / "settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "UserPromptSubmit": [
                        {"hooks": [{"type": "command", "command": RETIRED_PROMPT_CMD}]},
                        {"hooks": [{"type": "command", "command": OTHER_PROMPT_CMD}]},
                    ]
                }
            }
        )
    )
    runner = CliRunner()

    before = json.loads(runner.invoke(main, ["hooks", "status", "--json"]).output)
    assert before["project"]["retired_hooks"] == [
        {"type": "UserPromptSubmit", "command": RETIRED_PROMPT_CMD}
    ]
    assert before["project"]["hooks_count"] == 0
    check = json.loads(runner.invoke(main, ["hooks", "check", "--json"]).output)
    assert "Project settings still run a retired bloon hook" in check["issues"]
    human = runner.invoke(main, ["hooks", "status"])
    assert "bloon-prompt-detect.sh" in human.output

    result = runner.invoke(main, ["hooks", "install", "--project"])
    assert result.exit_code == 0, result.output

    settings = json.loads((claude_dir / "settings.json").read_text())
    assert "bloon-prompt-detect.sh" not in json.dumps(settings)
    assert _commands(settings, "UserPromptSubmit") == [OTHER_PROMPT_CMD]

    after = json.loads(runner.invoke(main, ["hooks", "status", "--json"]).output)
    assert after["project"]["retired_hooks"] == []
    assert after["project"]["hooks_count"] > 0
    check = json.loads(runner.invoke(main, ["hooks", "check", "--json"]).output)
    assert not any("retired" in issue for issue in check["issues"])
