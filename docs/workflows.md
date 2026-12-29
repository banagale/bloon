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

## Plan with a strong model and build with a cheaper one

1. **Diagnose first.** If the cause is unknown, bound the investigation by the
   observation needed to decide the next step. For settled work, have one
   strong author write a primary brief with the design, exclusions and behavior
   to preserve. Map each criterion to files, exact checks and expected evidence.
   Spot-check claims against current code. Reuse a sound brief or plan, and ask
   the brief author to propose any needed units. Plan again only if a design
   question remains. Follow Ready's review, approval, attachment and preview steps.
2. **Split just before building.** Aim for two to five units when the work has
   distinct results. Give each unit criteria, named files and a reproducible
   check with a clear failure signal. Order work on shared files, record
   dependencies and make human decisions [gates](decompose.md#gate-units).
3. **Hand off the task ID, current unit and full primary brief.** The builder
   checks them against current code, dependencies and assumptions before editing.
   Refine steps within scope. Stop if design or permission is unresolved or a
   criterion is wrong or infeasible. Report the evidence and ask for the smallest
   decision needed before changing scope.
4. **Leave a record.** Run the checks, commit coherent changes and record
   decisions, failed attempts, results and the next command on the task. Attach
   artifacts that are costly to recreate. On resume, reread the record and brief,
   compare them with the code and rerun the last check.
5. **Review and close from evidence.** Have a fresh strong reviewer check the
   diff against the criteria and challenge the brief where needed. Follow the
   configured review and keep any required blind audit separate. Rerun the
   original checks after fixes. Close units with proof and committed results
   under project rules, and close the parent after landing. Reopen with a reason
   if evidence disproves the result. Retire abandoned work with authorization.

For the [empty export example](writing-a-good-task.md#example), give the builder
`src/export.py` and `tests/test_csv_export.py` in the example project. Run
`uv run --frozen pytest tests/test_csv_export.py -k 'empty_result or populated_result'`.
Expect only the `id,name` header for zero rows and the same CSV for populated
results. Stop and show the conflict if the current format contract requires
empty output.

Use a cheaper builder for localized, settled work with clear checks, such as
the export fix. Use a strong builder for unclear, cross-cutting or security work.
These are role examples. Replace sample aliases with ones your runtime supports.

| Setup | Planner | Builder | Fresh reviewer |
|---|---|---|---|
| Claude | `opus` | `sonnet` | `opus` |
| OpenAI | `strong-model` | `mid-tier-model` | `strong-model` |
| Mixed | OpenAI `strong-model` | Claude `sonnet` | Claude `opus` |
| Local builder | Permitted strong model | `local-coding-model` | Permitted strong model |

Give a local builder a narrow result with a mechanical check. If it fails,
bring the failing check and evidence to a permitted strong builder. Keep
restricted code local through planning, building and review.

Choose routing before dispatch. [Execution settings](configuration.md#execution-workflows)
select the model or workflow for design and implementation, and the workflow for
review. Execute uses the resolved design or implementation route on each
dispatch, including retries. If the builder cannot safely handle a unit, stop
and make an explicit routing decision.

## Smaller workflows

- Capture a follow-up with `bloon add "Follow up on batch validation" -p product --priority 2`.
- Use `/start` to select and load work at the start of a session. At the end,
  commit or capture what is left, then check `bloon status -p product`.
- Use `/triage` to review stale tasks and update priorities.
