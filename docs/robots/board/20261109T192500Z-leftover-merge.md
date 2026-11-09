# Leftover docs merged into ROBOTS.md

## Issue

`docs/humans/leftovers/` still held runbooks that repeated `docs/robots/ROBOTS.md`, plus a few facts that were only in those files or in the code.

## Change

Merged the still-true unique points from `container.md`, `integration_testing.md`, and `node_protocol.md` into `docs/robots/ROBOTS.md`, then deleted those leftovers. `ABSTRACTIONS.md` and `agent-traces-flow.png` had nothing unique left, so they were deleted without a copy. `secrets.md` and `STYLE.md` were left in place.

Lifted into ROBOTS.md: Supervisor session rotation, graph JSON and `graphs/CURRENT`, the `FeSpec` host contract, `parameters.yaml`, the one-way WILDCARD-to-POLL rule, log redaction, the Supervisor list highlight, empty-issue instructions, repo label combo, disabled MergeManager rows with no head branch, the PR checkout path, URL `#N` closing, the test harness and fakes, and the container ports, display, venvs, and `/resources/<name>` mounts.

Left out on purpose: the one-container overview, `metrics/CURRENT`, the masked `.env`, the old catalog (AutoIntegrate, Demo, Agent), the "hash kept until Stop" reaper, and the G/T/H scenario tables.

## Notes

`AGENTS.md` and the root `README.md` were not edited. They still name `Docs/node_protocol.md`, `metrics/`, `TESTING.md`, and `docs/humans/specs/integration_testing.md` / `container.md`. The debug-with-logs skill, the canvas package notes, and the contracts README now point at `docs/robots/ROBOTS.md` and `output/logs/`.
