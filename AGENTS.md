# Bloon

Bloon is a CLI-first cross-project task manager. It provides a unified view of tasks across multiple projects with support for due dates, dependencies, tags, and external references. Use JSON for machine-readable results. Each machine has one local SQLite database. Tasks link to external documents.

Edit AGENTS.md directly. CLAUDE.md is its relative symlink. If the checkout has an untracked CLAUDE.local.md at its root, read and apply its local instructions before working.

## Task Management

When the session permits tracker writes, run `bloon init` at the start of a work session to align with the current project.

**Assume the operator remembers no task IDs.** Describe each task in a few words, even if you just discussed it. When an ID helps the operator act, put it in parentheses after the short description. Make every ID clickable with `bloon view <id> --link`. See [Citing tickets to people](docs/ai-integration.md#citing-tickets-to-people).

## CLI design principle

**CLI design principle: Be flexible on syntax, strict on semantics.**

Accept common spellings. Refuse ambiguous intent, implicit project creation and fuzzy guesses. Input normalization happens at the boundary; canonical forms are stored and displayed.

## Foreground viewing and read-only access

`bloon read` and `bloon view` run and exit. `bloon serve` runs in the foreground until Ctrl-C. Nothing auto-starts in the background, nothing survives its invoking command, and there is no PID file, idle watchdog, or orphan reaping anywhere in the viewer.

Keep the three reading commands read-only against the database and outside automatic sync. Treat task content as untrusted. Escape raw HTML, allowlist link schemes, and serve HTML and SVG attachments as downloads. Always-live task URLs require an explicit, documented amendment for launchd socket activation.

## Working in this checkout

Use `uv run` from a development worktree. Follow the [development checks](docs/development.md#development-checks) before pushing. Public contributors open a pull request against `main`. Apply the local landing and installation rules when the checkout supplies them.

- Conventional commits: `feat:`, `fix:`, `docs:`, `refactor:`, `test:`
- Keep commits atomic
- No AI attribution in commits

Do not commit scratch material (research notes, prompts, audits, analyses). `docs/` is for permanent user and design documentation only.

## Fixture and content hygiene

Committed tests, fixtures, examples, docs, comments, snapshots, and sample output must use abstract placeholder data only. Do not embed real organization names, product names, project names, repository owners, tracker team keys, issue IDs, task IDs from live work, personal names, email addresses, account IDs, URLs, branch names, paths, or internal tool names.

Use neutral placeholders that describe the role of the value: `product`, `orchestrator`, `example`, `project`, `TEAM-123`, `pd-1`, `user@example.test`, `example/repo`, `/tmp/example`, and similar synthetic values. If a fixture needs multiple projects or people, name them by role or ordinal, not by a real-world brand or person.

Before committing, scan changed text files for accidental real branding or personal data. If the exact value came from a live task, repo, customer, employee, local machine, browser history, or private workflow, replace it with an abstract fixture value.

## Test isolation

**All tests MUST use an isolated temporary database.** Tests that don't isolate will pollute the user's real database with test data. Set `BLOON_DB_PATH` before invoking the CLI. Follow [Isolated test databases](docs/development.md#isolated-test-databases).

## Routes

Start with the [documentation index](docs/README.md).

| When you need to | Read |
|---|---|
| Select a project or look up command syntax and JSON output | [Project selection](docs/commands.md#project-selection) |
| Choose a skill or decide whether a task needs orchestration | [Skills](docs/README.md#skills) and [Drive substantial work end to end](docs/workflows.md#drive-substantial-work-end-to-end) |
| Change task rendering, server lifetime or attachment safety | [Process lifetime](docs/reading-surface.md#process-lifetime) |
| Change the schema or sync behavior | [Changing the schema](docs/development.md#changing-the-schema) and [Normal behavior](docs/cloud-sync.md#normal-behavior) |
| Understand session tracking, worktree focus or attachments | [Focus and sessions](docs/commands.md#focus-and-sessions) and [Attachments](docs/commands.md#attachments) |
