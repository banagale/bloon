# Resolve a Ready subject

Use the [entry rules](../SKILL.md#task-and-tracker-ids) before creating or editing a task. Pass the resolved subject, any canonical task ID, and any exact tracker ref to Tech Briefing when a new brief is needed. Choose a short kebab-case slug from the ID or problem.

## Conversation

Distill the problem and requested outcome from the explicit subject and surrounding conversation. Honor a single issue ID supplied as the subject of bare Ready by applying the ID rules. A conversation-only task lives in Bloon with its brief. Creating a tracker issue is a separate explicit user decision.

## Tracker issue

Use a read-only issue lookup for the exact tracker ID, its title, description, comments and state. Distinguish confirmed absence from authentication, transport or tool failure. Do not treat search suggestions as exact results. For an uppercase collision candidate, report both IDs if both resolve. If the tracker check fails, give explicit forms such as `--ref linear:TEAM-123` for the tracker and the lowercase canonical Bloon ID for the task.

With a confirmed issue, follow [Finding an existing shadow](../SKILL.md#finding-an-existing-shadow). Compare both reference type and value in each candidate's `refs`. A matching prefix, different reference type or nearby ID is insufficient. With zero exact matches after all reads succeed, plan a new shadow carrying the tracker ref. With one, use the existing task flow. With several, ask which to use.

## Existing task

Use the canonical ID returned by `bloon show <id> --json`, even when the input used an alias. Preserve its project. For `done` tasks, follow [the completed-task rules](prepare-task.md#changes-to-accepted-work) and keep the task closed. Read the full task with `bloon read <task-id> --markdown`. Inspect relevant secondary attachments, especially when there is no primary. If the task read abbreviates the primary, use `bloon attachment show <hash>` for its complete content. Check the primary against the requested outcome, accepted criteria, and current code. Reuse a sound brief, or explain why the primary needs replacing and bring the task context to Tech Briefing.

Keep working commentary and governance notes on the Bloon task with `bloon comment <task-id> "…"`. Do not let a reused skill or review workflow make tracker writes as part of Ready.
