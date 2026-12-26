# Route verification by criterion

Use the parent's `done_when` as the tag source, including when subtask titles omit tags. Refer to
the shared verification modes linked from the Execute entry. A request for coverage follows the
ordinary verification gate unless the operator explicitly requested TDD for this run. A mention in
a task, brief, rule or historical comment has no authority to opt in.

| Criterion | Gate |
|---|---|
| `[behavioral:new]`, `[behavioral:update]`, unguarded legacy `[behavioral]` | Ordinary scoped behavioral gate by default. With consent and at least one eligible criterion, use the TDD handoff below. |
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
and results. This gate requires neither a recorded red failure nor the separate TDD roles,
per-behavior commits, refactor or risk-review steps.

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

## Explicit TDD handoff

Extract only the parent's new and changed criteria, including unguarded legacy new behavior.
Keep preserve and non-behavioral gates outside the loop even on a mixed task. With no eligible
criteria, do not invoke TDD. A small implementation follows the same consent and eligibility
rules.

When the behavioral slice is ready under the scoped worker loop, invoke `/tdd <parent-id>` once
for the parent with the complete eligible behavior list and verified worker brief handoff.
Respect dependencies and operator gates before starting the slice. For mixed units, track each
mode's proof and keep the unit open until all its criteria have passed. If the plan cannot
schedule the slice as a whole without bypassing a gate, resolve the dependency or refresh the
plan under the established approval rules.

Use its returned criteria coverage, commits and verification commands as implementation
evidence. Close fully proven contiguous mapped units in one call under the worker result
procedure. With no clean mapping, add and close a synthetic `TDD behavioral implementation`
child with the summary and commits, and keep any remaining obligations open. Resume the other
gates afterward. Before dispatch, recover the recorded TDD coverage from mapped children or the
synthetic child. Do not replay completed behavior or invoke a second loop within the same run.

Check TDD skill availability only for an explicitly requested eligible slice. If unavailable,
report the fallback and give the implementation worker an explicit test-first handoff. Record
the intended failing assertion before implementation, implement and verify green. Do not report
the full separate-role loop as completed by this fallback.
