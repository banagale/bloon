# Resolve the task and run preflight

Use the Ready routes linked from the Execute entry. For a direct Bloon target, read
`bloon show <id> --json` and take the canonical ID and phase from that result. With no argument,
resolve the current focus. Confirm the CLI is available and stop if the target remains ambiguous.
Use `bloon subtasks <id> --json` for child state.

For a tracker target with an exact shadow match, load that shadow. With no match, hand off to
`/ready --ref linear:<ID>` (for a Linear ID). If the detailed issue and current conversation
clearly define the work, proceed and announce the new shadow in one line. Ask once before creating
and executing a shadow when the issue or conversation is thin. Prefer the confident route when
signals support it. When Ready returns its verified task, reload the canonical state. Repeat
briefing or planning only if the underlying state changed and its checks no longer hold.

## Route by phase

- **Captured or research** with no criteria: escort is possible with at least one of an exact
  Linear ref, a description of at least 40 characters or a parent with criteria. Otherwise ask for
  more context and stop. Confirm the draft independently in the escort branch.
- **Defined**: plan if needed. If criteria already exist, use them as the contract.
- **Decomposed**: use the refresh coaching packet to check coverage, then classify the existing
  children. Refresh an uncovered or changed definition.
- **In progress**: recover artifacts and continue from the next eligible child. If audit and
  children are complete and the parent is open, resume landing after preflight.
- **Done**: report completion and return.

## Preflight

1. Check `bloon show <task-id> --json` for freeform or legacy `blocked_by` entries and incoming
   `blocks` links (`target_task_id` is the active task). Resolve the current status of blocker
   tasks and stop for any unresolved parent blocker. Child gates are handled in the scoped loop.
2. Find the owning checkout and read its project instructions. Set `bloon focus <task-id>`.
   Mark the parent `in_progress` only if it is the active work item and there are no active
   children. Read its ancestor's context if it is itself a subtask.
3. Run `bloon execute-settings --json` from the owning worktree every time, including any resume.
   Read the four independent `design`, `implementation`, `review` and `landing` settings with
   their sources. Surface warnings, including a malformed setting that resolved to its built-in
   default, before dispatch. Resolve configured skill names in the active runtime and relative
   documents from the project root. A user-sourced design workflow must name a runtime skill or an
   absolute or `~/` document path. Refuse a user-sourced relative design document and report it.
   Read the selected instructions before invoking them. Apply [Claude availability fallback](../SKILL.md#claude-availability-fallback)
   to unavailable Claude seats. Otherwise report the missing workflow or model and its source
   and pause that route.
   Use the landing ref specified by the owning repo or workflow for review and audit.
   When neither names one, use `origin/main` or local `main`.
4. Run Step 2b-5b from the Execute entry before escort, plan or starting work. Use the selected
   optional project rules to interpret configured hook output as applicable.
5. If the root project config defines `hooks.pre_execute`, invoke it with the task ID as its sole
   argument before decomposition or dispatch. Exit 0 permits work and any structured stdout is
   interpreted under project rules. On exit 1 show stderr and stop. Treat an unset hook or missing
   configuration file as a no-op. An unexpected failure requires diagnosis before proceeding.

## Stacked branches

Before implementation in a nested product repo, confirm the local work branch does not still
track a different remote work branch of the same family. Recheck before the first commit if the
active repo changed. This narrow repair clears stale tracking metadata only. Never delete, reset,
rebase or push as part of it. A correct upstream, no upstream, or tracking the landing branch
requires no repair.

```bash
branch="$(git branch --show-current)"
upstream="$(git rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>/dev/null || true)"
case "$branch:$upstream" in
  fix/*:origin/fix/*|feature/*:origin/feature/*|hotfix/*:origin/hotfix/*|release/*:origin/release/*)
    if [ "$upstream" != "origin/$branch" ]; then
      git branch --unset-upstream
    fi
    ;;
esac
```
