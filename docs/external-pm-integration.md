# External PM integration

**Keep the link in Bloon.** Leave Bloon’s name, task IDs and links out
of external issues and metadata unless the operator explicitly requests
disclosure. Approval to update an issue alone does not grant it.

Bloon shadows are tasks linked to external issues. Keep working notes on the
shadow so they stay out of the external tracker. If Valt is configured,
Bloon syncs eligible shadow content between your machines.

See [one Linear issue and its Bloon shadow](tracker-shadows.md) for the fields,
local subtasks and example progress comments.

## Quick Start

### Configure the project

For assigned-issue sync with Linear, configure the team and assignee in
the project's `project-config.yaml` and install the `linearis` CLI with
read access to that team.

```yaml
repo: product
task:
  external:
    linear:
      team: TEAM
      user_id: "00000000-0000-0000-0000-000000000000"
```

The assignee is optional. Supply your Linear user ID to scope the query to
your issues. Use `linearis users list` to find the ID.

In the [global configuration](configuration.md#global-config), add the
checkout path so the assigned-issue adapter can find the project settings.

```yaml
projects:
  product:
    path: /path/to/project
```

Sync needs a project registered in the local task database before it can
create shadows. For an unregistered project, run `bloon project add product
--prefix pd` after the user authorizes registration.

### Preview assigned issues and look up shadows

```bash
BLOON_AUTO_SYNC=0 bloon sync -p product
BLOON_AUTO_SYNC=0 bloon shadow TEAM-123
```

Sync reports unshadowed issues and stale shadows. Ordinary shadow lookup
returns an existing task or reports a miss with a nonzero exit status.
The lookup handler creates no shadow and leaves focus alone on a miss.
The examples disable Valt auto-sync to avoid a database pull before dispatch.
The preview still reads Linear. Resolve ambiguous partial matches with the
full issue ID.

### Create shadows with authorization

Once the user authorizes local shadow creation, run the command for the
approved scope. Review the preview and verify the assignee and status before
creating shadows. Without an assignee, the adapter queries the team across
assignees. Each query requests up to 50 issues.

```bash
bloon sync -p product --create
bloon shadow TEAM-123 --create -p product --title "Review batch validation"
```

Use the first command for the selected project's unshadowed issues and the
second for a single Linear issue. A project used by bulk sync should
already be registered. Single-issue creation can infer the project from
the Linear team if you omit `-p`, and can fetch the title through `linearis`
if you omit `--title`. An existing shadow is returned before the CLI
considers creation.

Use `bloon comment pd-1 "Investigation notes"` for a Bloon note and
`bloon done pd-1` to close the shadow. Both act on Bloon. Creating issues,
changing statuses or posting comments in the external tracker requires
separate approval and the tracker tool.

## Command reference

### bloon sync

Use [Quick Start](#quick-start) for preview and creation. `--status` accepts
`in_progress` (default), `todo` or `all`. `--json` reports the preview in
machine-readable form. With `--create`, it also creates the shadows and lists
them under `created`, so run it only when creation is authorized.
Assigned-issue sync is implemented for Linear.

### bloon shadow

`--quiet` prints just the task ID and `--json` reports structured results.
`--focus` explicitly sets focus on a found or created shadow. Lookup
recognizes existing Linear and GitHub references. CLI shadow creation
uses a Linear reference. For a GitHub issue, attach a typed reference to
an existing Bloon task with `bloon ref pd-1 --add github:example/repo#123`.

## Preparing an enriched shadow

Run `/ready TEAM-123` to read the tracker issue, prepare its shadow, attach
the primary brief, set tagged success criteria and apply a work-unit plan.
Run `/ready pd-1` to prepare an existing Bloon task or
`/ready --ref linear:TEAM-123` to select the tracker explicitly when an
ID is ambiguous. Append `and /execute` when you want execution to follow
verified preparation in the same turn.
