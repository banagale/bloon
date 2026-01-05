"""Configuration loader for bloon."""

from pathlib import Path
from typing import Optional

import yaml


def get_config_path() -> Path:
    """Get config file path."""
    return Path.home() / ".config" / "bloon" / "config.yaml"


def load_config() -> dict:
    """Load configuration from file.

    Returns default config if file doesn't exist.
    """
    config_path = get_config_path()

    default_config = {
        "projects": {},
        "defaults": {
            "priority": 2,
            "owner": None,
        },
        "database": {
            "path": str(Path.home() / ".local" / "share" / "bloon" / "bloon.db"),
        },
    }

    if not config_path.exists():
        return default_config

    with open(config_path) as f:
        user_config = yaml.safe_load(f) or {}

    # Merge with defaults
    config = default_config.copy()
    config.update(user_config)

    # Ensure nested dicts are merged
    if "defaults" in user_config:
        config["defaults"] = {**default_config["defaults"], **user_config["defaults"]}
    if "database" in user_config:
        config["database"] = {**default_config["database"], **user_config["database"]}

    return config


def get_db_path() -> Path:
    """Get database path from config."""
    config = load_config()
    path_str = config["database"]["path"]

    # Expand ~ and resolve
    path = Path(path_str).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)

    return path


def get_default_priority() -> int:
    """Get default priority from config."""
    config = load_config()
    return config["defaults"]["priority"]


def get_default_owner() -> Optional[str]:
    """Get default owner from config."""
    config = load_config()
    return config["defaults"].get("owner")


def get_projects() -> dict:
    """Get configured projects."""
    config = load_config()
    return config.get("projects", {})


def validate_project(project: str) -> bool:
    """Check if project is configured (or allow any if no projects configured)."""
    projects = get_projects()
    # If no projects configured, allow any
    if not projects:
        return True
    return project in projects


def init_config() -> Path:
    """Initialize config file with example content."""
    config_path = get_config_path()
    config_path.parent.mkdir(parents=True, exist_ok=True)

    if config_path.exists():
        return config_path

    example_config = """\
# Bloon configuration

# Project registry (optional - if empty, any project name is allowed)
projects:
  # example:
  #   path: ~/code/projects/example
  #   description: Example project

# Default settings
defaults:
  priority: 2  # 0=P0 (critical), 1=P1, 2=P2, 3=P3
  # owner: alex  # default owner for new tasks

# Database location
database:
  path: ~/.local/share/bloon/bloon.db
  # For cloud sync, use something like:
  # path: ~/Dropbox/bloon/bloon.db
"""

    with open(config_path, "w") as f:
        f.write(example_config)

    return config_path
