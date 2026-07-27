# TDD guardrails: pnpm / turbo monorepo stacks

Load this before the red agent runs, when the target repo is a pnpm turbo monorepo (the Product
repos and their siblings). Ignore it entirely for other stacks; use the project's own test
invocation from its `AGENTS.md`.

Merged from the single-agent `commands/tdd.md`.

## Test command scoping (critical)

- **NEVER run `pnpm test` from a repo root.** These are turbo monorepos; a root `pnpm test` fans
  out across every workspace and spikes the machine into critical memory pressure. Passing a
  single file path to the root `pnpm test` does NOT scope it down.
- **Always scope to ONE workspace**, using the narrowest of:
  1. `pnpm --filter <package-name> test '<relative/path/to/file.test.ts>'`
  2. From inside the app directory: `cd apps/<app> && pnpm test '<file>'` (add `--grep "<pattern>"`
     and cap workers where supported).
- Always wrap file paths in quotes (e.g. `pnpm --filter @example/example-app test
  'app/api/v1/[...path]/route.test.ts'`).
- The red agent and green agent run only their narrow one-file command first; broaden only to the
  **named adjacent test files** touched by or covering the change, an explicit file list recorded
  with file names and counts. **A workspace's full test script counts as full-suite regardless of
  workspace scoping and belongs to CI, never run it locally** (large workspaces run 300+ files /
  15+ min, and overlapping a dev-DB migrate/seed produces unattributable failures).

## Test-path conventions

Place new tests by layer. For `[behavioral:update]`, prefer the existing test file that already
owns the contract over adding a new file:

- tRPC integration: `app/api/trpc/routers/{domain}.integration.test.ts`
- REST schema validation (OpenAPI endpoints): `tests/api-runtime-validation/{domain}.test.ts`
- React component: `Component.test.tsx` alongside the component
- Utility: `utils.test.ts` alongside the function

The file inventory in the brief identifies the affected surface; map each behavioral bullet to the
matching layer above.

## E2E policy

Do **not** author or modify E2E (Playwright) tests as part of this loop unless explicitly
requested. The full E2E policy lives in `rules/e2e-testing.md`; load it before any E2E work. If a
behavioral bullet appears to need E2E coverage, surface that to the user rather than silently
writing an E2E test. A run that needs an E2E regression check uses the existing package script
(e.g. `pnpm e2e`, `pnpm test:e2e`) only if one exists and only when asked.

## Lint and typecheck gates

- Before the reviewer commits, lint and typecheck must pass for the changed files. Use check-only
  commands matching CI: `pnpm turbo typecheck lint --filter=<app>`. Do NOT run `lint:fix` (it
  auto-fixes the whole app and rewrites unrelated files).
- Never add lint/type/format suppression comments to make a gate pass. Fix the underlying code; if
  a suppression is genuinely required, get explicit user approval with the narrowest scope
  (`rules/code-quality.md`).
