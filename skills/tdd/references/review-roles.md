# Review, refactor and risk review

## Reviewer

Use a verification seat (`sonnet`) with authority to stage and commit existing changes.
Its inputs are the verifier's staged identity and red diff, the green diff and reports and
the criterion. It never authors behavior. Check that the test still proves the criterion,
the implementation is minimal and handles or documents edge cases, and the changed files
stay within the approved role scopes. Verify scoped tests, lint and typechecks for the
changed files.

Before committing, inspect the staged red diff and check **both** the index blob and the
unstaged test diff. With the repository-relative test path and the verifier's recorded
`staged_test_blob`, run these checks for the red test and any separately verified red artifacts:

```bash
git diff --cached -- "$test_file"
current_test_blob="$(git rev-parse --verify ":$test_file")" &&
  test "$current_test_blob" = "$staged_test_blob" &&
  git diff --quiet -- "$test_file"
```

If the blob differs or the unstaged diff is nonempty (or either command fails), reject the
result, do not commit, and return through red verification before retrying. An unchanged
index does not excuse unstaged edits. Inspect the diff to diagnose them.

On approval, stage only the green writer's existing implementation changes with `git add`.
Inspect `git diff --cached` to verify the staged set is exactly the verified red changes plus
approved green changes. Reconfirm the guard before `git commit`. Create one conventional commit
for the red test and green implementation together. If rejecting implementation, send green
only the needed fixes, rerun scoped tests and re-review. Send a wrong or changed test back
through red. Return `verdict`, `reason` and `needed_fixes` when rejected.

## Refactor gate

Use the writing tier (`opus`) after each combined commit, using its committed diff. Look for
dead branches or unnecessary instructions, guards unsupported by spec or tests, duplication,
premature abstractions, unclear names or responsibilities and obvious regressions in local
performance. Limit edits to cleanup justified by the diff. Do not change the behavior test.
A test proven wrong returns to red. Rerun narrow verification and commit any cleanup separately.
Return `refactor: applied | none-needed`, the changes if any, and the verification command and
result. Proceed to the next criterion only after this gate passes.

## Final risk review

Run once after all eligible criteria are covered, committed and through refactor. A fresh
read-only seat (`sonnet`) receives the eligible criteria and full branch diff. It reports
`findings`, `in_scope_criteria` with rationale, and `out_of_scope` observations. It never writes
a test or implementation. For a real in-scope gap within an existing criterion, send the
proposed check and rationale through the normal red, verifier, green, review and refactor path.
If the proposal would change or add an acceptance criterion, obtain operator approval before
changing it. Changing evidence while preserving the criterion can proceed in the owning role
through its normal gates.

Record actionable observations with material correctness, reliability, security, data integrity
or UX impact. Leave out-of-scope findings as task comments or follow-ups where authorized.
Respect tracker write permissions and use the Bloon shadow for internal observations.

## Durable role handoff

| Sender | Carrier and recipient |
|---|---|
| Red | Unstaged test and exact failure to verifier. |
| Verifier | Staged red and recorded index identity to green and reviewer. |
| Green | Implementation diff and scoped test results to reviewer. |
| Reviewer | Atomic red-plus-green commit to refactor. |
| Refactor | Separate cleanup commit or recorded none-needed result to next loop. |
| Risk review | Proposed proof and rationale to red, scope decisions to operator, out-of-scope observations to the task. |

Use filesystem outputs, index state, commits and structured returns. Do not pass another role's
reasoning or accumulated conversation.
