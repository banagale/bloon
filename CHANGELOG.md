# Changelog

All notable changes to Bloon are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [0.3.3] - 2026-12-30

### Changed

- `/bloon` and `/execute` can close top-level tasks without another prompt once the agent verifies the criteria, required subtasks and sign-offs. The completion note records the outcome and evidence.
- Agents ask before accepting unverified work, reducing scope or leaving unfinished work behind.

### Fixed

- `/execute` now leaves gate closure to the operator. The closing guide explains how to check for open children before completing a parent.

## [0.3.2] - 2026-12-30

### Changed

- `/ready` can fill missing verification tags and canonical task references without reopening completed work. It can supply `--confirm` when every protected change is a verified correction.
- Ready asks before changing accepted criteria or proof requirements, removing evidence, deleting tasks or reopening work. It also asks when a change is uncertain.
- Technical briefs favor evidence the reader can retrieve when reviewing a decision.
- Agent updates describe the work first and include linked task IDs in parentheses when useful.
- The external tracker guide and skills keep Bloon references out of shared issues unless the operator explicitly requests disclosure.

### Fixed

- When a configured Claude worker is unavailable, `/execute` can use an authorized fallback that preserves the worker’s role and permissions.

## [0.3.1] - 2026-12-30

### Added

- A [paired example](docs/tracker-shadows.md) shows which details belong in Bloon and how to summarize progress on an external issue.
- The `bloon` skill links to guides on [writing a good task](docs/writing-a-good-task.md) and [choosing a cheaper builder](docs/workflows.md#plan-with-a-strong-model-and-build-with-a-cheaper-one).

### Changed

- The shared model policy treats a cheaper builder as a normal choice for clear, bounded work. Defaults are unchanged.
- A one-unit decompose plan suggests keeping one task with its `done_when` criteria. Applying it adds new closing subtasks only when the project config supplies a valid closing list.

### Fixed

- For external tracker issues, “shadow this issue” now routes to `/ready` to create or reuse a linked Bloon task and prepare its brief. “Find the shadow” remains read-only.

## [0.3.0] - 2026-12-25

### Added

- A setup guide for coding agents, [docs/agent-setup.md](docs/agent-setup.md), with parts on choosing projects, skills and sync.
- `bloon skills install` takes skill names, so you can install only the ones you want.
- `bloon skills install --dir` puts skills in any folder, and `--copy` writes files instead of links.
- `bloon init` shows the ID your next task will get.

### Fixed

- `bloon skills install` works when `~/.agents/skills` already exists. It adds its own entries and leaves the rest of the folder alone.
- `bloon skills install` no longer replaces a link of yours that has the same name as a Bloon skill, unless you pass `--force`.
- `bloon doctor` no longer warns about a skills folder that is set up correctly, or about coding agents you do not have. One `installed_skills` check replaces `claude_links`, `umbrella` and `legacy_umbrella`. Hooks and an `AGENTS.md` section you do not use no longer count as warnings.
- `bloon init` suggests the `start` skill only if it is installed, and no longer asks for hooks.

### Removed

- `bloon skills install --claude-only` and `--codex-legacy`, and `bloon skills uninstall --keep-umbrella`. Use `--dir` to choose the folder.
- The `tdd` and `work-alignment` skills. The next `bloon skills install` removes their links. The `execute` skill still works test-first when you ask, and uses your own testing skill if you have one. The `work-alignment` setup guide is now `docs/project-setup.md`.
- The `bloon worktrees` command. `bloon focus` still marks each worktree's task, and `bloon ready` still skips tasks focused in other worktrees.

## [0.2.0] - 2026-12-19

First public release. Bloon is a command-line task manager for people and AI coding agents. It keeps every project's tasks in one local SQLite database.

- One view of tasks across all your projects, with priorities, due dates, tags, dependencies and subtasks.
- JSON output for scripts and agents, skills for Claude Code and Codex, and optional Claude Code hooks that record which task each session worked on.
- Links between tasks and Linear or GitHub issues, plus private comments and file attachments.
- Optional sync between machines through a self-hosted [Valt](https://github.com/banagale/valt) server.

Install with `uv tool install bloon`, or with `uv tool install bloon --with valt-sync` for sync.

Licensed under MIT.
