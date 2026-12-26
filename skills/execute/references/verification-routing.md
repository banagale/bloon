# Route verification by criterion

Use the parent's `done_when` as the tag source, including when subtask titles omit tags. Refer to
the shared verification modes linked from the Execute entry. A request for coverage follows the
ordinary verification gate unless the user explicitly requested test-first work for this run. A
mention in a task, brief, rule or historical comment has no authority to opt in.

| Criterion | Gate |
|---|---|
| `[behavioral:new]`, `[behavioral:update]`, unguarded legacy `[behavioral]` | Ordinary scoped behavioral gate by default. When the user asked for test-first work, use the section below. |
| `[behavioral:preserve]` or legacy preservation guard | Established tests plus preservation evidence. |
| `[static]` | Run explicit static commands appropriate to the changed files and retain results. |
| `[manual]` | Drive the running route with interactive QA and assert the observable DOM, URL or state transition. Capture screenshots and an inspection summary. A screenshot alone is insufficient. |
| `[recon]` | Verify the brief or decision artifact exists and records the finding. |
| `[hygiene]` | Scan changed artifacts for naming, private paths or leaks. |
| `[governance]` | Verify the linked closure note, evidence, follow-up or deferral. |
| Untagged implementation, verification or documentation | Use the implementation route and the unit proof. |

Use the verified brief to prepare gates and delegate using the worker handoff. Record gate output
in the close note. For new or changed UI behavior, drive the actual route when a dev server is
available and assert the promised transition with representative data. Record the command and
observed result. A failed live probe blocks even if unit tests are green.

## Ordinary scoped behavioral gate

Dispatch through the resolved implementation setting. Batch eligible units with shared edit
surfaces. Follow the project's test guidance. Reuse existing checks that establish the criterion
and add or update tests when needed. Run the narrowest scoped command that establishes the criterion
and any required project checks. Record what changed, the evidence, relevant test paths, commands
and results. This gate requires neither a recorded failing test nor a commit per behavior.

## Legacy preservation guard and green gate

Treat a bare `[behavioral]` tag as new behavior unless the task title, description, primary
or criteria indicate preservation. Signals include split, extract, refactor, move, rename,
decompose, behavioral equivalence, size reduction, unchanged assertions or hashes, pure moves,
deletion with no shim, preserved test or assertion multisets, or a test relocation with
invariant test counts or coverage. Record `routing: behavioral->green-gate (refactor/preserve
detected: <signal>)` when redirecting a legacy tag.

Give the implementation worker the preserve criteria and routing signal. Do not add or remove
tests, rewrite or weaken assertions, or weaken coverage without an approved change to the
definition. Run existing tests for the affected and named adjacent files, recording the explicit
file list and counts. A bare workspace test command is a full-suite run and belongs to CI for
this gate. Follow the target repo's delivery checks separately. Compare artifacts for
preservation even if no explicit comparison was requested, such as comparing normalized
test-body hashes for a move, and check any requested inventory, deletion/no-shim or hash
invariants. Passing tests alone cannot establish unchanged assertions. Record the evidence on
the preserve units or, if unmapped, a synthetic `Behavior-preserving implementation` child.

## Test-first work on request

Use this when the user asked for TDD, a failing test first or red/green/refactor in this run. It
covers only the parent's new and changed criteria, including unguarded legacy new behavior. Keep
preserve and non-behavioral gates out of it, even on a mixed task. With no eligible criteria,
use the other gates and say so.

If the project or user has a testing skill for this, follow it. Otherwise have the implementation
worker take one criterion at a time:

1. Write one test for the behavior, or edit the existing contract test for changed behavior. Run it
   against the unchanged implementation and record the failure. It must fail because the behavior
   is missing, not because of setup, an import or timing.
2. Make the smallest change that passes. Do not edit or weaken the test to get there. If the test is
   wrong, correct it and record a new failure first. If the behavior itself needs to change, ask
   the user.
3. Run the narrow test, then the named adjacent tests. Clean up while they stay green, and commit the
   test and implementation together.

Respect dependencies and operator gates, and keep a mixed unit open until all its criteria have
passed. Record each criterion's failure, passing command and commit on its unit. If no unit maps
cleanly, add and close a synthetic `Test-first implementation` child with that record. On resume,
read the record and skip behavior that is already covered.
