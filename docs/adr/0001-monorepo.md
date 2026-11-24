# ADR-0001: Monorepo with uv and pnpm workspaces

Status: accepted (2026-11-24)

## Decision

One repository. Python packages (`libs/`, `services/`) in a uv workspace with a single lock file; TypeScript apps (`apps/`, `packages/`) in a pnpm workspace.

## Consequences

Cross-cutting rules (LLM boundary, logging) are enforced by one test suite over the whole tree. One CI pipeline.
