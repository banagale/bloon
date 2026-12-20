# Changelog

All notable changes to Bloon are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Removed

- The `bloon worktrees` command. `bloon focus` still marks each worktree's task, and `bloon ready` still skips tasks focused in other worktrees.

## [0.2.0] - 2026-12-19

First public release. Bloon is a command-line task manager for people and AI coding agents. It keeps every project's tasks in one local SQLite database.

- One view of tasks across all your projects, with priorities, due dates, tags, dependencies and subtasks.
- JSON output for scripts and agents, skills for Claude Code and Codex, and optional Claude Code hooks that record which task each session worked on.
- Links between tasks and Linear or GitHub issues, plus private comments and file attachments.
- Optional sync between machines through a self-hosted [Valt](https://github.com/banagale/valt) server.

Install with `uv tool install bloon`, or with `uv tool install bloon --with valt-sync` for sync.

Licensed under MIT.
