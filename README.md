# Bloon

Cross-project task management CLI.

## Installation

```bash
uv tool install -e .
```

## Usage

```bash
bloon add "Task title" -p project_name
bloon ready
bloon ready -p admin --due-within 7d
bloon blocked
bloon done bl-a1b2
```

## Development

```bash
uv sync
uv run bloon --help
uv run pytest
```

See `docs/design-spec.md` for full specification.
