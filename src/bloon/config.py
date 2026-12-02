"""Configuration loader for bloon."""

import os
import sys
from pathlib import Path
from typing import NotRequired, TypedDict

import yaml

# ─────────────────────────────────────────────────────────────────
# Decompose closing-subtask defaults
# ─────────────────────────────────────────────────────────────────
#
# Hardcoded fallback used by `bloon decompose --execute` when the repo
# either has no project-config.yaml or the config does not define
# `task.decompose.closing_subtasks`. Kept verbatim from the pre-config
# hardcoded behavior so existing projects see no change without opt-in.

DEFAULT_CLOSING_SUBTASKS: list[dict] = [
    {
        "id": "review",
        "title": "Review: code review with no remaining P0/P1 issues",
        "enabled": True,
    },
    {
        "id": "documentation",
        "title": (
            "Documentation: check and update affected docs"
            " (ops guides, env vars, API docs, architecture)"
        ),
        "enabled": True,
    },
]


class ClosingSubtask(TypedDict):
    """Schema for a single closing subtask entry.

    Attributes:
        id: Freeform identifier (used for diagnostics/logging only;
            never persisted as task metadata).
        title: The subtask title to create during `bloon decompose --execute`.
        kind: Optional work-unit kind (for example ``review`` or ``docs``).
            In ``decompose --units`` mode a planned unit of the same kind
            replaces this closing subtask. When absent, the kind is inferred
            from the id or the title prefix.
    """

    id: str
    title: str
    kind: NotRequired[str]


def get_config_path() -> Path:
    """Get config file path.

    Respects BLOON_CONFIG_PATH environment variable for test isolation.
    Expands ~ for user convenience.
    """
    env_path = os.environ.get("BLOON_CONFIG_PATH")
    if env_path:
        return Path(env_path).expanduser()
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
    """Get database path from config or BLOON_DB_PATH env var."""
    import os

    # Environment variable takes precedence (for testing)
    env_path = os.environ.get("BLOON_DB_PATH")
    if env_path:
        path = Path(env_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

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


def get_default_owner() -> str | None:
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
# Projects can also be auto-discovered from project-config.yaml in repos
projects:
  # example:
  #   path: /path/to/projects/example
  #   description: Example project

# Default settings
defaults:
  priority: 2  # 0=P0 (critical), 1=P1, 2=P2, 3=P3
  # owner: username  # default owner for new tasks

# Database location
database:
  path: ~/.local/share/bloon/bloon.db
  # Multi-machine sync uses the separately installed Valt SDK, not a shared DB file.
  # Keep this path local per machine; see docs/cloud-sync.md.
"""

    with open(config_path, "w") as f:
        f.write(example_config)

    return config_path


# ─────────────────────────────────────────────────────────────────
# Project Config (project-config.yaml) Support
# ─────────────────────────────────────────────────────────────────


def find_project_config(start_path: Path) -> Path | None:
    """Find project-config.yaml by walking up from start_path.

    Returns the path to project-config.yaml if found, None otherwise.
    """
    current = start_path.resolve()

    # Walk up to root
    while current != current.parent:
        config_path = current / "project-config.yaml"
        if config_path.exists():
            return config_path
        current = current.parent

    return None


def load_project_config(config_path: Path) -> dict:
    """Load and parse a project-config.yaml file.

    Returns empty dict if file doesn't exist or is invalid.
    """
    if not config_path.exists():
        return {}

    try:
        with open(config_path) as f:
            data = yaml.safe_load(f) or {}
        return data
    except Exception:
        return {}


def get_closing_subtasks(
    start_path: Path | None = None,
) -> list[ClosingSubtask]:
    """Resolve the closing-subtask list for `bloon decompose --execute`.

    Looks for `project-config.yaml` (walking up from start_path, or cwd if
    None) and reads `task.decompose.closing_subtasks`. Only entries whose
    `enabled` field is truthy (or absent — treated as True) are returned.
    If the config file is missing, unparseable, or the key is absent, falls
    back to DEFAULT_CLOSING_SUBTASKS so existing projects see unchanged
    behavior without opt-in.

    Invalid individual entries (missing title, non-string title, non-dict
    entry) are skipped with a warning to stderr; surviving valid entries
    are still returned. Config-wide problems (YAML parse failure, non-list
    value at the key) fall back to defaults with a warning.

    Args:
        start_path: Directory to begin the walk from. Defaults to cwd.

    Returns:
        List of `{id, title}` dicts in config order, filtered to enabled
        entries only. Empty list is a valid result (opt-out of closing
        subtasks entirely). A missing / malformed config returns the
        defaults list.
    """
    if start_path is None:
        start_path = Path.cwd()

    config_path = find_project_config(start_path)
    if config_path is None:
        return _default_closing_subtasks()

    try:
        with open(config_path) as f:
            data = yaml.safe_load(f) or {}
    except (yaml.YAMLError, OSError) as exc:
        _warn_closing_config(
            config_path,
            f"could not parse project-config.yaml ({exc}); "
            "falling back to hardcoded closing subtasks",
        )
        return _default_closing_subtasks()

    if not isinstance(data, dict):
        _warn_closing_config(
            config_path,
            "top-level project-config.yaml is not a mapping; "
            "falling back to hardcoded closing subtasks",
        )
        return _default_closing_subtasks()

    task_section = data.get("task")
    if not isinstance(task_section, dict):
        return _default_closing_subtasks()

    decompose_section = task_section.get("decompose")
    if not isinstance(decompose_section, dict):
        return _default_closing_subtasks()

    if "closing_subtasks" not in decompose_section:
        return _default_closing_subtasks()

    raw_entries = decompose_section.get("closing_subtasks")
    if not isinstance(raw_entries, list):
        _warn_closing_config(
            config_path,
            "task.decompose.closing_subtasks is not a list; "
            "falling back to hardcoded closing subtasks",
        )
        return _default_closing_subtasks()

    return _resolve_closing_entries(raw_entries, config_path)


def _resolve_closing_entries(raw_entries: list, source_path: Path) -> list[ClosingSubtask]:
    """Validate a closing_subtasks list; skip invalid or disabled entries with a note."""
    # Empty list is a valid opt-out; return empty (not defaults).
    resolved: list[ClosingSubtask] = []
    skipped_disabled: list[str] = []

    for idx, entry in enumerate(raw_entries):
        if not isinstance(entry, dict):
            _warn_closing_config(
                source_path,
                f"closing_subtasks[{idx}] is not a mapping; skipping",
            )
            continue

        title = entry.get("title")
        if not isinstance(title, str) or not title.strip():
            entry_id = entry.get("id", f"index {idx}")
            _warn_closing_config(
                source_path,
                f"closing_subtasks entry {entry_id!r} has missing or non-string title; skipping",
            )
            continue

        # `enabled` defaults to True if omitted (forward-compat).
        enabled = entry.get("enabled", True)
        entry_id = str(entry.get("id", f"index-{idx}"))

        if not enabled:
            skipped_disabled.append(entry_id)
            continue

        resolved_entry: ClosingSubtask = {"id": entry_id, "title": title}
        kind = entry.get("kind")
        if isinstance(kind, str) and kind.strip():
            # Optional: lets a planned unit of the same kind replace this
            # closing subtask in `decompose --units` mode.
            resolved_entry["kind"] = kind.strip()
        resolved.append(resolved_entry)

    if skipped_disabled:
        # Info-level note to stderr (not a warning) so operators can see
        # which intentionally-disabled entries were skipped.
        _info_closing_config(
            source_path,
            "closing_subtasks disabled and skipped: " + ", ".join(skipped_disabled),
        )

    return resolved


def _user_closing_subtasks() -> list[ClosingSubtask] | None:
    """Closing subtasks from the user config, or None when it does not set them.

    `task.decompose.closing_subtasks` in ~/.config/bloon/config.yaml (or
    BLOON_CONFIG_PATH) replaces the built-in default for every project whose
    project-config.yaml does not set its own list.
    """
    config_path = get_config_path()
    if not config_path.exists():
        return None
    try:
        with open(config_path) as f:
            data = yaml.safe_load(f) or {}
    except (yaml.YAMLError, OSError) as exc:
        _warn_closing_config(config_path, f"could not parse user config ({exc}); ignoring it")
        return None
    section = data.get("task") if isinstance(data, dict) else None
    section = section.get("decompose") if isinstance(section, dict) else None
    if not isinstance(section, dict) or "closing_subtasks" not in section:
        return None
    raw_entries = section.get("closing_subtasks")
    if not isinstance(raw_entries, list):
        _warn_closing_config(
            config_path, "task.decompose.closing_subtasks is not a list; ignoring it"
        )
        return None
    return _resolve_closing_entries(raw_entries, config_path)


def _default_closing_subtasks() -> list[ClosingSubtask]:
    """Closing subtasks used when a project does not set its own.

    The user config's list wins; otherwise the hardcoded defaults (enabled only).
    """
    user = _user_closing_subtasks()
    if user is not None:
        return user
    return [
        {"id": entry["id"], "title": entry["title"]}
        for entry in DEFAULT_CLOSING_SUBTASKS
        if entry.get("enabled", True)
    ]


def _warn_closing_config(config_path: Path, message: str) -> None:
    """Emit a warning about closing-subtask config to stderr."""
    print(
        f"warning: {config_path}: {message}",
        file=sys.stderr,
    )


def _info_closing_config(config_path: Path, message: str) -> None:
    """Emit an info note about closing-subtask config to stderr."""
    print(
        f"info: {config_path}: {message}",
        file=sys.stderr,
    )


# ─────────────────────────────────────────────────────────────────
# Large-changeset review threshold (task.review)
# ─────────────────────────────────────────────────────────────────

DEFAULT_LARGE_CHANGESET_THRESHOLD_LINES = 1500


def get_large_changeset_threshold(
    start_path: Path | None = None,
) -> int:
    """Resolve the large-changeset review threshold for `/execute`'s Review subtask.

    Looks for `project-config.yaml` walking up from start_path (or cwd) and
    reads `task.review.large_changeset_threshold_lines`. The value is the
    added+deleted-line count above which `/execute` runs a second
    fresh-conversation review pass after round 1 ships.

    Contract:
        - Unset, missing file, malformed YAML → DEFAULT (1500).
        - Explicit non-negative int → that value (0 is a valid opt-out).
        - Negative int, non-int, bool (yaml loads "yes" as True), or any
          other invalid shape → DEFAULT (1500).
    """
    if start_path is None:
        start_path = Path.cwd()

    config_path = find_project_config(start_path)
    data = load_project_config(config_path) if config_path else {}
    threshold = _large_changeset_threshold(data)
    return DEFAULT_LARGE_CHANGESET_THRESHOLD_LINES if threshold is None else threshold


def _large_changeset_threshold(data: object) -> int | None:
    for key in ("task", "review", "large_changeset_threshold_lines"):
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    # A boolean is an int subclass but is not a line count.
    return data if type(data) is int and data >= 0 else None


# Defaults for the three independent workflow settings under task.execute.
DEFAULT_EXECUTE_SETTINGS = {
    "implementation": {"model": "opus"},
    "review": {"workflow": "built-in"},
    "landing": {"workflow": "merge"},
}


def _read_execute_config(path: Path | None) -> dict | None:
    """Read a settings file without creating it. None means malformed."""
    if path is None:
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, yaml.YAMLError):
        print(f"warning: {path}: could not read config; using built-in settings", file=sys.stderr)
        return None
    if data is None:
        return {}
    if not isinstance(data, dict):
        print(
            f"warning: {path}: config must be a mapping; using built-in settings", file=sys.stderr
        )
        return None
    return data


def _execute_fields(data: dict | None, path: Path | None) -> dict | None:
    for key in ("task", "execute"):
        if data is None:
            return None
        section = data.get(key, {})
        if not isinstance(section, dict):
            name = "task" if key == "task" else "task.execute"
            print(
                f"warning: {path}: {name} must be a mapping; using built-in settings",
                file=sys.stderr,
            )
            return None
        data = section
    return data


def _normalize_execute_setting(field: str, value: object) -> dict[str, str | list[str]] | None:
    if not isinstance(value, dict) or len(value) != 1:
        return None
    key, setting = next(iter(value.items()))
    if isinstance(setting, str):
        setting = setting.strip()
        if setting and setting.isprintable():
            if key == "workflow":
                return {"workflow": setting}
            if field == "implementation" and key == "model" and not any(map(str.isspace, setting)):
                return {"model": setting}
    if field == "review" and key == "workflow" and isinstance(setting, list) and setting:
        if all(
            isinstance(item, str) and item.strip() and item.strip().isprintable()
            for item in setting
        ):
            workflows = [item.strip() for item in setting]
            if "built-in" not in workflows:
                return {"workflow": workflows}
    return None


def get_execute_settings(start_path: Path | None = None) -> dict:
    """Resolve each workflow from project config, user config or built-in defaults."""
    project_path = find_project_config(start_path or Path.cwd())
    project_data = _read_execute_config(project_path)
    project = _execute_fields(project_data, project_path)
    user_path = get_config_path()
    user = (
        _execute_fields(_read_execute_config(user_path), user_path)
        if project is not None and DEFAULT_EXECUTE_SETTINGS.keys() - project.keys()
        else {}
    )

    result = {}
    for field, default in DEFAULT_EXECUTE_SETTINGS.items():
        source, path, fields = (
            ("project", project_path, project)
            if project is None or field in project
            else ("user", user_path, user)
        )
        if fields is not None and field in fields:
            setting = _normalize_execute_setting(field, fields[field])
            if setting is not None:
                result[field] = {**setting, "source": source}
                continue
            print(
                f"warning: {path}: invalid task.execute.{field}; using built-in setting",
                file=sys.stderr,
            )
        result[field] = {**default, "source": "default"}

    threshold = _large_changeset_threshold(project_data)
    result["large_changeset_threshold_lines"] = {
        "value": DEFAULT_LARGE_CHANGESET_THRESHOLD_LINES if threshold is None else threshold,
        "source": "default" if threshold is None else "project",
    }
    return result


# ─────────────────────────────────────────────────────────────────
# /execute context budget override (task.execute.context_budget)
# ─────────────────────────────────────────────────────────────────


def get_execute_context_budget(
    start_path: Path | None = None,
) -> int | None:
    """Resolve the explicit `/execute` context-budget override, if any.

    Looks for `project-config.yaml` walking up from start_path (or cwd) and
    reads `task.execute.context_budget`. When set to a positive int, this
    value wins over the dynamic look-ahead policy in
    `bloon attachment recommend-budget`. Used to keep the policy stable on
    unusual projects where the heuristic would over- or under-shoot.

    Contract:
        - Unset, missing file, malformed YAML → None.
        - Explicit positive int → that value.
        - Zero, negative int, non-int, bool, or any other invalid shape → None.
          (A budget of 0 is not a meaningful /execute setting.)
    """
    if start_path is None:
        start_path = Path.cwd()

    config_path = find_project_config(start_path)
    if config_path is None:
        return None

    data = load_project_config(config_path)
    if not isinstance(data, dict):
        return None

    task_section = data.get("task")
    if not isinstance(task_section, dict):
        return None

    execute_section = task_section.get("execute")
    if not isinstance(execute_section, dict):
        return None

    raw = execute_section.get("context_budget")
    # yaml.safe_load turns "yes"/"true" into bool, which is an int subclass.
    # Reject bools explicitly so a misconfigured boolean doesn't silently
    # elevate to 1-byte budget.
    if isinstance(raw, bool):
        return None
    if not isinstance(raw, int) or raw <= 0:
        return None

    return raw


def should_run_second_review_pass(
    threshold: int,
    changeset_lines: int,
) -> bool:
    """Decide whether `/execute`'s Review subtask should run round 2.

    Round 2 fires when threshold is positive AND the measured changeset size
    strictly exceeds it. A threshold of 0 is the opt-out and always returns
    False regardless of changeset size. The strict `>` (not `>=`) matches
    the plan's 1499/1500/1501 boundary semantics: exactly-at-threshold does
    not trigger round 2; one line over does.
    """
    if threshold <= 0:
        return False
    return changeset_lines > threshold


def get_project_settings(project_name: str) -> dict:
    """Get settings for a project, merging config.yaml and project-config.yaml.

    Priority:
    1. project-config.yaml in repo (if path known and file exists)
    2. config.yaml projects section
    3. Defaults

    Returns a dict with:
    - path: project path (if known)
    - description: project description
    - task: task settings (type, default_priority, etc.)
    """
    projects = get_projects()
    defaults = {
        "path": None,
        "description": None,
        "task": {
            "type": "bloon",
            "default_priority": get_default_priority(),
            "require_validation": False,
            "tags_prefix": "",
        },
    }

    # Start with config.yaml settings
    if project_name in projects:
        project_info = projects[project_name]
        if isinstance(project_info, dict):
            defaults["path"] = project_info.get("path")
            defaults["description"] = project_info.get("description")

    # Try to load project-config.yaml from project path
    if defaults["path"]:
        project_path = Path(defaults["path"]).expanduser()
        config_path = project_path / "project-config.yaml"

        if config_path.exists():
            project_config = load_project_config(config_path)

            # Override with project-config.yaml settings
            if "description" in project_config:
                defaults["description"] = project_config["description"]

            if "task" in project_config:
                task_config = project_config["task"]
                if isinstance(task_config, dict):
                    if "type" in task_config:
                        defaults["task"]["type"] = task_config["type"]
                    if "default_priority" in task_config:
                        defaults["task"]["default_priority"] = task_config["default_priority"]
                    if "require_validation" in task_config:
                        defaults["task"]["require_validation"] = task_config["require_validation"]
                    if "tags_prefix" in task_config:
                        defaults["task"]["tags_prefix"] = task_config["tags_prefix"]

                    # Parse external integrations (e.g., linear team mapping)
                    if "external" in task_config:
                        defaults["task"]["external"] = task_config["external"]

    return defaults


def get_task_autofocus(project_settings: dict) -> bool:
    """Get autofocus setting for project, defaulting to True.

    Args:
        project_settings: Dict from get_project_settings()

    Returns:
        True if autofocus is enabled (default), False if disabled
    """
    task_config = project_settings.get("task", {})
    return task_config.get("autofocus", True)


def get_project_from_cwd() -> str | None:
    """Try to determine project name from current working directory.

    Checks task.project override first, then falls back to the 'repo' field.
    task.project allows a repo to route all bloon operations to a different project,
    e.g. a paired "cloud" repo routing tasks to its primary project.
    """
    cwd = Path.cwd()
    config_path = find_project_config(cwd)

    if config_path:
        project_config = load_project_config(config_path)
        task_config = project_config.get("task", {})
        if isinstance(task_config, dict) and "project" in task_config:
            return task_config["project"]
        return project_config.get("repo")

    return None


def get_worktree_from_cwd() -> str | None:
    """Detect current worktree name from cwd.

    Loads project-config.yaml, iterates worktrees section,
    matches resolved paths against cwd.

    Returns:
        Worktree name (e.g., 'primary', 'wb1') or None if:
        - No project-config.yaml found
        - No worktrees section in config
        - No path matches cwd
    """
    cwd = Path.cwd()
    config_path = find_project_config(cwd)

    if not config_path:
        return None

    project_config = load_project_config(config_path)
    worktrees = project_config.get("worktrees")

    if not worktrees or not isinstance(worktrees, list):
        return None

    resolved_cwd = cwd.resolve()

    for wt in worktrees:
        if not isinstance(wt, dict):
            continue
        wt_path = wt.get("path")
        if not wt_path:
            continue
        resolved_wt = Path(wt_path).expanduser().resolve()
        if resolved_cwd == resolved_wt or _is_subpath(resolved_cwd, resolved_wt):
            return wt.get("name")

    return None


def _is_subpath(child: Path, parent: Path) -> bool:
    """Check if child is a subdirectory of parent."""
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def get_project_for_linear_team(team: str) -> str | None:
    """Find project name that has this Linear team configured.

    Scans all registered projects' project-config.yaml files looking for
    task.external.linear.team that matches the given team prefix.

    Args:
        team: Linear team prefix (e.g., "PROJ")

    Returns:
        Project name if found, None otherwise
    """
    projects = get_projects()

    for project_name, project_info in projects.items():
        if not isinstance(project_info, dict):
            continue

        project_path = project_info.get("path")
        if not project_path:
            continue

        # Try to load project-config.yaml from project path
        config_path = Path(project_path).expanduser() / "project-config.yaml"
        if not config_path.exists():
            continue

        project_config = load_project_config(config_path)

        # Check for task.external.linear.team
        task_config = project_config.get("task", {})
        if not isinstance(task_config, dict):
            continue

        external_config = task_config.get("external", {})
        if not isinstance(external_config, dict):
            continue

        linear_config = external_config.get("linear", {})
        if not isinstance(linear_config, dict):
            continue

        linear_team = linear_config.get("team")
        if linear_team and linear_team.upper() == team.upper():
            return project_name

    return None


def discover_projects_from_paths(scan_paths: list[str]) -> dict:
    """Scan directories for projects with project-config.yaml.

    Returns a dict of project_name -> {path, description, ...}
    """
    discovered = {}

    for scan_path in scan_paths:
        base_path = Path(scan_path).expanduser()
        if not base_path.exists():
            continue

        # Look for project-config.yaml in immediate subdirectories
        for child in base_path.iterdir():
            if not child.is_dir():
                continue

            config_path = child / "project-config.yaml"
            if config_path.exists():
                project_config = load_project_config(config_path)
                project_name = project_config.get("repo")

                if project_name and project_name not in discovered:
                    discovered[project_name] = {
                        "path": str(child),
                        "description": project_config.get("description"),
                        "source": "auto-discovered",
                    }

    return discovered


# ─────────────────────────────────────────────────────────────────
# Project Config Creation
# ─────────────────────────────────────────────────────────────────


def detect_project_settings(path: Path) -> dict:
    """Auto-detect project settings from an existing git repository.

    Detects repo name, canonical branch, remote, description, and path.
    Returns a comprehensive config dict matching the /new-project template schema.

    Args:
        path: Path to the project root directory

    Returns:
        Dict with all fields needed for a comprehensive project-config.yaml
    """
    repo_name = _detect_repo_name(path)
    canonical_branch = _detect_canonical_branch(path)
    remote = _detect_remote(path)
    description = _detect_description(path, repo_name)
    project_path = _format_home_path(path)

    return {
        "schema_version": 1,
        "repo": repo_name,
        "description": description,
        "canonical_branch": canonical_branch,
        "remote": remote,
        "sync": {
            "strategy": "merge",
            "push_landing": True,
            "publish_to_canonical": False,
        },
        "hooks": {
            "pre_sync_all": None,
            "post_sync_all": None,
            "pre_sync": None,
            "post_sync": None,
            "post_init": None,
        },
        "task": {
            "type": "bloon",
        },
        "color_palette": [
            "#ECD078",  # Gold
            "#D95B43",  # Terracotta
            "#C02942",  # Crimson
            "#542437",  # Plum
            "#53777A",  # Teal
        ],
        "worktrees": [
            {
                "name": "primary",
                "path": project_path,
                "landing_branch": canonical_branch,
            }
        ],
    }


def _detect_repo_name(path: Path) -> str:
    """Detect repository name from git remote or directory name."""
    import subprocess

    try:
        result = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=path,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            url = result.stdout.strip()
            repo = url.rstrip("/").rstrip(".git").split("/")[-1]
            return repo
    except (subprocess.TimeoutExpired, FileNotFoundError):
        pass

    return path.name


def _detect_canonical_branch(path: Path) -> str:
    """Detect the canonical branch (main, master, etc.)."""
    import subprocess

    try:
        # Check current branch first
        result = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=path,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            current = result.stdout.strip()
            if current in ("main", "master"):
                return current

        # Check if main or master exist as branches
        for candidate in ("main", "master"):
            result = subprocess.run(
                ["git", "rev-parse", "--verify", candidate],
                cwd=path,
                capture_output=True,
                text=True,
                timeout=5,
            )
            if result.returncode == 0:
                return candidate
    except (subprocess.TimeoutExpired, FileNotFoundError):
        pass

    return "main"


def _detect_remote(path: Path) -> str:
    """Detect the git remote name, defaulting to 'origin'."""
    import subprocess

    try:
        result = subprocess.run(
            ["git", "remote"],
            cwd=path,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            remotes = result.stdout.strip().split("\n")
            if remotes and remotes[0]:
                # Prefer 'origin' if it exists, otherwise first remote
                if "origin" in remotes:
                    return "origin"
                return remotes[0]
    except (subprocess.TimeoutExpired, FileNotFoundError):
        pass

    return "origin"


def _detect_description(path: Path, repo_name: str) -> str:
    """Detect project description from README.md, AGENTS.md, or fallback."""
    for filename in ("README.md", "AGENTS.md"):
        filepath = path / filename
        if filepath.exists():
            try:
                text = filepath.read_text(encoding="utf-8")
                first_line = text.split("\n")[0].strip()
                if first_line.startswith("# "):
                    desc = first_line[2:].strip()
                    if desc:
                        return desc
            except (OSError, UnicodeDecodeError):
                pass

    return f"{repo_name} project"


def _format_home_path(path: Path) -> str:
    """Format a path with ~ for the home directory."""
    home = Path.home()
    try:
        return "~/" + str(path.resolve().relative_to(home))
    except ValueError:
        return str(path.resolve())


def create_comprehensive_project_config(path: Path, settings: dict) -> Path:
    """Create a comprehensive project-config.yaml matching the /new-project template.

    Writes a well-formatted YAML file with comments and section headers.

    Args:
        path: Directory to create the config in
        settings: Dict from detect_project_settings()

    Returns:
        Path to the created config file
    """
    lines = []
    lines.append(f"schema_version: {settings['schema_version']}")
    lines.append("")
    lines.append(f"repo: {settings['repo']}")
    lines.append("")
    lines.append(f"description: {settings['description']}")
    lines.append("")
    lines.append(f"canonical_branch: {settings['canonical_branch']}")
    lines.append("")
    lines.append(f"remote: {settings['remote']}")
    lines.append("")

    # Sync section
    sync = settings.get("sync", {})
    lines.append("sync:")
    lines.append(f"  strategy: {sync.get('strategy', 'merge')}")
    lines.append(f"  push_landing: {str(sync.get('push_landing', True)).lower()}")
    lines.append(f"  publish_to_canonical: {str(sync.get('publish_to_canonical', False)).lower()}")
    lines.append("")

    # Hooks section
    hooks = settings.get("hooks", {})
    lines.append("hooks:")
    for key in ("pre_sync_all", "post_sync_all", "pre_sync", "post_sync"):
        val = hooks.get(key)
        if val is None:
            lines.append(f"  {key}: null")
        else:
            lines.append(f"  {key}: {val}")
    post_init = hooks.get("post_init")
    if post_init is None:
        lines.append("  post_init: null")
    elif isinstance(post_init, list):
        lines.append("  post_init:")
        for hook in post_init:
            lines.append(f"    - {hook}")
    else:
        lines.append(f"  post_init: {post_init}")
    lines.append("")

    # Task section
    task = settings.get("task", {})
    lines.append("task:")
    lines.append(f"  type: {task.get('type', 'bloon')}")
    lines.append("")

    # Color palette
    palette = settings.get("color_palette", [])
    if palette:
        lines.append("color_palette:")
        for color in palette:
            lines.append(f'  - "{color}"')
        lines.append("")

    # Worktrees
    worktrees = settings.get("worktrees", [])
    if worktrees:
        lines.append("worktrees:")
        for wt in worktrees:
            lines.append(f"  - name: {wt['name']}")
            lines.append(f"    path: {wt['path']}")
            lines.append(f"    landing_branch: {wt['landing_branch']}")
    lines.append("")

    config_path = path / "project-config.yaml"
    config_path.write_text("\n".join(lines), encoding="utf-8")

    return config_path


def create_project_config(path: Path, repo: str, description: str) -> Path:
    """Create a new project-config.yaml file.

    Args:
        path: Directory to create the config in
        repo: Repository/project name
        description: Project description

    Returns:
        Path to the created config file
    """
    config = {
        "schema_version": 1,
        "repo": repo,
        "description": description,
        "task": {
            "default_priority": 2,
            "autofocus": True,
        },
    }

    config_path = path / "project-config.yaml"
    with open(config_path, "w") as f:
        yaml.dump(config, f, default_flow_style=False, sort_keys=False)

    return config_path


def register_project_in_config(project_name: str, path: str, prefix: str) -> None:
    """Add project to ~/.config/bloon/config.yaml.

    Args:
        project_name: Name of the project
        path: Filesystem path to the project
        prefix: Task ID prefix for the project
    """
    config_path = get_config_path()
    config_path.parent.mkdir(parents=True, exist_ok=True)

    config = load_config()

    if "projects" not in config:
        config["projects"] = {}

    config["projects"][project_name] = {
        "path": path,
        "prefix": prefix,
    }

    with open(config_path, "w") as f:
        yaml.dump(config, f, default_flow_style=False, sort_keys=False)


def suggest_project_prefix(project_name: str, existing_prefixes: list[str]) -> str:
    """Suggest a unique prefix for a project.

    Args:
        project_name: Project name to derive prefix from
        existing_prefixes: List of already-used prefixes

    Returns:
        A suggested unique prefix
    """
    # Try first 2 chars
    candidate = project_name[:2].lower()
    if candidate not in existing_prefixes:
        return candidate

    # Try first 3 chars
    if len(project_name) >= 3:
        candidate = project_name[:3].lower()
        if candidate not in existing_prefixes:
            return candidate

    # Try first char + number
    for i in range(1, 10):
        candidate = f"{project_name[0].lower()}{i}"
        if candidate not in existing_prefixes:
            return candidate

    # Fall back to random
    import random
    import string

    return "".join(random.choices(string.ascii_lowercase, k=2))
