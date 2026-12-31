# Step 4c. Land and verify

Use the owning repo's instructions and resolved `landing.workflow`, including its authorization
requirements. A configured skill or document owns that sequence and its approval gates. With
`merge`, prefer the procedure in the repo instructions. An open parent whose children and audit
are complete resumes here after preflight, with the existing audit evidence unless changes need
fresh verification. Record any blocker on the parent and leave it open. Resume here when the
block is resolved.

## Default merge route

Use only if the repo permits merging and no repo-specific procedure applies.

1. With `base` set to the approved landing ref, show the branch and summarize commits and diff:

   ```bash
   git log --oneline "$base"...HEAD
   git diff --stat "$base"...HEAD
   git merge-tree "$(git merge-base "$base" HEAD)" "$base" HEAD
   ```

   Resolve the base first and inspect the dry-run result for conflicts. Report conflicts and seek
   guidance before the merge.
2. Summarize the review and any audit, branch, commit count and diff size. Where landing is authorized, present
   merge as the default and offer another review. If insertions exceed 550 and only one review
   pass ran, recommend that extra pass. This is a landing option. The built-in review threshold
   from Step 3c-review counts additions plus deletions and applies during review.
3. If the operator selects extra review, run Step 3c-review with the same workflow, recording the
   result on the parent when the review child is already closed. Recheck landing state and return
   to the merge gate.
4. When authorized, check out the approved landing branch, update it from the approved remote
   ref with a merge-based pull, merge the feature with `git merge --no-ff` and an informative
   title, and push to the approved destination when the repo requires it. Stop on any failure.
   If project config names a `paired_repo`, repeat its approved landing steps in its matching
   worktree, using the same worktree number. Delete a merged feature branch with `git branch -d`
   only after successful landing and where the owning repo permits cleanup.

## Verify before closure

Confirm the destination required by the owning procedure contains the delivered change. Use
the appropriate commit/ref, merged PR or workflow evidence, including paired repos when required.
A local commit, a pending PR or an incomplete paired landing is insufficient when remote
integration is required. If blocked, record the workflow, affected repo and branch, which steps
succeeded, the remaining blocker and the next action. Never close the parent on an assumption.

After verified landing, apply the [completion checks](../../../docs/commands.md#closing-tasks).
When they pass, close the parent without another prompt, including a top-level parent.
Use `bloon done <parent-id> --note "<criteria/audit result and landing evidence>" --json`
and verify the saved result. Leave unresolved gates to the operator.
Record relevant commit or PR identifiers and actual branch cleanup in the parent note or comment.
Notify with `say` if available.
