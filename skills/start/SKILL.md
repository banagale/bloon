---
name: start
description: 'Use for "new session", "where am I?" or "what was I working on?" Orient the checkout and select work from the queue, focus or suggestions.'
---

# Session start

Use this route for session orientation, including “pick up where I left off” without a task ID. Use [Bloon Resume](../bloon-resume/SKILL.md) for a named task switch.

1. **Resolve the checkout.** Follow the session's checkout-state instruction first. Find the Git root, check whether Bloon is installed, verify the registered project, and detect optional worktree integration separately. Follow [environment and registration](references/environment-and-registration.md) for those checks and any authorized registration. Without Bloon, continue with the Git summary.
2. **Gather once.** From the Git root, with `REPO_ROOT` set to that root, create a unique scratch path with `mktemp` and set `GATHER_FILE` to it. Run the packaged command with only the applicable flags shown here:

   ```bash
   BLOON_AUTO_SYNC=0 bloon start-gather "$REPO_ROOT" --bloon --worktree --project "$PROJECT" > "$GATHER_FILE"
   ```

   Use `--bloon` and `--project "$PROJECT"` for a verified project, and `--worktree` for configured worktree integration. Read the saved JSON once and reuse its fields. On failure or malformed output, use the scoped fallback in [gather and select](references/gather-and-select.md).
3. **Select work for a registered project.** Follow [gather and select](references/gather-and-select.md). Check for a runnable queue candidate first with `bloon queue next --json` when the gathered queue has rows. Then use valid focus, including an available blocker when appropriate. Otherwise show bounded suggestions with recency context and wait for a pick. If the project is genuinely empty, follow the bootstrap approval branch in [environment and registration](references/environment-and-registration.md).
4. **Load only a selected task.** Read [load and plan](references/load-and-plan.md), then use Bloon Resume's [Load a selected task](../bloon-resume/SKILL.md#load-a-selected-task) route. Honor `--no-focus` or `task.autofocus: false`, including when focus is terminal. Verify the complete brief or report its absence or retrieval failure, and verify the runtime action list or report the missing capability.
5. **Finish with the checkout summary.** Follow [worktree and summary](references/worktree-and-summary.md) for Git fallback, sync status, conflicts, current-project P0 alerts, and continuation documents. If the user separately requests branch setup, follow [optional feature branches](references/optional-feature-branches.md).

Finish when the checkout and available task state are clear, and either the selected task has an actionable next item, candidates are awaiting a choice, or you have reported why no selection is available.
