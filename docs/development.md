# Development

Use Python 3.13 or newer and uv. The hook integration tests and wheel smoke
check also need Bash, Git, and `jq` on `PATH`. From a checkout of the repository,
run `uv sync`, then `uv run bloon --help` to check the CLI entry point.

## Development checks

Run the same lint, format, build and test commands that CI runs.

```bash
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv build
(
    test_dir=$(mktemp -d)
    trap 'rm -rf "$test_dir"' EXIT
    export BLOON_DB_PATH="$test_dir/test.db"
    uv run --frozen pytest
    # Use pytest -x to stop at the first failure, or -k test_add for a subset.
)
```

CI installs the built wheel in a disposable virtual environment. The smoke
check runs from a temporary workspace, installs the packaged hooks, runs the
configured SessionStart and SessionEnd commands, and verifies an explicit
checkpoint in session recovery. It also checks that the installed CLI can
list its hooks and skills. To reproduce after building the wheel, run this
from the checkout with a single wheel in `dist/`.

```bash
(
    smoke_env=$(mktemp -d)
    trap 'rm -rf "$smoke_env"' EXIT
    uv venv "$smoke_env/venv"
    uv pip install --python "$smoke_env/venv/bin/python" dist/*.whl
    TMPDIR="$smoke_env" "$smoke_env/venv/bin/python" -I tests/smoke_installed_wheel.py
)
```

To enable the checkout's Git hooks, run `git config core.hooksPath .githooks`.
The pre-push hook runs the Python syntax, Ruff lint and Ruff format checks
when you push `main` to `origin`.

## Isolated test databases

For local CLI experiments, use a fresh temporary directory. Point
`BLOON_DB_PATH` at a database in it, set `BLOON_CONFIG_PATH` and
`BLOON_LOG_PATH` to paths there, and set `BLOON_AUTO_SYNC=0` before running
Bloon. Keep these
environment settings in the shell or subprocess used for the experiment.

The shared pytest configuration isolates home, database, configuration,
logs and state before test modules are imported. Each test gets fresh paths,
a `launchctl` stub and automatic sync disabled. A Click test can use the
fixture defaults or supply its own paths when it needs multiple isolated
environments. Integration tests run the CLI entry point from the same virtual
environment as pytest and apply subprocess timeouts. Use
`-p` for an explicit project and `--prefix` for a new project. Pass
`--global` to `list`, `ready`, `blocked` and `search` when testing across
projects from a project checkout.

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from click.testing import CliRunner

from bloon.cli import main

with TemporaryDirectory() as directory:
    root = Path(directory)
    runner = CliRunner(
        env={
            "BLOON_DB_PATH": str(root / "test.db"),
            "BLOON_CONFIG_PATH": str(root / "config.yaml"),
            "BLOON_AUTO_SYNC": "0",
        }
    )
    result = runner.invoke(main, ["add", "Test task", "-p", "product", "--prefix", "pd"])
    assert result.exit_code == 0
```

Use the test module's `_extract_task_id(result.output)` helper to extract the
ID when registration messages also appear in the output.

Follow the project's test guidance for bug fixes and new behavior. Use existing
checks when they establish the result, and add or update tests when needed to
close an evidence gap.
When user-visible behavior changes, update command help and the relevant
documentation, including the [command reference](commands.md) for CLI changes.

## Code conventions

Use type hints, Click for the CLI, and Python's `sqlite3` directly for
database access. Do not add an ORM. Use Ruff for lint and format. Accept
common CLI spellings and require an explicit choice when intent is ambiguous.

## Changing the schema

Classify every new table in `src/bloon/sync_registry.py` as synced or
machine-local. The test suite checks that each schema table is classified.
Exercise schema changes against existing state as well as fresh databases
when the change affects upgrades.

Database initialization reads every `schema_version` row before running
migrations or repairs. It refuses a maximum newer than the installed Bloon
supports, and a table holding more than one version, leaving the database
unchanged. Upgrade Bloon to a version that supports the database, or keep only
the row for the version its schema matches.
