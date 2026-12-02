# Workflows

How Bloon is actually used. The CLI commands shown are what the AI runs; what you type is the natural-language ask.

## Drive substantial work end-to-end

For multi-phase work, the pattern is: write a brief, create a bloon issue with done_when, attach the brief, then `/execute`. The `/ready` skill automates exactly this sequence (brief -> task -> done_when -> subtasks): it calls `/tech-briefing` to author the brief, creates the task, attaches the brief as primary, and derives a verification-mode-tagged `done_when`. `/execute` then drives the task, using normal implementation and verification gates by default. Invoke `/tdd` directly or explicitly ask `/execute` to include TDD when the heavier red/green/refactor loop is worth the cost. The manual steps below remain valid; `/ready` is the one-shot path.

```
You:  write a tech brief for adding rate limiting on /search to /tmp/
      then create a bloon issue from it and attach the brief
      also reference /var/log/api.log so the issue points at the failing requests
AI:   1. Writes /tmp/rate-limit-brief.md
      2. bloon add "Add rate limiting on /search" -p api --priority 1 \
           --done-when "<bullets pulled from the brief>"
      3. bloon attachment add bl-NNN /tmp/rate-limit-brief.md \
           --label "Tech brief: rate limiting design"
      4. bloon ref bl-NNN --add "file:/var/log/api.log|API access log"

You:  /execute bl-NNN
AI:   decomposes, dispatches subagents (research/design/impl/audit),
      runs a review pass (an external reviewer skill if you have one
      installed, otherwise a built-in self-review), merges to main.
```

Two flavors of the same pattern:

- **Brief-first** when you have enough up-front thinking that the brief drives the `done_when`.
- **Done_when-first** when you don't need a separate brief; just dictate the bullets and `/execute` drafts them via escort mode if absent.

## Smaller workflows

```
# Capture a follow-up mid-session
You:  add a bloon issue to follow up on the rate-limiting work
AI:   bloon add "Follow up on rate-limiting work" --priority 2

# Bookend a session
At session start: /start    # loads focus or queue, suggests a task if neither
At session end:   commit or file what is left, then `bloon status`  # (a /wrap skill is not bundled)

# Triage and pick the next task
You:  /triage                          # review and clean stale tasks
You:  /execute bl-NNN                  # drive a defined task to done
```
