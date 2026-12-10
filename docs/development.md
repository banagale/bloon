# Development

Use Python 3.13 or newer and uv. From a checkout of the repository, run
`uv sync`, then `uv run bloon --help` to check the CLI entry point.

## Development checks

Run the same lint, format, build and test commands that CI runs.

```bash
uv run --frozen ruff check src/ tests/
uv run --frozen ruff format --check src/ tests/
uv build
uv run --frozen pytest
uv run pytest -x                    # Stop at the first failure
uv run pytest -k test_add           # Run a targeted subset
```

CI installs the built wheel into a throwaway virtual environment and runs
`bloon doctor`, `bloon hooks list` and `bloon skills list` from that
installation with disposable database and configuration paths. This checks
that hooks and skills resolve from an installed wheel.

To enable the checkout's Git hooks, run `git config core.hooksPath .githooks`.
The pre-push hook rejects pushes of local landing branch names to `origin`
and runs Python syntax, Ruff lint and Ruff format checks from `main` or a
`main-*` branch when pushing to `origin`. The post-merge hook reinstalls the
editable Bloon tool on `main` only. If cloud sync is configured, it requires
a usable local Valt source to preserve that support during reinstallation.

## Isolated test databases

For local CLI experiments, use a fresh temporary directory. Point
`BLOON_DB_PATH` at a database in it, point `BLOON_CONFIG_PATH` at a config
file path there, and set `BLOON_AUTO_SYNC=0` before running Bloon. Keep these
environment settings in the shell or subprocess used for the experiment.

Every test must use an isolated temporary database. In a Click test, create
a directory with `tempfile.TemporaryDirectory()` and set `BLOON_DB_PATH` in
`runner.env` to a file inside it. Set `BLOON_CONFIG_PATH` to a temporary
config path and disable auto-sync for fixtures that exercise the CLI. Use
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
    runner = CliRunner(env={
        "BLOON_DB_PATH": str(root / "test.db"),
        "BLOON_CONFIG_PATH": str(root / "config.yaml"),
        "BLOON_AUTO_SYNC": "0",
    })
    result = runner.invoke(main, ["add", "Test task", "-p", "product", "--prefix", "pd"])
    assert result.exit_code == 0
```

Use the test module's `_extract_task_id(result.output)` helper to extract the
ID when registration messages also appear in the output.

Add a regression test for each bug fix and a test for every new behavior.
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
