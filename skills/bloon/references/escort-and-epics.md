# Escorting and structuring work

Use this when the user wants to develop an idea into work, when session orientation selects a captured or research-phase task, or when the user asks to group or split work. A request to capture an idea or view a task can end after that operation.

## Define the work

- **Vague idea.** Capture the idea when authorized. Resolve the project and infer a priority from the request and project conventions. Research the code and related tasks, then propose testable `done_when` criteria. Propose the criteria yourself. Ask for operator approval before beginning ordinary complex implementation.
- **Clear, simple request.** Propose criteria directly without a research phase. Once approved, implement directly if the task is simple. A few criteria that already describe distinct steps can use `bloon decompose TASK --per-item --execute`.
- **User-supplied plan or spec.** Extract the criteria, show them back to the user and use the supplied plan within its approved scope. Attach the plan as the primary brief and derive units from its implementation plan. Ask for approval if the plan leaves complex success criteria unsettled.
- **Captured or research-phase work selected for active work.** Check `bloon show TASK --json` for the phase. Research a captured title and propose criteria. If a research-phase task already has context, use it to propose the missing criteria. Carry the process to the definition gate.

After approval, set the criteria and use the [decomposition workflow](../../../docs/decompose.md#the-flow) when work needs units. Use the approved task's queue and focus only within the requested workflow. Use [ready](../../ready/SKILL.md) to brief and plan. For complex multi-phase work, such as three or more criteria that need distinct execution stages, use [execute](../../execute/SKILL.md). An explicit execute request follows that skill's own definition and approval rules. Execute uses the task tree to track work and delegates by unit type. Run Bloon commands for the user.

## Propose epic changes

Treat requests to group related work, add an umbrella, or split an oversized task as structure requests. Present the applicable option and name the parent, affected children and their proposed order and dependencies.

1. **Create an umbrella for existing tasks.** Propose a title and project for the new parent. After approval, create it and use `bloon edit CHILD --parent PARENT` for each approved child.
2. **Break down one large task.** Use the existing task as parent. Map its criteria to proposed units with a read-only coaching packet. After approval, apply the plan using the decomposition workflow. Add children to the queue when the approved workflow calls for it.
3. **Move tasks under a known parent.** Show the existing parent and the proposed children, then apply the approved parent changes with `bloon edit CHILD --parent PARENT`.

Wait for approval before creating or reparenting tasks, applying a unit plan, or changing the queue for the new structure. When the approved structure includes tracking it as the current work, focus the parent.
