# Red writer, red verifier and green writer

Read the project test rules and the TDD entry before dispatch. Use the implementation role at
the `opus` tier for test and implementation writers and a read/verify seat at `sonnet` for
the verifier. Use the shared policy and role availability checks from the TDD entry. Return
five to ten lines per handoff, backed by files and exact commands.

## Red writer

The red writer receives one criterion, affected paths and the narrow test command. It owns
test files and test fixtures only. Add exactly one observable-behavior test for a new criterion.
For changed behavior edit exactly one existing contract test, adding one only when no suitable
contract test exists. Test names describe the observable behavior. Run one test file in one
workspace, where applicable, against the unchanged implementation. Capture the exact failure.
Leave edits unstaged and uncommitted. Stop and return a narrow question if the behavior is
unclear.

```text
test_file: <path>
test_name: <observable behavior>
command: <exact scoped test command>
failure: <exact assertion failure>
blocked: <none or blocking question>
```

## Red verifier

Read the red result and test diffs. Confirm by running the exact scoped command that the intended
missing behavior caused the assertion failure. Reject setup, import, timing, leak or unrelated
regression failures, behavior-irrelevant names and any diff outside the test scope. Verify that
the test proves only the criterion under consideration.

On pass, stage only the verified red changes. Do not commit or edit files. Record
`git rev-parse :<test_file>` for the index entry, with the actual test path and blob supplied
to the next role. Record the identity for each approved red test artifact that green must leave
untouched. On failure leave the red edits unstaged, return the reason to red and re-verify after
correction. Never dispatch green after a verifier failure.

```text
verdict: <pass or fail>
reason: <one line>
failure_mode: <intended, setup, import, timing, leak, regression, wrong-scope or impl-detail-name>
staged: <true only on pass>
staged_test_blob: <index identity on pass>
```

## Green writer

Give green the staged test path and name, exact failure output and allowed implementation
paths. Implement the smallest passing change. Run the narrow command first, then only named
adjacent test files needed for regression feedback. Leave implementation changes unstaged and
uncommitted for the reviewer.

Do not edit tests, snapshots, fixtures or test setup, including shared runner config or
setup files. Snapshots and test setup belong to red, an explicitly assigned setup step or
an operator-approved route. Green may regenerate a committed fixture only as the mechanical
consequence of required code generation. Record why it was required and stop if it changes
asserted behavior. Any cross-scope edit requires correction before review.

If green cannot pass without changing the test, stop and escalate. Never delete, rewrite or
weaken the test to make it pass. Route a wrong test back to red for re-verification of the same
criterion. If the behavior itself needs to change, send the discovery, proposed change and
rationale to the operator and wait for approval. Green decides neither on its own.

```text
impl_files: <paths>
command: <exact scoped test command>
result: <pass or fail>
regressions: <none or list>
escalation: <none or why the test would need to change>
```
