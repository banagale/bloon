---
name: start
description: Initialize a Claude Code session with worktree context. Use at the start of any session, when user says "/start", "new session", "where am I", "what was I working on", or "catch me up". Automatically detects worktree projects and loads relevant context.
---

# Session Start

Initialize your session with full project and worktree context.

## Trigger Phrases

- "/start"
- "new session"
- "where am I"
- "what was I working on"
- "catch me up"
- "orient me"
- Opening message in a fresh session when context is needed

## Workflow

### Step 1: Detect Environment

Check if in a worktree-managed project. Worktree config can live in either `.worktrees.json` or `project-config.yaml` (under the `worktrees:` key):

```bash
# Find repo root and check for worktree registry
REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null)"
IS_WORKTREE=false
if [[ -n "$REPO_ROOT" ]]; then
    if [[ -f "$REPO_ROOT/.worktrees.json" ]]; then
        IS_WORKTREE=true
    elif [[ -f "$REPO_ROOT/project-config.yaml" ]] && grep -q "^worktrees:" "$REPO_ROOT/project-config.yaml" 2>/dev/null; then
        IS_WORKTREE=true
    fi
fi
```

### Step 1.5: Bloon-Aware Session Start (Decision Tree)

If in a bloon-managed project (check for `project-config.yaml` or `bloon focus` returning a result), run the unified decision tree. This replaces the old "suggest /bloon-resume" behavior with inline task selection, context loading, and TaskCreate forcing.

**If bloon is NOT available** (no `project-config.yaml`, bloon not installed), skip this step entirely and continue to Step 2.

#### 1.5a: Gate and Gather State

**Gate check (REQUIRED before any bloon calls):**

```bash
# Use REPO_ROOT from Step 1 (already computed)
# All three conditions must be true to enter bloon path:
BLOON_PROJECT=false
if [ -n "$REPO_ROOT" ] && command -v bloon &>/dev/null && [ -f "$REPO_ROOT/project-config.yaml" ]; then
    BLOON_PROJECT=true
fi
```

If `BLOON_PROJECT` is false (no git repo, bloon not installed, or no project-config.yaml), skip Step 1.5 entirely and continue to Step 2.

**IMPORTANT: All paths below are relative to REPO_ROOT.** Use `$REPO_ROOT/.claude/current-task`, not `.claude/current-task`. This prevents breakage when invoked from a subdirectory.

**Gather all data in parallel (single call):**

Instead of running individual bloon/worktree commands sequentially, use `start-gather.sh` to collect all independent data in parallel. This replaces 10+ sequential bash calls with one.

```bash
# Write output to temp file (avoids shell variable mangling of Unicode/control chars)
# Use IS_WORKTREE from Step 1 (checks both .worktrees.json and project-config.yaml worktrees: section)
~/code/projects/bloon/scripts/start-gather.sh "$REPO_ROOT" $([ "$BLOON_PROJECT" = "true" ] && echo "--bloon") $([ "$IS_WORKTREE" = "true" ] && echo "--worktree") > /tmp/start-data.json 2>/dev/null || echo '{}' > /tmp/start-data.json
```

The `/tmp/start-data.json` file contains all gathered state. Extract fields by reading from the file (NOT from a shell variable - Unicode characters in worktree status will break jq if piped through a bash variable):

```bash
# Decision tree inputs
QUEUE_JSON=$(jq '.queue' /tmp/start-data.json)
TASK_ID=$(jq -r '.focus.task_id // empty' /tmp/start-data.json)
TASK_JSON=$(jq '.focus.task_json' /tmp/start-data.json)

# Suggestion/recency data (used in Suggest state)
SUGGESTIONS=$(jq '.suggestions' /tmp/start-data.json)
RECENT_DONE=$(jq '.recent_done' /tmp/start-data.json)
RECENT_CREATED=$(jq '.recent_created' /tmp/start-data.json)

# Contextual data (used in Steps 2-4)
WORKTREE_CONTEXT=$(jq '.worktree_context' /tmp/start-data.json)
WORKTREE_STATUS=$(jq -r '.worktree_status // empty' /tmp/start-data.json)
CURRENT_MD=$(jq -r '.current_md // empty' /tmp/start-data.json)

# Alerts
P0_ALERTS=$(jq '.p0_alerts' /tmp/start-data.json)
TM_BACKUP=$(jq -r '.tm_backup // empty' /tmp/start-data.json)

# Continuation docs
CONTINUATION_DOCS=$(jq -r '.continuation_docs // empty' /tmp/start-data.json)
```

**Error handling:** If `start-gather.sh` fails entirely, fall back to running individual commands. If individual fields within START_DATA are null or empty arrays, treat that signal as absent and fall through to the next branch. The script handles per-call failures internally, returning null/empty for failed calls while still providing results from successful ones.

**IMPORTANT: Do NOT re-run commands that `start-gather.sh` already handles.** The script gathers all of the following in parallel: queue, focus, suggestions, recent done/created tasks, worktree context/status, current.md, P0 alerts, Time Machine backup status, and continuation docs. Always use the corresponding field from START_DATA instead of running a separate bash command. Specifically, do NOT run `check_tm_backup.sh` separately since TM_BACKUP is already in START_DATA. Only fall back to individual commands if `start-gather.sh` itself fails entirely (returns empty/invalid JSON).

#### 1.5b: Decision Tree (queue > focus > suggest)

Execute this decision tree in order. Stop at the first match:

**Queue: Has items**

If QUEUE_JSON is a non-empty array:
1. Get the next unblocked item: `bloon queue next --json 2>/dev/null`
   - `bloon queue next` already skips blocked items and returns the first actionable task.
2. If `queue next` returns a task:
   - If it matches TASK_ID (current focus): "Resuming {task} (queue position 1)"
   - If it differs from focus: "Queue says {queue_task} but focus is on {focus_task}. Switching to queue." Set focus to queue task.
   - The selected task becomes TARGET_TASK.
3. If `queue next` returns nothing (all items blocked or error): **fall through to Focus** or **Suggest**. Note to user: "Queue has {N} items but all are currently blocked."

**Focus: Resume current task (no queue or queue fully blocked)**

If TASK_ID is set (from `$REPO_ROOT/.claude/current-task`) and TASK_JSON is valid:

**Note on focus source of truth:** `bloon focus` writes `$REPO_ROOT/.claude/current-task`. The file is a cache of bloon's focus state. If they diverge, trust the file (it's what the AI sees at session start). Setting focus via `bloon focus` in Step 1.5c will reconcile them.

1. Parse TASK_JSON for `status`, `blocked_by`, `updated_at`
2. **Pre-flight checks:**
   - If `status` is "done": "Task {id} is already completed. Clearing focus." Run `bloon unfocus`, fall through to Suggest.
   - If `blocked_by` is non-empty (array of task IDs with open status): select the first blocker that is itself open and not blocked as TARGET_TASK. Message: "Task {id} is blocked by {blocker_id}. Working on blocker first." If all blockers are themselves blocked or done, fall through to Suggest. (Deterministic, no prompt needed.)
   - If `updated_at` is >24h ago (stale focus): Show warning "Task {id} last updated {time_ago}." Use the pre-gathered `SUGGESTIONS` from START_DATA (take the first 3) and present alternatives: "Resuming {id}, but you may also want to consider: {suggestion_1}, {suggestion_2}." Default: resume the stale task. The 24h threshold is a reasonable default; not currently configurable.
3. If pre-flight passes (not done, not blocked): focused task becomes TARGET_TASK.

**Suggest: No queue, no focus**

If neither queue nor focus exists:
1. **Use pre-gathered recency and suggestion data from START_DATA:**
   - `RECENT_DONE` (already extracted above) contains the 3 most recently completed tasks
   - `RECENT_CREATED` (already extracted above) contains the 5 most recently created tasks
   - `SUGGESTIONS` (already extracted above) contains the top 5 ranked candidates from `bloon suggest`

   If RECENT_DONE is non-empty, note the most recent 1-2 completed tasks. These inform the suggestion presentation but don't change ranking. Recently created tasks are likely top of mind. Surface these even if `bloon suggest` ranks older tasks higher by priority.

2. Present ranked candidates with recency context:
   ```markdown
   ### What to Work On?

   Recently completed: **{recent_id}** - {recent_title}
   Recently created: **{new_id}** - {new_title} (and N others)

   No active queue or focused task. Top candidates:
   1. **{id}** - {title} (P{priority}) - {reason}
   2. **{id}** - {title} (P{priority}) - {reason}
   3. **{id}** - {title} (P{priority}) - {reason}

   Pick one to start, or use `bloon queue set {id1} {id2} {id3}` to plan a sequence.

   Not seeing what you expected? Run `/triage` to review priorities and clean up the backlog.
   ```
   **Recency awareness:** When presenting candidates, distinguish between "top of mind" (recently created or modified) and "surfacing from backlog" (high priority but untouched recently). Both are valuable but for different reasons.
   If any candidates are related to the recently completed task (same parent, same tags, spawned from it), note the relationship.

3. Wait for user selection. Selected task becomes TARGET_TASK.
4. If SUGGESTIONS is empty: "No ready tasks. Consider: `/triage` to clean up backlog, sync external PM, or add new work."

#### 1.5c: Load Context and Force TaskCreate (for TARGET_TASK)

Once a TARGET_TASK is selected (from any state above):

1. **Set focus:** `bloon focus $TARGET_TASK`
2. **Load full context:** `bloon context $TARGET_TASK --json` (fall back to `bloon show $TARGET_TASK --json`)
3. **Load parent context** if `parent_id` exists: `bloon show $PARENT_ID --json`
4. **Parse task data:** Extract `done_when`, comments, blocked_by, refs, notes
5. **Assess progress:** Count `done_when` items with explicit completion markers (checked checkboxes, "DONE:" prefix, comments explicitly stating completion). Progress = completed/total. If no explicit markers, report "progress unknown"

6. **FORCE TaskCreate (CRITICAL):**

   You MUST call the Claude Code `TaskCreate` tool (the built-in task list) for each actionable item. Do NOT just display tasks as text or markdown checkboxes.

   **Parsing `done_when` into items:**
   - Top-level items: lines starting with `- `, `* `, or `N. ` at zero indentation
   - Indented sub-bullets are part of the parent item (include in the task description, not as separate tasks)
   - Ignore fenced code blocks when splitting
   - Example: if `done_when` is `"- Feature X works\n- Tests pass\n  - Unit tests\n  - Integration tests"`, create 2 tasks: "Feature X works" and "Tests pass (unit tests, integration tests)"

   **For each item:**
   - Create a task via `TaskCreate` tool with the item text as subject
   - If comments/notes explicitly mark an item as done (e.g., "DONE:", checkbox checked, comment saying "completed X"), mark it completed via `TaskUpdate`
   - If no explicit completion markers exist, leave as pending (do NOT guess from vague references)

   **Fallbacks when `done_when` is empty/null:**
   - Synthesize from: task title and notes, parent's done_when, or implementation plan in comments
   - **Minimum: always create at least one task.** Last resort: "Complete: {task title}"

   **After creating all tasks:** mark the first incomplete task as `in_progress`

7. **Output unified summary:**
   ```markdown
   ### Resuming: {task title} ({task ID})

   **Priority:** P{priority}
   **Status:** {status}
   {if parent: **Parent:** {parent title} ({parent ID})}

   **Progress:** {percentage estimate based on done_when completion}
   **Blockers:** {list or "None"}
   **Refs:** {external links if any}

   **Next Action:** {first incomplete task from the list}
   ```

Continue with the remaining session start steps (worktree context, etc.) AFTER this bloon section. The bloon decision tree runs first so the user immediately knows what they're working on.

**Ordering rationale:** Sync status appears first (right after the header) because stale or dirty worktrees affect which code the AI is actually running, which can invalidate everything downstream. After sync status, the bloon decision tree runs next because "what am I working on?" is the highest-value question. The full order is: header, sync status (brief, with actionable recommendations), bloon decision tree, sibling activity, continuation docs. **Guardrail:** If worktree context (Steps 2-5) later reveals a conflict (sibling worktree working on same task or area), surface it immediately after the summary and suggest coordination.

### Step 2: Get Worktree Context (if worktree-managed)

**This data is already gathered by `start-gather.sh` in Step 1.5a.** Use the pre-extracted `WORKTREE_CONTEXT` JSON from START_DATA instead of running `wt-context.sh` again.

If `WORKTREE_CONTEXT` is non-null, parse it for:
- Current worktree name
- Landing branch
- Canonical branch
- List of sibling worktrees
- Path to `current.md` if present

If `WORKTREE_CONTEXT` is null and the project is worktree-managed, fall back to running `wt-context.sh` directly.

### Step 3: Check Worktree Status

**This data is already gathered by `start-gather.sh` in Step 1.5a.** Use the pre-extracted `WORKTREE_STATUS` string from START_DATA instead of running `wt-status.sh` again.

This shows sync state for all worktrees:
- Which worktrees are ahead/behind canonical
- Which have unpushed changes
- Which need syncing

If `WORKTREE_STATUS` is empty and the project is worktree-managed, fall back to running `wt-status.sh --no-fetch` directly.

### Step 4: Read Work Tracking

**This data is already gathered by `start-gather.sh` in Step 1.5a.** Use the pre-extracted `CURRENT_MD` string from START_DATA instead of reading `current.md` again.

If `CURRENT_MD` is non-empty, internalize:
- Active work for the current worktree
- What sibling worktrees are working on
- Any potential conflicts or coordination needs

### Step 5: Check for Continuation Docs

**This data is already gathered by `start-gather.sh` in Step 1.5a.** Use the pre-extracted `CONTINUATION_DOCS` string from START_DATA instead of running a separate `ls` command.

If `CONTINUATION_DOCS` is non-empty, it contains newline-separated paths to the most recent continuation documents (up to 3) for this project. Note the most recent one and offer to resume.

If `CONTINUATION_DOCS` is empty and `start-gather.sh` was not run (e.g., non-bloon project without the script), fall back to:

```bash
# Fallback only if start-gather.sh was not run
PROJECT_NAME="$(basename "$(git rev-parse --show-toplevel 2>/dev/null)")"
ls -t /tmp/continuation-${PROJECT_NAME}*.md 2>/dev/null | head -3
```

### Step 6: Present Summary

Include P0 alerts and Time Machine status from START_DATA in the summary:
- **P0 alerts:** If `P0_ALERTS` is a non-empty array, display only P0 tasks for the **current project**. Cross-project P0s are noise when you're focused on one repo. If no P0s exist for the current project, skip this section entirely.
- **Time Machine backup:** If `TM_BACKUP` is non-empty, include the backup status. If the last backup is more than 24 hours old, highlight it as a warning.

For worktree-managed projects:

```markdown
## Session Start: {worktree_name}

**Project:** {repo_name}
**Worktree:** {worktree_name} ({path})
**Branch:** {current_branch}
**Landing:** {landing_branch}
**Canonical:** {canonical_branch}

{if ALL worktrees are synced and clean, SKIP the sync status section entirely}
{if ANY worktree has issues (behind, ahead, dirty), show:}
### Sync Status
{Summary from WORKTREE_STATUS - only show worktrees with issues, not clean ones}

{if any worktree is behind:}
Run `/wt-sync` to pull in recent changes before starting work.
{end if}
{if any worktree is dirty:}
Worktree {name} has uncommitted changes. Commit or stash before syncing.
{end if}
{if any worktree is ahead and needs push:}
Worktree {name} has unpushed commits. Run `/wt-sync` to share changes.
{end if}
{end if}

{if P0_ALERTS non-empty:}
### P0 Alerts
- **{task_id}** - {title} (P0)
{end if}

{Bloon decision tree output: What to Work On / Resuming task / etc.}

### Sibling Activity
{Sections from CURRENT_MD for other worktrees, brief}

### Continuation Available
{If continuation doc found: path and when saved}

{TM_BACKUP status if available}

---

Ready to proceed. Use `/handoff {path}` to resume previous context, or describe what you'd like to work on.
```

## Non-Worktree Projects

For standard git projects (no `.worktrees.json`):

**Note:** Even for non-worktree projects, `start-gather.sh` should have been run in Step 1.5a if bloon is available. Use START_DATA fields (CONTINUATION_DOCS, TM_BACKUP, P0_ALERTS) instead of re-running those checks. Only run git commands that the script does not gather.

1. **Get git status:**
   ```bash
   git status
   git log --oneline -5
   ```

2. **Check for continuation docs:** Use `CONTINUATION_DOCS` from START_DATA (already gathered). Only fall back to `ls /tmp/continuation-*.md` if `start-gather.sh` was not run.

3. **Present simpler summary:**
   ```markdown
   ## Session Start: {project_name}

   **Branch:** {current_branch}
   **Status:** {clean/dirty}

   {if P0_ALERTS non-empty:}
   ### P0 Alerts
   - **{task_id}** - {title} (P0)
   {end if}

   ### Recent Commits
   {last 5 commits}

   ### Continuation Available
   {If CONTINUATION_DOCS non-empty: path and when saved}

   {TM_BACKUP status if available}

   ---

   Ready to proceed.
   ```

## Integration Points

- **Bloon decision tree (inline):** Runs queue > focus > suggest decision tree and forces TaskCreate when a bloon project is detected. This replaces the old "suggest /bloon-resume" pattern.
- **`/bloon-resume` (utility):** Use `/bloon-resume bl-XXX` mid-session to switch to a specific task. The /start skill handles session-start task selection; /bloon-resume handles mid-session task switching.
- **Works with `/handoff`:** This skill detects continuation docs; `/handoff` creates them
- **Reads `current.md`:** Does NOT automatically update it (that's a user/explicit operation)
- **Uses `wt-*.sh` scripts:** Leverages existing worktree tooling from agent-setup
- **Bloon CLI primitives used:** `queue list`, `queue next`, `show`, `context`, `suggest`, `focus`, `unfocus`

## Key Behaviors

1. **Quick execution:** Use `--no-fetch` to avoid network delays at session start
2. **Sync status first, then decision tree:** Sync status appears right after the header because stale code affects everything. The bloon decision tree follows immediately after so the user knows what they're working on
3. **TaskCreate is mandatory:** When a task is selected, always create actionable TaskCreate items from done_when
4. **Auto-set focus:** Decision tree auto-sets focus on selected task. Opt out via `--no-focus` flag or `task.autofocus: false` in project-config.yaml
5. **Queue is authoritative:** If a queue exists, it takes priority over whatever was previously focused
6. **Offers, doesn't force (Branch 3 only):** When suggesting candidates (no queue, no focus), waits for user to pick
7. **Highlights conflicts:** If current.md shows sibling working on same area, surface this

## Example Output

### Example 1: Bloon project with focused task (most common)

```
## Session Start: wb1

**Project:** bloon
**Worktree:** wb1 (/Users/user/code/projects/bloon-wb1)
**Branch:** main-wb1
**Landing:** main-wb1
**Canonical:** main

### Sync Status
All worktrees synced with main.

### Resuming: bl-222 - Implement unified session lifecycle in /start skill

**Priority:** P2
**Status:** open
**Progress:** 40% (2/5 done_when items complete)
**Blockers:** None
**Refs:** bl-221 (Design/audit task)

**Next Action:** Add bloon project detection to /start skill

### Sibling Activity
- wb2: bl-130 (idle)
- wb3: no focus
```

### Example 2: No focus, suggest candidates (with sync issue)

```
## Session Start: primary

**Project:** contextify

### Sync Status
- primary: clean, synced
- wb1: 3 commits behind main
- wb2: dirty (uncommitted changes)

wb1 is behind main. Run `/wt-sync` to pull in recent changes before starting work.
Worktree wb2 has uncommitted changes. Commit or stash before syncing.

### What to Work On?

No active queue or focused task. Top candidates:
1. **cx-45** - Fix timeline loader race condition (P1)
2. **cx-52** - Add export to markdown (P2)
3. **cx-48** - Update onboarding docs (P2)

Pick one to start, or use `bloon queue set cx-45 cx-52 cx-48` to plan a sequence.
```

### Example 3: Non-bloon project (original behavior)

```
## Session Start: my-project

**Branch:** main
**Status:** clean

### Recent Commits
abc123 Fix login button alignment
def456 Add unit tests for auth module

### Continuation Available
/tmp/continuation-my-project-20260210-143022.md (saved 2 hours ago)

---

Ready to proceed. Use `/handoff /tmp/continuation-my-project-20260210-143022.md` to resume.
```

## Optional: Set Up Worktree Feature Branches

After the session summary, you can optionally set up feature branches for assigned Linear issues across available worktrees. This is NOT automatic - only do this when explicitly requested or when offering it makes sense.

### When to Offer

- User has multiple worktrees available
- User has Linear issues assigned in "Todo" or "In Progress" status
- User asks to "set up branches", "prepare worktrees", or wants to start fresh on assigned work

### How to Set Up

**Step 1: Find assigned issues**

```bash
# Find issues assigned to the user (use linear-integration skill or direct CLI)
linearis issues search "" --assignee "00000000-0000-0000-0000-000000000000" --status "Todo,In Progress" --limit 10
```

**Step 2: Map issues to worktrees**

- One issue per worktree
- Primary worktree often reserved for main work, use wb1/wb2 for parallel tasks
- Check which worktrees have clean working trees (no uncommitted changes)

**Step 3: Create feature branches**

For each worktree-issue pair:

```bash
# Navigate to the worktree's product repo
cd /path/to/worktree/repos/product

# Fetch latest and create branch from dev
git fetch origin dev
git checkout -b feat/proj-XXX-short-description origin/dev

# Or for fixes:
git checkout -b fix/proj-XXX-short-description origin/dev
```

**Branch naming convention:**
- `feat/proj-XXX-short-desc` for features
- `fix/proj-XXX-short-desc` for bug fixes
- Keep description to 3-4 words, lowercase, hyphenated

### Example Workflow

```markdown
### Worktree Branch Setup Available

You have 3 issues in Todo/In Progress and 2 available worktrees:

| Worktree | Issue | Status | Suggested Branch |
|----------|-------|--------|------------------|
| wb1 | PROJ-9001 | In Progress | `feat/proj-9001-folder-search` |
| wb2 | PROJ-9002 | Todo | `fix/proj-9002-upload-validation` |

Would you like me to set up these branches? This will:
1. Check out each worktree's product repo
2. Create branches from latest origin/dev
3. Leave you ready to start coding

Say "yes" or "set up branches" to proceed.
```

### Important Notes

- Always check worktree is clean before creating branches
- The product repo is at `repos/product` within each worktree
- All branches should be based on `origin/dev` (not main)
- This is guidance, not automation - user must approve

## Dependencies

- `start-gather.sh` from bloon repo (`scripts/start-gather.sh`) for parallel data collection
- `wt-context.sh` and `wt-status.sh` from agent-setup (PATH must include gitops dir)
- `jq` for JSON parsing (required by start-gather.sh)
- Git repository
- `linearis` CLI for Linear integration (optional, for branch setup feature)

## Fallback Behavior

If `wt-*.sh` scripts are not found:
1. Note the missing tooling
2. Fall back to standard git commands
3. Still check for continuation docs
4. Present available context

```bash
# Check if wt-context.sh is available
if ! command -v wt-context.sh &>/dev/null; then
    echo "Note: wt-*.sh scripts not in PATH. Using basic git commands."
fi
```
