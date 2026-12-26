# Workflows

## Drive substantial work end to end

For complex multi-phase work with three or more completion criteria, use
Execute after the criteria are approved. Implement simple tasks directly.

Use bare `/ready` to prepare work discussed in the current conversation,
`/ready TEAM-123` for an external issue, or `/ready pd-12` to prepare an
existing Bloon task in place. Preparation reads the input, writes or reuses
a primary brief, agrees on verification-mode-tagged `done_when` criteria
and applies a work-unit plan. Changes to approved criteria need approval.

Request `/ready and /execute` or `/ready pd-12 and /execute` to carry
the verified task into execution in the same turn. The handoff uses the
task ID and attached primary brief. A pending review or decision can pause
preparation. Execution follows the project's review and landing policy and
pauses at any [operator gate](decompose.md#gate-units).

Ask `/execute` for test-first work if you want each failing test written before
the code. It uses your own testing skill if you have one.

## Smaller workflows

- Capture a follow-up with `bloon add "Follow up on batch validation" -p product --priority 2`.
- Use `/start` to select and load work at the start of a session. At the end,
  commit or capture what is left, then check `bloon status -p product`.
- Use `/triage` to review stale tasks and update priorities.
