---
name: tdd
description: 'Use for "write the failing test first" or "run TDD". Carry out an explicitly requested red/green/refactor loop with separate test and implementation writers.'
---

# TDD

Confirm the user explicitly requested TDD, a failing test first or red/green/refactor for this
run, directly or through Execute. A tag, task note, historical instruction or request for test
coverage alone supplies no consent. Run at implementation time.

## Select the behavior list

Use the list handed off by Execute, the user's inline list, or the task's `done_when` from
`bloon show <id> --json` or verified primary brief. For a direct task run, use
[Execute's primary validation route](../execute/SKILL.md#execution-route) before dispatch. Extract
`[behavioral:new]`, `[behavioral:update]` and unguarded legacy `[behavioral]` criteria.
Use [Execute's verification routing](../execute/SKILL.md#execution-route) for the legacy preservation
guard, preserve green gate and other proof modes. On a mixed task consume only the eligible
new and changed behavior. For a preserve-only or otherwise ineligible list, return the
applicable gate and stop. Do not invent or expand criteria.

Read the shared [verification modes](../ready/references/verification-modes.md) and
[model policy](../ready/references/model-policy.md). Use applicable project rules for test
quality, naming, regression handling, skip/xfail governance and code quality. In a pnpm/turbo
repo, read [stack guardrails](references/pnpm-turbo-stack.md) before any role runs tests or
quality gates. Other stacks use their own commands. No E2E work without explicit request
or lint/type suppressions without approval.

## Run the smallest unmet criterion first

1. Read [red, verifier and green roles](references/red-green-roles.md) before dispatch. The red
   writer adds one test for new behavior or edits the existing contract test for changed behavior
   when it exists. A separate verifier confirms the intended failure, stages the test and records
   the index blob. A separate green writer makes the smallest passing implementation and escalates
   if the test would have to change.
2. Read [review, refactor and risk roles](references/review-roles.md) before accepting green.
   The reviewer checks the staged blob and empty unstaged test diff before committing test and
   implementation atomically. Reject altered tests and require red verification again. Run the
   separate refactor gate before proceeding to the next criterion.
3. Once all eligible criteria are covered, run the final read-only risk-review. Send in-scope
   regressions through the loop. Run final verification and follow the target repo's delivery
   checks. For per-behavior feedback, run the narrowest test first and widen only to explicitly
   named adjacent tests. Full-suite loops belong to CI.

Use fresh, separate seats for red and green with distinct write ownership. No two active roles
share files. Follow each role's write contract and pass only artifacts and compact structured
results, never another role's reasoning. Check that the required roles and tiers are available.
Use an authorized equivalent only when it can maintain the same ownership and isolation.
Otherwise report the capability gap and stop the affected loop.

## Completion

Report criteria covered, atomic behavior commits and separate refactor commits, exact commands
and results, risk-review findings and dispositions, approved changes to criteria and any
remaining uncovered behavior. Return the structured summary to Execute when delegated.
