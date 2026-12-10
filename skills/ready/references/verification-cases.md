# Verification cases

Use the canonical modes linked from [Ready](../SKILL.md#brief-review-and-prepare) to choose the tag and gate. These examples describe a synthetic local seed catalog.

## Separate outcomes that need different proof

An interrupted catalog import raises three independent questions. Record one criterion and collect the corresponding evidence for each.

| Criterion | Evidence |
|---|---|
| `[recon]` The point at which an interrupted import exposes an incomplete catalog is established. | A reproduction note records where visibility changes. |
| `[behavioral:update]` After an interrupted import, readers still see the previously published catalog. | An updated contract test interrupts a replacement and reads through the public entry point. |
| `[manual]` The import progress indicator remains legible when the window is narrowed. | Run the interactive QA script and inspect the live layout at the narrow width. |

Reader visibility belongs in the criterion. A helper name or assertion about the staging path would constrain the technique without expressing the reader's outcome. The investigation and inspection have independent evidence even when the behavioral test passes.

## Preserve behavior through a move

- `[behavioral:preserve]` Existing catalogs remain readable after moving the catalog reader into its own module.

Compare the same existing catalogs through the public read path before and after the move, including refusal cases, and run the unchanged tests. If relocating those tests, compare inventories, counts and normalized bodies and assertions rather than relying on a green run to expose missing cases.

## Separate in-scope behavior and deferral

- `[behavioral:new]` Growers can restore an archived seed entry when its original identifier is free.
- `[governance]` If restore with an occupied identifier is deferred or superseded, record the reason and evidence and leave the issue open.

Prove the permitted restore by the behavioral gate. For a deferral, link the evidence and check the issue stays open. The behavioral route does not discharge the deferral obligation.

## Budgets, migration and published artifacts

Mode depends on the outcome being promised. Performance and migrations can each produce three distinct kinds of criteria.

| Concern | Behavioral | Static | Governance |
|---|---|---|---|
| Performance | Measure catalog search latency or check whether result rendering runs again under a supported interaction. | Check a configured worker limit or bundle-size budget. | Confirm the benchmark run was captured and linked. |
| Migration | Read saved catalog entries through the public interface after the migration. | Inspect the schema for its declared uniqueness constraint. | Locate the linked migration dry-run log or backfill record. |

For a hygiene criterion, such as `[hygiene]` Published catalog samples use only synthetic labels and paths, scan the changed samples for naming and leakage. A structural check such as `[static]` The obsolete importer is no longer exported is proven by inspecting the exported surface. Each uses its own gate without a new red test.
