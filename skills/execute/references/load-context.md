# Load task and project context

## Step 2b-5b

Run this mandatory step for the active task, including a child executed as its own tree. Complete
it before escort, decomposition or dispatch, even when the optional scan finds nothing. Reload
if the primary changes.

Before the dump, list the task attachments with `--json` and record its primary hash or
confirmed absence. Compare against the independent list after the dump before trusting its body.

1. Run `bloon attachment recommend-budget <task-id> --json`. Read its `budget` and pass it to
   `bloon attachment dump <task-id> --budget <bytes>`. If the helper is unavailable, use the
   dump's default by omitting `--budget`. A positive `task.execute.context_budget` overrides the
   recommendation. Otherwise a single primary or two or more text attachments raises it from
   12,288 to 32,768 bytes.
2. Save dump stdout in a task scratch file. Read it in bounded ranges if needed. Retain the
   description, criteria, substantive comments, text-like attachments and trailing
   `### Bloon context manifest` through its budget line.
3. Run `bloon attachment list <task-id> --json` independently of the dump. Record the filename,
   full hash and byte size of the attachment labeled `primary`. A successful list with none
   confirms absence. A failed or ambiguous list blocks work until you can establish which brief
   is current or confirm there is none.
4. With one primary, accept its dump body only when the same primary hash appeared before and
   after the dump, the dump succeeded, its complete manifest
   identifies the matching filename and size as `label=primary` and `loaded`, and you read its
   complete body. Truncated or skipped content, a missing or mismatched body or entry, a failed
   dump or an incomplete read requires direct retrieval:

   ```bash
   bloon attachment show "$full_hash" > "$brief_file"
   wc -c < "$brief_file"
   ```

   Require successful retrieval and a raw file byte count equal to the listed size. The dump
   normalizes text, so use the byte comparison on the raw file only. Read the raw file through
   EOF, in bounded ranges when necessary. Confirm the listed primary still has that hash before
   handing it off. If it changed, restart the primary read. If the file is unreadable, the byte
   count mismatches or the full read cannot be confirmed, stop before planning or dispatch.
5. Retain the dump manifest and record any dump failure or incomplete output. If the independent
   primary read passed or the attachment list confirmed absence, record the available context and
   continue. Replace a partial primary body with the verified primary in the handoff from the
   Execute entry. Do not pass both versions.

## Optional project rules and skills scan

Scan from the owning checkout. Use the active task's lowercased title, description and criteria
words to match all applicable domains by substring.

| Domain | Keywords |
|---|---|
| Testing | test, spec, coverage, assertion, vitest, jest, mock, fixture, unit |
| End to end | e2e, playwright, smoke, browser, end-to-end, cypress |
| Frontend | component, ui, layout, style, css, tailwind, react, vue, page, render |
| Backend | api, router, endpoint, trpc, procedure, middleware, server, handler |
| Database | migration, schema, prisma, model, seed, drizzle, sql, postgres |
| Infrastructure | ci, docker, deploy, build, config, workflow, pipeline, github-actions |
| CLI | cli, command, flag, argument, parser, click, argparse |
| Documentation | docs, documentation, readme, guide, manual, wiki, changelog, sync, library |
| Scripting | script, bash, shell, zsh, utility, utils, automation, cron, setup |
| Platform | sandbox, linux, macos, windows, entitlement, codesign, notarize, platform, arch, arm64 |

- List project-local `.claude/rules/*.md`, `.claude/skills/*.md` and
  `.claude/skills/*/SKILL.md`. If the directories are missing, skip this scan only.
- Match domain keywords against rule and flat skill filenames and nested skill directory names,
  case-insensitively. Also match direct task keywords of four or more characters by substring.
  Inspect the first five lines of each rule for YAML `alwaysApply: true` and select those rules
  regardless of keyword match.
- Read selected files within roughly 4,000 tokens (16 KB). Prioritize always-apply rules, then
  other matched rules, then matched skills. Prefer more matched domains within each tier.
  Identify the source file or skill for each included block and omit the section when empty.

Inject matched project context dynamically into each applicable worker prompt. Keep it alongside
the budgeted task context and manifest. The blind audit uses its separate input list.
