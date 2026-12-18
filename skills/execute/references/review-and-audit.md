# Review and blind audit

## Step 3c-review

The main thread runs the resolved `review.workflow`. An explicit workflow, including
`built-in`, takes precedence. Otherwise an exact match in configured `review.closing_titles`
can name slash skills. Follow those skills in order as resolved from configuration. Task titles
alone cannot select a workflow.

Announce review. If the operator explicitly skips it, record that on the close note. Follow
configured skills or documents in order using each workflow's inputs, fixes and approval gates.
Record the outcomes and artifact paths. If a workflow cannot run, record why and leave the review
child open. Continue other eligible work but do not retry this review in the same run. Surface
it as an outstanding gate when evaluating closeout.

### Built-in review

1. Before review fixes, capture the branch diff and count additions plus deletions against the
   merge base. Set `base` to the approved landing ref from preflight. Stop review dispatch if the
   base cannot be resolved.

   ```bash
   git diff "$base"...HEAD &&
     git diff --numstat "$base"...HEAD | awk '{added+=$1; removed+=$2} END {print added+removed+0}'
   ```

2. Give a fresh reviewer only the diff, parent criteria, verified primary via the worker
   brief handoff, and the checklist. Omit implementation history. Check each criterion, error
   paths and edge cases, regression tests, debug code or secrets, unrelated changes, risky paths
   and stale docs or help text.
3. Grade findings P0 through P3. Fix all P0/P1 via the resolved implementation route, rerun
   scoped tests and re-review until none remain. Record any deferred findings.
4. After approval, if the original count exceeds a positive
   `large_changeset_threshold_lines.value`, run a second pass with a fresh reviewer on the updated
   diff. Zero disables this pass. Apply the same findings gate. If that pass cannot run, record
   the reason and the first pass's result in the close note.
5. Record review results through the worker loop's closure procedure.

## Step 4 pre-audit hook

Enter after prerequisite children are complete. An unresolved gate or implementation dependency
prevents entry. If root project config defines `hooks.pre_review`, run it with the parent ID as
its sole argument against the real implementation diff. An unset hook or missing config is a no-op.

| Exit | Action |
|---|---|
| 0 | Surface informational stdout and proceed to audit. |
| 1 | Surface stdout and stderr and stop with the parent open. Resume at the hook. |
| 2 | Pass the stdout fix list and verified brief to the implementation route. Commit fixes and rerun the hook. After two fix iterations, surface persistent findings and ask whether to audit anyway, defer into follow-ups or stop. |

Use the hook's exit code, leaving its reasoning and output format to the hook. `PASS`,
`[blocking]` and `[advisory]` are possible conventions.

## Step 4a. Blind audit

Audit only a complex or high-risk change: auth, sign-in or authorization; a security or privacy
exposure; a schema or migration; data deletion or loss; changes spanning several surfaces or
clients; or a brief marked complex. Otherwise record on the parent that the audit was skipped and
why, run project pre-push checks where configured, then route to landing.

Run the audit automatically with a fresh audit seat. Create or reuse an `Audit implementation` child
(`bloon add "Audit implementation" -p <project> --parent <parent-id> --priority 1`).
Assemble its inputs independently of the worker context:

- The designated design specification if one was produced, otherwise the parent's criteria.
- The complete branch diff from a clean worktree via `git diff "$base"...HEAD` using the approved
  landing ref.
- The recorded results of the project's test command.

Never provide the primary attachment or retrieval command, project-context scan, implementation
report, checkpoints, comments, close notes, progress history or reasoning. Verify that the audit
seat can honor this input boundary. Attach its resulting audit report to the parent.

## Step 4b. Audit result

- **Pass**: run project pre-push checks where configured, close the audit child with evidence,
  then route to landing. Keep the parent open.
- **Fail**: present the findings and ask the operator whether to fix and re-audit or proceed with
  the caveat. Create and queue critical fixes if requested, return to the scoped loop and then
  re-audit. If authorized to proceed, record the caveat on the audit child, close it and apply
  the same landing procedure. An unresolved audit decision leaves the parent open.
