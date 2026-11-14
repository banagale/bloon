"""The checkpoint hook must log one clean note even for multi-line commands."""

import json
import os
import subprocess
import tempfile
from pathlib import Path

HOOKS = Path(__file__).resolve().parent.parent / "src" / "bloon" / "hooks"


def _run_hook(command: str) -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        root = tmpdir / "work"
        root.mkdir()
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        state = tmpdir / "state"
        env = {**os.environ, "XDG_STATE_HOME": str(state), "MACHINE_NAME": "test-machine"}
        cache = subprocess.run(
            [
                "bash",
                "-c",
                f'source "{HOOKS}/bloon-focus-lib.sh"; '
                f'bloon_focus_cache_path "$(bloon_focus_root "{root}")"',
            ],
            env=env,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        Path(cache).parent.mkdir(parents=True, exist_ok=True)
        Path(cache).write_text("pd-1\nExample focus\n")

        bindir = tmpdir / "bin"
        bindir.mkdir()
        log = tmpdir / "calls.jsonl"
        stub = bindir / "bloon"
        stub.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        )
        stub.chmod(0o755)
        env["PATH"] = f"{bindir}:{env['PATH']}"

        payload = {
            "session_id": "s-1",
            "tool_name": "Bash",
            "cwd": str(root),
            "tool_input": {"command": command},
        }
        subprocess.run(
            ["bash", str(HOOKS / "bloon-checkpoint.sh")],
            input=json.dumps(payload),
            env=env,
            check=True,
            text=True,
        )
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text().splitlines()]


def _comment_calls(calls: list[list[str]]) -> list[list[str]]:
    return [c for c in calls if c and c[0] == "comment"]


def test_multiline_done_logs_single_task_id():
    command = 'bloon done pd-2 --note "first line\nsecond line of the note\nthird line"'
    comments = _comment_calls(_run_hook(command))
    assert comments == [["comment", "pd-1", "[Checkpoint] Completed task: pd-2"]]


def test_done_after_other_commands_uses_the_done_line():
    command = "cd /tmp/example && git status\nbloon done pd-3 --note done"
    comments = _comment_calls(_run_hook(command))
    assert comments == [["comment", "pd-1", "[Checkpoint] Completed task: pd-3"]]


def test_multiline_state_change_logs_only_matching_line():
    command = 'bloon block pd-4 --by "waiting on vendor"\necho finished'
    comments = _comment_calls(_run_hook(command))
    expected = '[Checkpoint] Task state change: bloon block pd-4 --by "waiting on vendor"'
    assert comments == [["comment", "pd-1", expected]]
