# Environment and registration

## Detect checkout, CLI, project, and integration separately

- If session context supplies a checkout-state instruction, follow it first. Run an eligible update only as instructed. Otherwise report the stated condition and leave Git state alone.
- Use `git rev-parse --show-toplevel`. Run from the physical repository root so a subdirectory resolves to the same worktree focus. If no checkout is found, report what you could orient from the current directory and ask for the intended checkout when needed.
- Use `command -v bloon`. Without the CLI, skip Bloon reads and continue with ordinary Git reads and the continuation fallback. With the CLI, inspect `project-config.yaml` using its YAML structure and confirm the exact name against `BLOON_AUTO_SYNC=0 bloon project list --json`. The CLI uses `task.project` when present, then `repo`. A config file alone is insufficient to establish registration. An explicit registry path can identify a project without a checkout config. If scope is ambiguous, clarify before the scoped selection.
- Detect worktree integration through the checkout's `.worktrees.json` or a configured multi-worktree `worktrees:` list in `project-config.yaml`. A single primary entry is not a multi-worktree setup. Helpers must be configured and approved for this checkout via `BLOON_WORKTREE_CONTEXT_CMD` and `BLOON_WORKTREE_STATUS_CMD`. Use read-only, no-fetch helper commands.

## Registration branch

For a genuinely new checkout with no project config in scope, `bloon init --dry-run --json` previews repo, description, suggested prefix, and canonical branch. Present those settings and ask whether to register. If the checkout already has a config or project binding that needs repair, inspect it and follow the [work alignment setup guide](../../../docs/work-alignment-guide.md#project-types). The dry-run is read-only for every configuration: it writes nothing, skips automatic sync and sends no tracker request. Creating external shadows needs `--yes` after authorization; `--json` alone is refused.

Only after authorization, follow the [setup procedure](../../../docs/work-alignment-guide.md#quick-start). For a new project, run `BLOON_AUTO_SYNC=0 bloon init --yes --no-focus` and verify the checkout config and registry before gathering. On this route, `--json` returns detection information without creating the project. If declined, gather without Bloon task data and continue checkout orientation. Make the registration decision before gathering to avoid rerunning it.

### Task Management onboarding

Use the registration preview’s `agents_md: "needs_section"` signal and check the instructions directly after registration or in an empty registered checkout. When an existing project instruction file lacks the section, offer to add it if the user has not already authorized the edit.

1. Read the project's AGENTS.md (or CLAUDE.md) to understand its structure and style.
2. Compose a Task Management section that fits the document's conventions (heading style, tone, format).
3. Insert it prominently, such as after the project overview. Follow the project convention for editing the owner of any symlink.
4. Cover `bloon list`, `bloon ready`, `bloon add`, `bloon done ID`, `bloon show ID`, `/start`, `/bloon`, and `/bloon-resume ID`.

## Empty-project bootstrap

If suggestions, queue, and recent creations are empty, confirm the project really has zero tasks with `BLOON_AUTO_SYNC=0 bloon list -p "$PROJECT" --all --include-parents --count`. A failed query cannot confirm emptiness.

1. Run `BLOON_AUTO_SYNC=0 bloon bootstrap -p "$PROJECT" --scan --dry-run --json`. Read relevant project instructions, README, inbox, and TODO files. Merge and deduplicate the findings by title similarity.
2. Offer to create all, review and edit the candidate list first, or skip. Show priorities and sources when reviewing.
3. Save only approved candidates to a unique scratch JSON path. Run `bloon bootstrap -p "$PROJECT" --file "$CANDIDATES" --yes` only on approval. Obtain fresh suggestions afterward with `BLOON_AUTO_SYNC=0 bloon suggest -p "$PROJECT" --json --limit 5` because the task state changed. If declined, report there are no ready tasks and leave the project unchanged.
