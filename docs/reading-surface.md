# Reading surface: `bloon read`, `bloon view` and `bloon serve`

Design notes for the read-only reading commands. The commands and targets are in `AGENTS.md` and
[commands.md](commands.md).

**Alias policy for the reading surfaces** (recorded deliberately, not left implicit): `open`,
`web`, `browse`, and `preview` all resolve to `view`; `cat` resolves to `read`. These are the
verbs an agent reaches for when a user says "open it" or "show me that issue", and per the
CLI design principle in `AGENTS.md` ("be flexible on syntax") the tool should match what AIs naturally expect rather than making
them guess the one true spelling. `serve` gets no alias: starting a server is an explicit act
and should be typed explicitly.

`--link` always writes the artifact and emits a `file:` URI, and that choice is the point of
it. `bloon serve` is foreground, so it stops when its terminal does, while a `--link` URL is
written into a reply for someone to click later: a served link is live but outlives nothing.
The file still opens tomorrow, and the page says how old it is. `--link --served` asks for
the live URL explicitly, and probes that server for *this task* before emitting it, because a
server running against a different database answers `/` and 404s the task. Terminals linkify a
`file:` URI; they do not linkify a bare path, which is why `--print-url` (still a path, for
shell composition) is the wrong thing to paste into prose.

A `file:` link is a snapshot. Clicked hours later out of a scrolled-back transcript it
shows the task as it was, not as it is, so past 15 minutes old the page opens with a
banner giving its age and the refresh command. It cannot regenerate itself: a `file:`
page has no way to run a command, and the page does not pretend otherwise. Clicking the
command copies it, which is the honest version of a refresh button. Links that stay
current are what `bloon serve` is for.

These commands are **read-only by construction**: every database connection is opened with
SQLite `mode=ro` plus `PRAGMA query_only=ON`. This is a correctness requirement, not a
scoping preference. The reading surface never mutates the database, so it never enqueues a
sync push and never races a write from another machine (see `docs/cloud-sync.md`).

`bloon view` writes its artifact to `~/.local/state/bloon/view/<task-id>.html` (mode `0600`
in a `0700` directory, `XDG_STATE_HOME` honored), not `/tmp`, because a page carries a whole
task brief. The filename is deterministic per task, so a path printed earlier still opens
that task. Artifacts are regenerable and carry no state of their own, so retention is blunt:
`bloon view --cleanup` drops anything older than 14 days and `--older-than 0` drops all of
them.
