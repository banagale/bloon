"""Bloon CLI - Bootstrap command for seeding project tasks from docs."""

import json
import re
import sys
from pathlib import Path

import click

from bloon.cli.common import (
    PROJECT_PREFIX,
    confirm_or_fail,
    console,
    ensure_project_exists,
    error_console,
    get_db,
)
from bloon.cli.main import main
from bloon.config import get_project_from_cwd
from bloon.db import (
    create_task_with_next_id,
    list_tasks,
)

# =============================================================================
# Priority mapping
# =============================================================================

PRIORITY_MAP = {
    "high": 1,
    "medium": 2,
    "low": 3,
    "p0": 0,
    "p1": 1,
    "p2": 2,
    "p3": 3,
    "urgent": 0,
    "critical": 0,
}


def _map_priority(marker: str) -> int:
    """Map a priority marker string to an integer 0-3. Default 2."""
    cleaned = marker.strip().lower().strip("[]* ")
    return PRIORITY_MAP.get(cleaned, 2)


def _clean_title(title: str) -> str:
    """Strip markdown formatting from a candidate title."""
    # Remove bold markers
    title = re.sub(r"\*{1,2}(.+?)\*{1,2}", r"\1", title)
    # Remove inline code backticks
    title = re.sub(r"`(.+?)`", r"\1", title)
    # Remove trailing colons
    title = title.rstrip(":")
    # Collapse whitespace
    title = re.sub(r"\s+", " ", title).strip()
    return title


def _is_noise(title: str) -> bool:
    """Filter out items that are clearly not actionable tasks."""
    lower = title.lower()
    # Reference-only lines
    if lower.startswith("see:") or lower.startswith("see "):
        return True
    # Priority level descriptions (e.g. "HIGH: Deadline within 30 days...")
    if re.match(r"^(high|medium|low|urgent|critical):\s", lower):
        return True
    # Bare format labels (e.g. "View as HTML", "Download as PDF")
    if re.match(r"^(view|download)\s+(as|in)\s+", lower):
        return True
    # Too short after cleaning
    if len(title) <= 5:
        return True
    return False


# =============================================================================
# Scanners
# =============================================================================


def _extract_priority_items(text: str, source: str) -> list[dict]:
    """Extract numbered list items with priority markers like **[HIGH]**."""
    candidates = []
    # Match: 1. **[HIGH]** Task description
    pattern = re.compile(
        r"^\s*\d+\.\s+\*{0,2}\[(\w+)\]\*{0,2}\s+(.+)",
        re.MULTILINE,
    )
    for m in pattern.finditer(text):
        marker, title = m.group(1), m.group(2).strip()
        title = _clean_title(title)
        if _is_noise(title):
            continue
        candidates.append(
            {
                "title": title,
                "priority": _map_priority(marker),
                "source": source,
            }
        )
    return candidates


def _extract_checkboxes(text: str, source: str) -> list[dict]:
    """Extract unchecked markdown checkboxes: - [ ] Task description."""
    candidates = []
    pattern = re.compile(r"^\s*-\s+\[ \]\s+(.+)", re.MULTILINE)
    for m in pattern.finditer(text):
        title = _clean_title(m.group(1).strip())
        if _is_noise(title):
            continue
        candidates.append(
            {
                "title": title,
                "priority": 2,
                "source": source,
            }
        )
    return candidates


def _extract_goal_sections(text: str, source: str) -> list[dict]:
    """Extract bullet items under Goals/TODO/Roadmap headers."""
    candidates = []
    # Find headers that suggest actionable sections
    section_pattern = re.compile(
        r"^#{1,4}\s+.*(?:goal|todo|roadmap|action|priority|task|backlog)"
        r".*$",
        re.MULTILINE | re.IGNORECASE,
    )
    lines = text.split("\n")
    for m in section_pattern.finditer(text):
        # Find the line index of this header
        header_start = text[: m.start()].count("\n")
        header_text = m.group(0).strip()

        # Infer priority from header
        priority = 2
        lower_header = header_text.lower()
        if any(w in lower_header for w in ("priority", "urgent", "p0", "p1")):
            priority = 1
        elif any(w in lower_header for w in ("long-term", "backlog", "someday")):
            priority = 3

        # Collect bullet items that follow this header (only top-level bullets)
        for i in range(header_start + 1, min(header_start + 50, len(lines))):
            line = lines[i]
            # Stop at next header
            if line.startswith("#"):
                break
            # Only match top-level bullets (0-1 spaces indent), skip sub-items
            bullet_match = re.match(r"^(\s{0,1})[-*]\s+(.+)", line)
            if not bullet_match:
                continue
            title = bullet_match.group(2).strip()
            # Skip checked checkboxes
            if title.startswith("[x]") or title.startswith("[X]"):
                continue
            # Remove leading checkbox markers for unchecked
            title = re.sub(r"^\[ \]\s*", "", title)
            title = _clean_title(title)
            if _is_noise(title):
                continue
            candidates.append(
                {
                    "title": title,
                    "priority": priority,
                    "source": source,
                }
            )
    return candidates


def _scan_markdown_file(path: Path, filename: str, *, config_file: bool = False) -> list[dict]:
    """Scan a markdown file for task candidates.

    Args:
        config_file: If True, this is AGENTS.md/CLAUDE.md - only extract
            explicit priority items, skip checkboxes and goal sections
            (which are usually instructional, not actionable).
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []

    source = filename
    candidates = []
    candidates.extend(_extract_priority_items(text, source))
    if not config_file:
        candidates.extend(_extract_checkboxes(text, source))
        candidates.extend(_extract_goal_sections(text, source))
    # The same line can match several extractors (a checkbox under a TODO
    # header); report each title once per file, keeping the first match.
    seen: set[str] = set()
    unique = []
    for c in candidates:
        key = c["title"].lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(c)
    return unique


def _extract_doc_priority(text: str) -> int:
    """Extract document-level priority from header metadata.

    Looks for patterns like **Priority:** HIGH or Priority: Medium.
    """
    m = re.search(
        r"\*{0,2}Priority:?\*{0,2}\s*(\w+)",
        text,
        re.IGNORECASE,
    )
    if m:
        return _map_priority(m.group(1))
    return 2


def _extract_doc_title(text: str, filename_title: str) -> str:
    """Extract document title from H1 header, falling back to filename."""
    m = re.match(r"^#\s+(.+)", text, re.MULTILINE)
    if m:
        title = _clean_title(m.group(1).strip())
        if not _is_noise(title):
            return title
    return filename_title


def _has_open_items(text: str) -> bool:
    """Check if document has any unchecked checkboxes."""
    return bool(re.search(r"^\s*-\s+\[ \]\s+", text, re.MULTILINE))


def _scan_inbox_dir(inbox_path: Path) -> list[dict]:
    """Scan inbox/ directory for task candidates.

    Emits one candidate per document (not per checkbox). Each inbox doc
    represents a single action item; sub-steps are detail, not tasks.
    """
    candidates = []
    if not inbox_path.is_dir():
        return candidates

    for f in sorted(inbox_path.iterdir()):
        if not f.is_file() or f.suffix not in (".md", ".txt", ".yaml", ".yml"):
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue

        source = f"inbox/{f.name}"

        # Check if doc has actionable status or open checkboxes
        has_action_status = bool(
            re.search(
                r"STATUS:\s*(ACTION REQUIRED|PENDING|TODO|IN PROGRESS|OPEN)",
                text,
                re.IGNORECASE,
            )
        )
        has_open = _has_open_items(text)

        if not has_action_status and not has_open:
            continue

        # Build filename-based title
        fn_title = f.stem.replace("-", " ").replace("_", " ").strip()
        fn_title = re.sub(r"^\d{4}\s*\d{0,2}\s*", "", fn_title).strip()
        fn_title = fn_title.title()

        # Prefer H1 title from document content
        title = _extract_doc_title(text, fn_title)
        if _is_noise(title):
            continue

        # Extract priority from document metadata
        priority = _extract_doc_priority(text)

        candidates.append(
            {
                "title": title,
                "priority": priority,
                "description": f"From {source}",
                "source": source,
            }
        )

    return candidates


def _scan_project(path: Path, scanned: list[str] | None = None) -> list[dict]:
    """Scan project directory for task candidates.

    If ``scanned`` is given, the names of the files read are appended to it.
    """
    candidates = []

    # Config files: only extract explicit [HIGH]/[LOW] priority items
    config_files = {"AGENTS.md", "CLAUDE.md"}

    # Priority order of files to scan
    scan_files = [
        "AGENTS.md",
        "CLAUDE.md",
        "TODO.md",
        "TODOS.md",
        "today.md",
        "README.md",
    ]

    seen_paths = set()
    for filename in scan_files:
        filepath = path / filename
        if filepath.exists():
            # Resolve symlinks to avoid scanning same file twice
            real = filepath.resolve()
            if real in seen_paths:
                continue
            seen_paths.add(real)
            is_config = filename in config_files
            if scanned is not None:
                scanned.append(filename)
            candidates.extend(_scan_markdown_file(filepath, filename, config_file=is_config))

    # Scan inbox/ directory
    inbox = path / "inbox"
    if inbox.is_dir():
        candidates.extend(_scan_inbox_dir(inbox))
        if scanned is not None:
            scanned.append("inbox/")

    return candidates


# =============================================================================
# Deduplication
# =============================================================================


def _deduplicate(
    candidates: list[dict], existing_tasks: list[dict]
) -> tuple[list[dict], list[dict]]:
    """Deduplicate candidates against existing tasks.

    Returns (unique_candidates, skipped_candidates).
    Uses case-insensitive substring matching.
    """
    existing_titles = [t["title"].lower() for t in existing_tasks]
    unique = []
    skipped = []

    seen_titles = set()
    for c in candidates:
        title_lower = c["title"].lower()

        # Skip if we've already seen this exact title in candidates
        if title_lower in seen_titles:
            skipped.append({**c, "skip_reason": "Duplicate in candidate list"})
            continue
        seen_titles.add(title_lower)

        # Skip if substring match with existing task
        matched = False
        for et in existing_titles:
            if title_lower in et or et in title_lower:
                skipped.append({**c, "skip_reason": f"Matches existing: {et}"})
                matched = True
                break
        if not matched:
            unique.append(c)

    return unique, skipped


# =============================================================================
# Display
# =============================================================================


def _display_candidates(candidates: list[dict], skipped: list[dict] | None = None):
    """Display candidates in a readable table."""
    from rich.table import Table

    if candidates:
        table = Table(title=f"Task Candidates ({len(candidates)})")
        table.add_column("#", style="dim", width=3)
        table.add_column("Title", min_width=30)
        table.add_column("Pri", width=3)
        table.add_column("Tags", style="dim")
        table.add_column("Source", style="dim")

        for i, c in enumerate(candidates, 1):
            pri = str(c.get("priority", 2))
            tags = c.get("tags", "")
            source = c.get("source", "")
            table.add_row(str(i), c["title"], pri, tags, source)

        console.print(table)

    if skipped:
        console.print(f"\n[dim]Skipped {len(skipped)} duplicate(s):[/dim]")
        for s in skipped:
            console.print(f"  [dim]- {s['title']} ({s.get('skip_reason', '')})[/dim]")


# =============================================================================
# Bulk create
# =============================================================================


def _create_tasks_bulk(
    conn, project_name: str, candidates: list[dict], session_id: str | None = None
) -> tuple[list[str], list[dict]]:
    """Create tasks from candidates. Returns (created_ids, failed)."""
    created = []
    failed = []

    for c in candidates:
        try:
            description = c.get("description", "")
            if c.get("source"):
                if description:
                    description += f"\nSource: {c['source']}"
                else:
                    description = f"Source: {c['source']}"

            task = create_task_with_next_id(
                conn,
                title=c["title"],
                project=project_name,
                priority=c.get("priority", 2),
                tags=c.get("tags"),
                description=description or None,
                due=c.get("due"),
                defer=c.get("defer"),
                owner=c.get("owner"),
                parent_id=c.get("parent"),
                done_when=c.get("done_when"),
                created_in_session=session_id,
            )
            created.append(task["id"])
        except Exception as e:
            failed.append({**c, "error": str(e)})

    return created, failed


# =============================================================================
# Command
# =============================================================================


@main.command()
@click.option("--scan", is_flag=True, help="Scan project docs for candidate tasks")
@click.option(
    "--file",
    "input_file",
    type=click.Path(exists=True),
    help="Load candidates from JSON file",
)
@click.option("--dry-run", is_flag=True, help="Show what would be created")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("--yes", is_flag=True, help="Skip confirmation prompt")
@click.option("-p", "--project", help="Target project (default: auto-detect)")
@click.option("--prefix", type=PROJECT_PREFIX, help="Task prefix for new projects")
def bootstrap(scan, input_file, dry_run, json_output, yes, project, prefix):
    """Seed project task list from existing docs or candidate file.

    Scans project documentation for task candidates and creates them in bloon.
    The AI is the real scanner - this command handles dedup, preview, and bulk
    creation.

    \b
    Examples:
        bloon bootstrap --scan --dry-run       # Preview scan results
        bloon bootstrap --scan --json          # Scan, output as JSON
        bloon bootstrap --scan --yes           # Scan and create
        bloon bootstrap --file candidates.json # Load from file
    """
    import os

    from_stdin = not scan and not input_file
    if from_stdin:
        # Check stdin
        if sys.stdin.isatty():
            error_console.print("[red]Must specify --scan or --file, or pipe JSON via stdin[/red]")
            sys.exit(1)

        if not yes and not dry_run and not json_output:
            raise click.UsageError(
                "Use --yes to create tasks from stdin, or --dry-run to preview; "
                "stdin is reserved for task data."
            )

    # Resolve project
    if not project:
        project = get_project_from_cwd()
        if not project:
            error_console.print("[red]Could not detect project. Use -p/--project.[/red]")
            sys.exit(1)

    conn = get_db()

    # Gather candidates
    candidates = []
    scanned_files: list[str] = []

    if scan:
        scan_path = Path.cwd()
        candidates.extend(_scan_project(scan_path, scanned_files))
        if not json_output:
            shown = ", ".join(scanned_files) if scanned_files else "(none found)"
            console.print(f"[dim]Scanned: {shown}[/dim]")

    if input_file:
        try:
            with open(input_file) as f:
                file_candidates = json.load(f)
            if not isinstance(file_candidates, list):
                error_console.print("[red]JSON file must contain a list[/red]")
                sys.exit(1)
            candidates.extend(file_candidates)
        except (json.JSONDecodeError, OSError) as e:
            error_console.print(f"[red]Error reading file: {e}[/red]")
            sys.exit(1)

    if from_stdin:
        # Read from stdin
        try:
            stdin_data = sys.stdin.read()
            stdin_candidates = json.loads(stdin_data)
            if not isinstance(stdin_candidates, list):
                error_console.print("[red]Stdin JSON must be a list[/red]")
                sys.exit(1)
            candidates.extend(stdin_candidates)
        except json.JSONDecodeError as e:
            error_console.print(f"[red]Invalid JSON from stdin: {e}[/red]")
            sys.exit(1)

    if not candidates:
        if json_output:
            empty = {
                "candidates": [],
                "skipped": [],
                "scanned": scanned_files,
                "message": "No candidates found",
            }
            click.echo(json.dumps(empty))
        else:
            console.print("[dim]No task candidates found.[/dim]")
        return

    # Deduplicate against existing tasks
    existing = list_tasks(conn, project=project, include_done=True, include_archived=True)
    unique, skipped = _deduplicate(candidates, existing)

    # JSON without --yes: report candidates only (like dry-run for AI consumers)
    if json_output and not yes:
        output = {
            "candidates": unique,
            "skipped": [{"title": s["title"], "reason": s.get("skip_reason", "")} for s in skipped],
            "scanned": scanned_files,
            "total_found": len(candidates),
            "unique": len(unique),
            "duplicates": len(skipped),
        }
        click.echo(json.dumps(output, indent=2))
        return

    # Dry run: display and stop
    if dry_run:
        _display_candidates(unique, skipped)
        console.print(
            f"\n[dim]Dry run: {len(unique)} task(s) would be created in project '{project}'[/dim]"
        )
        return

    if not unique:
        if json_output:
            click.echo(json.dumps({"created": [], "failed": [], "skipped": len(skipped)}))
        else:
            console.print("[dim]All candidates already exist. Nothing to create.[/dim]")
        return

    # Confirm (interactive only)
    if not yes:
        _display_candidates(unique, skipped)
        if not confirm_or_fail(f"Create {len(unique)} task(s) in '{project}'?", "--yes"):
            console.print("[dim]Cancelled.[/dim]")
            return

    # Register only when creating, never while previewing or parsing input.
    ensure_project_exists(conn, project, prefix, allow_prompt=not from_stdin)

    # Create tasks
    session_id = os.environ.get("CLAUDE_SESSION_ID")
    created_ids, failed = _create_tasks_bulk(conn, project, unique, session_id)

    if json_output:
        output = {
            "created": created_ids,
            "failed": [{"title": f["title"], "error": f["error"]} for f in failed],
            "skipped": len(skipped),
        }
        click.echo(json.dumps(output, indent=2))
    else:
        console.print(f"\n[green]Created {len(created_ids)} task(s)[/green] in project '{project}'")
        for tid in created_ids:
            console.print(f"  [green]+[/green] {tid}")
        if failed:
            console.print(f"\n[red]Failed to create {len(failed)} task(s):[/red]")
            for f in failed:
                console.print(f"  [red]-[/red] {f['title']}: {f['error']}")
        if skipped:
            console.print(f"[dim]Skipped {len(skipped)} duplicate(s)[/dim]")
