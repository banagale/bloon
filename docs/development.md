# Development

```bash
git clone https://github.com/banagale/bloon.git
cd bloon
uv sync

# Enable pre-push hook (syntax check before pushing to main)
git config core.hooksPath .githooks

uv run bloon --help
uv run pytest
```

## Linting

```bash
uv run ruff check src/        # Check for issues
uv run ruff check --fix src/  # Auto-fix what's possible
```
