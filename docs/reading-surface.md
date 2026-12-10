# Reading surface: `bloon read`, `bloon view` and `bloon serve`

## Process lifetime

`bloon read` renders in the terminal and exits. `bloon view` writes a
self-contained HTML snapshot, opens it by default and exits. `bloon serve`
runs a live loopback server in the foreground until Ctrl-C. The user starts
it explicitly in their terminal. Do not start it in the background or wrap
it in a detached process.

All three commands open SQLite in read-only mode with `PRAGMA query_only=ON`.
They never initiate sync. Task content is treated as untrusted input.
Markdown escapes raw HTML, links are restricted by scheme and HTML or SVG
attachments are forced downloads.

## Targets

Use a task ID, `focus`, the immediate `parent` (also `umbrella`), or the
topmost ancestor `root`. `latest` selects the newest task in the detected
project. Pass `-p PROJECT` to select its project or `--global` to widen the
lookup. See [Project selection](commands.md#project-selection) and
[Reading a task](commands.md#reading-a-task) for syntax and examples.

The aliases `open`, `web`, `browse` and `preview` run `view`. The alias
`cat` runs `read`. Start the server with the explicit `serve` command.

## Linking task pages

`bloon view pd-1 --link` writes the snapshot and prints a Markdown link with a
`file:` URI. Paste that link in a reply. `--print-url` prints a bare path for
shell composition. A snapshot still opens after the command exits. Once it is
15 minutes old, the page displays its age and a command you can click to copy
and then run to refresh it.

`bloon view pd-1 --link --served` requests a live link and checks that the
running server can serve that task before printing it. The link works while
that foreground server is running.

Snapshots live at `~/.local/state/bloon/view/<task-id>.html` (file mode
`0600`, directory mode `0700`, respecting `XDG_STATE_HOME`). The path for a
task is stable, and regenerating the page replaces the snapshot there.
`bloon view --cleanup` clears snapshots older than 14 days by default.
Add `--older-than 0` to clear all snapshots.
