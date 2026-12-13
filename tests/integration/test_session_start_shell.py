"""Exercise the packaged SessionStart handler with controlled dependencies."""

import json
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from bloon.cli.hooks import get_hook_version, get_hooks_source_dir

HOOK_TIMEOUT = 30
FALLBACK = "Bloon startup context unavailable."
VALID_CONTEXT = "Session example-session; bloon session list --all --json\nNo focused task."


@pytest.fixture
def shell_probe(tmp_path):
    jq = shutil.which("jq")
    if jq is None:
        pytest.skip("jq is required by the SessionStart shell contract")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    jq_path = bin_dir / "jq"
    jq_path.symlink_to(jq)
    cli = bin_dir / "bloon"
    cli.write_text(
        """#!/bin/bash
printf '%s %s\\n' "$1" "$2" >> "$CALL_LOG"
case "$1 $2" in
    "hook session-start")
        printf '%s\\0' "$@" >> "$PROJECTION_LOG"
        printf '%s' "$PRODUCER_RESPONSE"
        exit "$PRODUCER_EXIT"
        ;;
    "hooks check") printf '%s\\n' "$CHECK_RESPONSE" ;;
esac
"""
    )
    cli.chmod(0o755)
    session_id = "example-session"
    payload = {"session_id": session_id, "cwd": str(tmp_path)}
    projection = {
        "ok": True,
        "session_id": session_id,
        "task_id": None,
        "session_started": True,
        "startup_context": VALID_CONTEXT,
    }
    exports = tmp_path / "claude env"
    projection_log = tmp_path / "producer.log"
    call_log = tmp_path / "calls.log"
    hook = get_hooks_source_dir() / "bloon-session-start.sh"
    check = {
        "hook_version": get_hook_version(hook),
        "project": {"invalid_paths": [], "stale_paths": []},
        "global": {"invalid_paths": [], "stale_paths": []},
    }
    env = {
        "PATH": str(bin_dir),
        "HOME": str(tmp_path),
        "BLOON_DB_PATH": str(tmp_path / "test.db"),
        "BLOON_CONFIG_PATH": str(tmp_path / "config.yaml"),
        "CLAUDE_ENV_FILE": str(exports),
        "PRODUCER_EXIT": "0",
        "PROJECTION_LOG": str(projection_log),
        "CALL_LOG": str(call_log),
    }

    def run(label, *, stdin=None, response=None):
        result = subprocess.run(
            ["/bin/bash", str(hook)],
            env={
                **env,
                "PRODUCER_RESPONSE": json.dumps(projection) if response is None else response,
                "CHECK_RESPONSE": json.dumps(check),
            },
            cwd=tmp_path,
            input=json.dumps(payload) if stdin is None else stdin,
            capture_output=True,
            check=True,
            text=True,
            timeout=HOOK_TIMEOUT,
        )
        assert result.stderr == ""
        context = json.loads(result.stdout)["hookSpecificOutput"]
        assert context["hookEventName"] == "SessionStart"
        byte_count = int(
            subprocess.check_output(
                [jq, ".hookSpecificOutput.additionalContext | utf8bytelength"],
                input=result.stdout,
                text=True,
                timeout=HOOK_TIMEOUT,
            )
        )
        assert 0 < byte_count <= 700
        print(f"{label}: {byte_count} decoded bytes")
        return context["additionalContext"]

    return SimpleNamespace(
        cli=cli,
        jq=jq_path,
        payload=payload,
        projection=projection,
        check=check,
        env=env,
        exports=exports,
        projection_log=projection_log,
        call_log=call_log,
        run=run,
    )


@pytest.mark.parametrize("missing", ["jq", "cli"])
def test_shell_falls_back_when_dependency_is_missing(shell_probe, missing):
    getattr(shell_probe, missing).unlink()
    assert shell_probe.run(f"missing {missing}") == FALLBACK
    assert not shell_probe.projection_log.exists()
    assert not shell_probe.exports.exists()


@pytest.mark.parametrize(
    "bad_input",
    ["{", "[]", '{"session_id":1}', '{"session_id":"example"}', '{"session_id":"a\\u0000b"}'],
)
def test_shell_rejects_invalid_hook_input(shell_probe, bad_input):
    assert shell_probe.run("invalid hook input", stdin=bad_input) == FALLBACK
    assert not shell_probe.projection_log.exists()
    assert not shell_probe.exports.exists()


def test_shell_rejects_multiple_hook_inputs_and_invalid_paths(shell_probe):
    valid = json.dumps(shell_probe.payload)
    assert shell_probe.run("multiple hook inputs", stdin=f"{valid}\n{valid}") == FALLBACK
    shell_probe.payload["cwd"] += "/missing"
    assert shell_probe.run("missing cwd") == FALLBACK
    assert not shell_probe.projection_log.exists()


@pytest.mark.parametrize(
    "failure",
    [
        "nonzero",
        "malformed",
        "multiple",
        "legacy",
        "ok-false",
        "mismatched-session",
        "missing-task",
        "invalid-task",
        "invalid-registration",
        "oversize",
    ],
)
def test_shell_rejects_invalid_producer_output(shell_probe, failure):
    projection = shell_probe.projection
    response = None
    if failure == "nonzero":
        shell_probe.env["PRODUCER_EXIT"] = "17"
    elif failure == "malformed":
        response = "unexpected output"
    elif failure == "multiple":
        response = f"{json.dumps(projection)}\n{json.dumps(projection)}"
    elif failure == "legacy":
        projection.pop("startup_context")
    elif failure == "ok-false":
        projection["ok"] = False
    elif failure == "mismatched-session":
        projection["session_id"] = "different-session"
    elif failure == "missing-task":
        projection.pop("task_id")
    elif failure == "invalid-task":
        projection["task_id"] = True
    elif failure == "invalid-registration":
        projection["session_started"] = "true"
    else:
        projection["startup_context"] = "界" * 213 + "xx"

    assert shell_probe.run(f"producer {failure}", response=response) == FALLBACK
    call = shell_probe.projection_log.read_bytes().split(b"\0")
    assert call[:2] == [b"hook", b"session-start"]
    assert call[-3:] == [b"--startup-context", b"--json", b""]
    assert call.count(b"session-start") == 1
    assert not shell_probe.exports.exists()
    _assert_only_startup_calls(shell_probe.call_log)


def test_shell_uses_literal_envelope_when_rendering_fails(shell_probe):
    original = str(shell_probe.jq.resolve())
    shell_probe.jq.unlink()
    shell_probe.jq.write_text('#!/bin/bash\n[ "$1" != "-ce" ] || exit 17\nexec "$REAL_JQ" "$@"\n')
    shell_probe.jq.chmod(0o755)
    shell_probe.env["REAL_JQ"] = original
    assert shell_probe.run("rendering failure") == FALLBACK
    assert not shell_probe.exports.exists()


def _assert_only_startup_calls(path):
    """Startup runs the producer and the version probe, and nothing in the background."""
    end = time.monotonic() + 0.5
    while time.monotonic() < end:
        calls = set(path.read_text().splitlines()) if path.exists() else set()
        assert calls <= {"hook session-start", "hooks check"}
        time.sleep(0.05)


def test_shell_limits_decoded_bytes_and_preserves_context_through_write_failures(shell_probe):
    probe = shell_probe
    cwd = Path(probe.payload["cwd"])
    probe.check["project"]["stale_paths"] = [str(cwd / "bloon-session-start.sh")]
    probe.payload["session_id"] = "example-session ' \" $;\n"
    task_id = "example-task ' \" $;\n"
    compact = "界" * 213 + "x"
    probe.projection.update(
        session_id=probe.payload["session_id"],
        task_id=task_id,
        session_started=False,
        startup_context=compact,
    )
    probe.env["CLAUDE_ENV_FILE"] = str(cwd)  # A directory cannot be appended to.
    context = probe.run("640-byte projection, stale, unconfirmed and env failures")
    assert context == f"Stale hooks: bloon hooks check.\nRegistration unconfirmed.\n{compact}"
    assert len(context.encode("utf-8")) == 698
    assert not probe.exports.exists()

    probe.env["CLAUDE_ENV_FILE"] = str(probe.exports)
    assert probe.run("shell-quoted export round trip") == context
    exported = subprocess.check_output(
        [
            "/bin/bash",
            "-c",
            'source "$1"; printf "%s\\0" "$BLOON_SESSION_ID" "$BLOON_CURRENT_TASK"',
            "bash",
            str(probe.exports),
        ],
        timeout=HOOK_TIMEOUT,
    )
    assert exported.split(b"\0") == [probe.payload["session_id"].encode(), task_id.encode(), b""]
    _assert_only_startup_calls(probe.call_log)
    assert set(probe.call_log.read_text().splitlines()) == {"hook session-start", "hooks check"}


def test_shell_uses_diagnostics_without_probing_legacy_hook_directories(shell_probe):
    directory = Path(shell_probe.payload["cwd"]) / ".claude/hooks"
    directory.mkdir(parents=True)
    (directory / "bloon-session-start.sh").write_text('BLOON_HOOKS_VERSION="old"\n')
    assert shell_probe.run("current configured handler") == VALID_CONTEXT

    shell_probe.check["global"]["invalid_paths"] = [str(directory / "missing")]
    assert shell_probe.run("missing configured handler") == (
        f"Stale hooks: bloon hooks check.\n{VALID_CONTEXT}"
    )
