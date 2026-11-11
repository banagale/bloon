"""Project registration must preserve stdin payloads and imported task identity."""

import json
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import click
import pytest
from click.testing import CliRunner

from bloon.cli import cloud, main
from bloon.db import (
    create_project,
    create_task,
    create_task_with_next_id,
    get_connection,
    get_project,
    init_db,
    rename_project,
)
from bloon.ids import is_valid_id


@pytest.fixture
def registration_db(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[CliRunner, sqlite3.Connection]]:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        monkeypatch.chdir(root)
        runner = CliRunner(env={"BLOON_DB_PATH": str(root / "test.db"), "BLOON_AUTO_SYNC": "0"})
        with closing(get_connection(root / "test.db")) as conn:
            init_db(conn)
            yield runner, conn


def _snapshot(conn: sqlite3.Connection) -> list[str]:
    return list(conn.iterdump())


def _forbid_prompts(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected_prompt(*args: object, **kwargs: object) -> None:
        pytest.fail("A data-reading command must not prompt on stdin")

    monkeypatch.setattr(click, "prompt", unexpected_prompt)
    monkeypatch.setattr(click, "confirm", unexpected_prompt)


@pytest.mark.parametrize("command", [["bulk-add"], ["bootstrap", "--yes"]])
def test_stdin_json_is_never_used_as_a_new_prefix(
    registration_db: tuple[CliRunner, sqlite3.Connection], command: list[str]
) -> None:
    """Previously '[' became the prefix and the rest failed JSON parsing."""
    runner, conn = registration_db
    before = _snapshot(conn)
    result = runner.invoke(
        main, [*command, "-p", "product"], input='[\n  {"title": "New work"}\n]\n'
    )

    assert result.exit_code != 0
    assert "--prefix" in result.output
    assert "Choose prefix" not in result.output
    assert "Failed to parse" not in result.output
    assert _snapshot(conn) == before


@pytest.mark.parametrize("command", [["bulk-add"], ["bootstrap", "--yes"]])
@pytest.mark.parametrize("registered", [False, True])
def test_stdin_with_explicit_prefix_preserves_the_whole_payload(
    registration_db: tuple[CliRunner, sqlite3.Connection],
    monkeypatch: pytest.MonkeyPatch,
    command: list[str],
    registered: bool,
) -> None:
    runner, conn = registration_db
    if registered:
        create_project(conn, "product", "pd")
    _forbid_prompts(monkeypatch)
    result = runner.invoke(
        main,
        [*command, "-p", "product", "--prefix", "PD"],
        input='[\n  {"title": "First work item"},\n  {"title": "Second work item"}\n]\n',
    )

    assert result.exit_code == 0, result.output
    assert [tuple(row) for row in conn.execute("SELECT id, title FROM tasks ORDER BY id")] == [
        ("pd-1", "First work item"),
        ("pd-2", "Second work item"),
    ]
    assert get_project(conn, "product")["prefix"] == "pd"
    assert get_project(conn, "product")["next_seq"] == 3


@pytest.mark.parametrize("command", [["bulk-add"], ["bootstrap", "--yes"], ["add", "New work"]])
def test_missing_project_recovers_imported_ids(
    registration_db: tuple[CliRunner, sqlite3.Connection],
    monkeypatch: pytest.MonkeyPatch,
    command: list[str],
) -> None:
    runner, conn = registration_db
    # A name-derived prefix is already occupied, as in the original failure.
    create_project(conn, "orchestrator", "pr")
    for seq in range(1, 4):
        create_task(conn, f"pd-{seq}", f"Imported work {seq}", "product")
    _forbid_prompts(monkeypatch)

    result = runner.invoke(main, [*command, "-p", "product"], input='[\n{"title": "New work"}\n]')

    assert result.exit_code == 0, result.output
    project = get_project(conn, "product")
    assert project["prefix"] == "pd"
    assert project["next_seq"] == 5
    assert conn.execute("SELECT title FROM tasks WHERE id = 'pd-4'").fetchone()[0] == "New work"


def test_project_add_recovers_prefix_and_max_sequence_including_closed_tasks(
    registration_db: tuple[CliRunner, sqlite3.Connection], monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, conn = registration_db
    for seq, status in [(2, "open"), (10, "done"), (32, "archived")]:
        create_task(conn, f"pd-{seq}", "Imported work", "product", status=status)
    create_task(conn, "pd-900abc", "Nonnumeric legacy work", "product")
    _forbid_prompts(monkeypatch)

    result = runner.invoke(main, ["project", "add", "product"])

    assert result.exit_code == 0, result.output
    project = get_project(conn, "product")
    assert project["prefix"] == "pd"
    assert project["next_seq"] == 33
    assert create_task_with_next_id(conn, "New work", "product")["id"] == "pd-33"


@pytest.mark.parametrize("ids", [("pd-1", "ex-2"), ("legacy-hash",), ("[-1",)])
def test_ambiguous_or_invalid_imports_require_explicit_prefix(
    registration_db: tuple[CliRunner, sqlite3.Connection],
    monkeypatch: pytest.MonkeyPatch,
    ids: tuple[str, ...],
) -> None:
    runner, conn = registration_db
    for task_id in ids:
        create_task(conn, task_id, "Imported work", "product")
    before = _snapshot(conn)
    _forbid_prompts(monkeypatch)
    result = runner.invoke(main, ["bulk-add", "-p", "product"], input='[{"title":"New work"}]')

    assert result.exit_code != 0
    assert "--prefix" in result.output
    assert _snapshot(conn) == before

    result = runner.invoke(
        main, ["bulk-add", "-p", "product", "--prefix", "pd"], input='[{"title":"New work"}]'
    )
    assert result.exit_code == 0, result.output
    assert get_project(conn, "product")["prefix"] == "pd"


def test_inferred_prefix_conflict_does_not_register_or_create(
    registration_db: tuple[CliRunner, sqlite3.Connection], monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, conn = registration_db
    create_project(conn, "orchestrator", "pd")
    create_task(conn, "pd-3", "Imported work", "product")
    before = _snapshot(conn)
    _forbid_prompts(monkeypatch)
    result = runner.invoke(main, ["bulk-add", "-p", "product"], input='[{"title":"New work"}]')
    assert result.exit_code != 0
    assert "already used" in result.output
    assert _snapshot(conn) == before


@pytest.mark.parametrize("command", [["bulk-add"], ["bootstrap", "--yes"]])
def test_invalid_input_does_not_register_project(
    registration_db: tuple[CliRunner, sqlite3.Connection], command: list[str]
) -> None:
    runner, conn = registration_db
    before = _snapshot(conn)
    result = runner.invoke(main, [*command, "-p", "product", "--prefix", "pd"], input="[\n{")
    assert result.exit_code != 0
    assert _snapshot(conn) == before


def test_bootstrap_stdin_requires_yes_without_confirmation_or_writes(
    registration_db: tuple[CliRunner, sqlite3.Connection], monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, conn = registration_db
    before = _snapshot(conn)
    _forbid_prompts(monkeypatch)
    result = runner.invoke(
        main, ["bootstrap", "-p", "product", "--prefix", "pd"], input='[{"title":"New work"}]'
    )
    assert result.exit_code != 0
    assert "--yes" in result.output
    assert _snapshot(conn) == before


@pytest.mark.parametrize("preview", ["--dry-run", "--json"])
def test_bootstrap_stdin_preview_does_not_register_or_prompt(
    registration_db: tuple[CliRunner, sqlite3.Connection],
    monkeypatch: pytest.MonkeyPatch,
    preview: str,
) -> None:
    runner, conn = registration_db
    before = _snapshot(conn)
    _forbid_prompts(monkeypatch)
    result = runner.invoke(
        main, ["bootstrap", "-p", "product", preview], input='[{"title":"New work"}]'
    )
    assert result.exit_code == 0, result.output
    assert "New work" in result.output
    assert _snapshot(conn) == before


@pytest.mark.parametrize(
    "prefix", ["[", "]", "p[d", "p d", " pd", "pd\n", "pd\t", "", "p-d", "p_d", "3p", "é"]
)
@pytest.mark.parametrize(
    "command",
    [["add", "New work"], ["bulk-add"], ["bootstrap", "--yes"], ["project", "add", "product"]],
)
def test_cli_rejects_invalid_prefix_before_writes(
    registration_db: tuple[CliRunner, sqlite3.Connection], prefix: str, command: list[str]
) -> None:
    runner, conn = registration_db
    before = _snapshot(conn)
    args = [*command, "--prefix", prefix]
    if command[0] != "project":
        args.extend(["-p", "product"])
    result = runner.invoke(main, args, input='[{"title":"New work"}]')
    assert result.exit_code != 0
    assert "--prefix" in result.output
    assert "Invalid project prefix" in result.output
    assert _snapshot(conn) == before


@pytest.mark.parametrize("prefix", ["[", "p d", "pd\n", "", "p-d", "p_d"])
def test_db_registration_and_rename_reject_invalid_prefix(
    registration_db: tuple[CliRunner, sqlite3.Connection], prefix: str
) -> None:
    _, conn = registration_db
    before = _snapshot(conn)
    with pytest.raises(ValueError, match="Invalid project prefix"):
        create_project(conn, "product", prefix)
    assert _snapshot(conn) == before

    create_project(conn, "product", "pd")
    create_task_with_next_id(conn, "Existing work", "product")
    before = _snapshot(conn)
    with pytest.raises(ValueError, match="Invalid project prefix"):
        rename_project(conn, "product", "example", prefix)
    assert _snapshot(conn) == before


def test_cli_rename_rejects_invalid_prefix_without_changes(
    registration_db: tuple[CliRunner, sqlite3.Connection],
) -> None:
    runner, conn = registration_db
    create_project(conn, "product", "pd")
    create_task_with_next_id(conn, "Existing work", "product")
    before = _snapshot(conn)
    result = runner.invoke(
        main, ["project", "rename", "product", "example", "--prefix", "[", "--force"]
    )
    assert result.exit_code != 0
    assert "Invalid project prefix" in result.output
    assert _snapshot(conn) == before


def test_interactive_registration_reprompts_for_invalid_prefix(
    registration_db: tuple[CliRunner, sqlite3.Connection], monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, conn = registration_db
    monkeypatch.setattr("bloon.cli.common.stdin_is_interactive", lambda: True)
    result = runner.invoke(main, ["project", "add", "product"], input="[\np d\nPD\n")
    assert result.exit_code == 0, result.output
    assert "Invalid project prefix" in result.output
    assert get_project(conn, "product")["prefix"] == "pd"


@pytest.mark.parametrize("prefix", ["P", "PD", "P1", "product"])
def test_valid_prefixes_form_recognized_ids(
    registration_db: tuple[CliRunner, sqlite3.Connection], prefix: str
) -> None:
    _, conn = registration_db
    create_project(conn, "product", prefix)
    task = create_task_with_next_id(conn, "New work", "product")
    assert task["id"] == f"{prefix.lower()}-1"
    assert is_valid_id(task["id"])


def test_corrupt_stored_prefix_cannot_mint_task_ids(
    registration_db: tuple[CliRunner, sqlite3.Connection],
) -> None:
    runner, conn = registration_db
    create_project(conn, "product", "pd")
    conn.execute("UPDATE projects SET prefix = '[' WHERE name = 'product'")
    conn.commit()
    before = _snapshot(conn)
    result = runner.invoke(main, ["bulk-add", "-p", "product"], input='[{"title":"New work"}]')
    assert result.exit_code != 0
    assert "Invalid project prefix" in result.output
    assert _snapshot(conn) == before
    with pytest.raises(ValueError, match="Invalid project prefix"):
        create_task_with_next_id(conn, "New work", "product")
    assert _snapshot(conn) == before


def test_cloud_pull_then_bulk_add_recovers_machine_local_registration(
    registration_db: tuple[CliRunner, sqlite3.Connection], monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, conn = registration_db
    entries = [
        SimpleNamespace(
            source_id=f"00000000-0000-4000-8000-{seq:012d}",
            is_deleted=False,
            content=json.dumps(
                {
                    "id": f"pd-{seq}",
                    "project": "product",
                    "title": f"Imported work {seq}",
                    "created_at": "2025-01-01T00:00:00",
                    "updated_at": "2025-01-01T00:00:00",
                }
            ),
        )
        for seq in range(1, 4)
    ]

    class Client:
        def __init__(self) -> None:
            self.sync = self

        def __enter__(self) -> "Client":
            return self

        def __exit__(self, *args: object) -> bool:
            return False

        def pull_all(self, **kwargs: object) -> tuple[list[SimpleNamespace], int]:
            return entries, len(entries)

        def pull(self, **kwargs: object) -> SimpleNamespace:
            return SimpleNamespace(entries=[], next_cursor=0, has_more=False)

    monkeypatch.setattr(cloud, "_get_valt_client", Client)
    _forbid_prompts(monkeypatch)
    result = runner.invoke(main, ["cloud", "pull"])
    assert result.exit_code == 0, result.output
    assert get_project(conn, "product") is None
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 3

    result = runner.invoke(main, ["bulk-add", "-p", "product"], input='[\n{"title":"New work"}\n]')
    assert result.exit_code == 0, result.output
    assert get_project(conn, "product")["prefix"] == "pd"
    assert get_project(conn, "product")["next_seq"] == 5
    assert conn.execute("SELECT title FROM tasks WHERE id = 'pd-4'").fetchone()[0] == "New work"


def test_init_recovers_imported_identity_before_suggesting_from_name(
    registration_db: tuple[CliRunner, sqlite3.Connection], monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, conn = registration_db
    directory = Path.cwd() / "product"
    directory.mkdir()
    monkeypatch.chdir(directory)
    create_task(conn, "pd-3", "Imported work", "product")
    _forbid_prompts(monkeypatch)

    result = runner.invoke(main, ["init", "--yes", "--no-focus"])

    assert result.exit_code == 0, result.output
    assert get_project(conn, "product")["prefix"] == "pd"
    assert get_project(conn, "product")["next_seq"] == 4


def test_init_rejects_ambiguous_imports_before_writing_config(
    registration_db: tuple[CliRunner, sqlite3.Connection], monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, conn = registration_db
    directory = Path.cwd() / "product"
    directory.mkdir()
    monkeypatch.chdir(directory)
    create_task(conn, "pd-1", "Imported work", "product")
    create_task(conn, "ex-2", "Other imported work", "product")
    before = _snapshot(conn)
    _forbid_prompts(monkeypatch)

    result = runner.invoke(main, ["init", "--yes", "--no-focus"])

    assert result.exit_code != 0
    assert "--prefix" in result.output
    assert _snapshot(conn) == before
    assert not (directory / "project-config.yaml").exists()
