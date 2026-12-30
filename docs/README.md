# Bloon documentation

## Routes by job

### Use the CLI

- [Select a project and find a command](commands.md#project-selection)
- [Read, open or serve a task page](reading-surface.md#process-lifetime)
- [Review edits, history and undo](edit-safety.md)
- [Write a good task](writing-a-good-task.md)
- [Follow common task workflows](workflows.md)

### Plan and resume work

- [Understand task phases](task-lifecycle.md)
- [Plan and apply work units](decompose.md)
- [Follow focus after completing a task](focus-continuity.md#focus-after-completion)

### Set up and integrate Bloon

- [Set up Bloon with your user, if you are a coding agent](agent-setup.md)
  - [Choose the first projects and their task IDs](agent-setup-projects.md)
  - [Choose the skills and where they go](agent-setup-skills.md)
  - [Decide on sync and where to run its server](agent-setup-sync.md)
- [Set up a project and its task IDs](project-setup.md)
- [Configure Bloon and project workflows](configuration.md)
- [Set up agents, cite tasks and hand off context](ai-integration.md)
- [Pair an external issue with a Bloon task and draft a progress update](tracker-shadows.md)
- [Preview assigned issues and create shadows](external-pm-integration.md#quick-start)

### Sync and recover data

- [Set up Valt and reconcile an existing database](cloud-sync.md#setup-and-initial-reconciliation)
- [Repair display ID collisions or recover legacy conflict copies](conflict-reconciliation.md#healing-collisions-bloon-cloud-reconcile)

### Develop Bloon

- [Set up the checkout and run development checks](development.md)
- [Understand the architecture and local storage](design-spec.md#overview)

## Skills

| Skill | Job |
|---|---|
| `bloon` | [Manage and look up tasks in natural language](../skills/bloon/SKILL.md) |
| `bloon-resume` | [Switch to a selected task and load its context](../skills/bloon-resume/SKILL.md) |
| `execute` | [Drive a defined task through execution and review](../skills/execute/SKILL.md) |
| `ready` | [Brief, define and decompose a task](../skills/ready/SKILL.md) |
| `start` | [Orient a new session and pick up work](../skills/start/SKILL.md) |
| `tech-briefing` | [Write an implementation or diagnostic brief](../skills/tech-briefing/SKILL.md) |
| `triage` | [Review stale tasks and adjust priorities](../skills/triage/SKILL.md) |
