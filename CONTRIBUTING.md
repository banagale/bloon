# Contributing

Pull requests are welcome. For anything larger than a small fix, open an issue first so we can agree on the approach.

## Setup

Python 3.13+ and [uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/banagale/bloon && cd bloon
uv sync
uv run bloon --help
```

Use a disposable database while developing, so you never touch your real tasks:

```bash
export BLOON_DB_PATH=/tmp/bloon-dev/test.db BLOON_AUTO_SYNC=0
```

## Checks

```bash
uv run pytest -q
uv run ruff check src tests
uv run ruff format --check src tests
```

CI runs the same checks on every pull request.

## Tests

- Every test uses its own temporary database: set `BLOON_DB_PATH` in `runner.env` to a file in a `tempfile.TemporaryDirectory()`. Tests that skip this write to the real database.
- Add a regression test with every bug fix and a test with every new behavior.
- When user-visible behavior changes, update the command's `--help` text and the docs (the README for the overview, `docs/commands.md` for the command reference).

## Content hygiene

Tests, fixtures, docs, comments and sample output use abstract placeholder data only. Do not commit real names, email addresses, organization or product names, URLs, local paths, session IDs or task IDs from your own work. Use neutral stand-ins such as `example/repo`, `user@example.test`, `/path/to/project`, `pd-1` and `00000000-0000-0000-0000-000000000000`.

## Style

- Conventional commits: `feat:`, `fix:`, `docs:`, `refactor:`, `test:`. Keep commits atomic.
- Python 3.13, type hints, Click for the CLI, `sqlite3` from the standard library (no ORM).
- CLI principle: be flexible on syntax, strict on semantics. Accept common spellings of a command or flag, but never guess at ambiguous intent.
