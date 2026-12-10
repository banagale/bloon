# Migrating a Markdown task list

Use this when the user requests a migration from a file such as `TODOS.md`.

1. Identify the intended Bloon project and inspect the file's checkboxes, legacy IDs, priorities and tags. If it was partially migrated, inspect `git log -- TODOS.md` and compare the last migrated revision to the current file. Identify added, changed and newly completed entries.
2. Search the intended project for legacy IDs and matching titles. Reconcile matches before creating anything. Plan additions, updates and closures, and identify ambiguous matches for the user. Keep useful legacy IDs in the task text so later imports can find them.
3. Show the proposed changes and their target project. Apply only the authorized import. For example, use `bloon search "TASK-123" -p project` before adding an unmatched item with `bloon add "TASK-123: Validate imports" -p project --priority P2`. Edit a matched task by its canonical ID. Mark a matched task done only when the source records completion and the import authorizes closing it. Record the source of the closure.
4. Verify the applied IDs, statuses and counts against the plan. Keep the original task file intact until the import is verified. If the user wants to retire it, retain a recoverable copy in an approved location and verify it before replacing the original with a pointer to Bloon. Update project instructions that still direct readers to the old list.
