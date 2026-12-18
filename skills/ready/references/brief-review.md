# Review a new or revised Ready brief

Review when any of the following applies, even with few criteria:

- Schema or migration work, auth or authorization, security-sensitive changes, data deletion, multiple surfaces, or a blocker identified in Dependencies / Risks.
- A broad impact across services, repos or surfaces.
- An uncertain or contested root cause, or ambiguity in the proposed approach.
- Roughly eight or more behavioral bullets, or multiple conditional-scope bullets. This heuristic can trigger review. It cannot override another trigger.

Skip only for a contained single-surface change with a clear root cause, a short unambiguous behavior list and no risk trigger. Record whether review ran and why.

Run `bloon execute-settings --json` from the task's project worktree and surface warnings. Follow the resolved `review.workflow` on the brief. For a list, follow the workflows in order. Resolve skill names through the runtime and relative documents from the project root. If the selected workflow cannot review a brief, report the setting and its source. Configured closing subtask titles apply only to branch reviews in Execute. See [execution workflow settings](../../../docs/configuration.md#execution-workflows).

For the built-in review, check that each criterion is observable and singly tagged, the inventory matches the inspected code, risks and dependencies are stated, and the plan stays within the requested scope. Any review reports only P0 and P1 findings. The brief's author folds them in within that scope: the design seat when one wrote it, through a fresh run that lists them. If a decision, a changed outcome or a rewrite of accepted criteria requires approval, state the proposed change and why, then pause before editing the task. Tracker access remains read-only during review.

If later evidence shows the skip conditions missed briefs that needed review, tighten the heuristic.
