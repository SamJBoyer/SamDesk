# SMOKETESTREPO issue 149 launched on the cloud factory

## What happened

Smoke test through the SamDesk MCP server on the open `smoketest` graph. GhAccessNode already pointed at `https://github.com/SamJBoyer/SMOKETESTREPO.git`. The switch was `ROUTE=upper` (Cursor Remote Factory). `TOGGLE` flipped it to `lower` so the order reached Cursor Cloud Factory. That live route is unsaved; `graphs/smoketest.json` still stores `upper`.

`POLL_REMOTE` on TicketDispatcher returned 34 `agent-ready` issues. `SEND_TICKET` with `ticket_id` `149` (`Create a file called license.txt`) returned true.

## Result

Cursor cloud agent `bc-7d0528d4-94c6-48ea-8606-672634e99fd2` (run `run-d4ec5ad2-0679-4c9c-ae39-053f195c1fa1`, order `5182401e0fef44678d657996eb47de91`) launched on `composer-2.5 fast=true` from base `dev`. It wrote `license.txt`, committed on `cursor/create-license-txt-9fd2`, and the factory handed off to https://github.com/SamJBoyer/SMOKETESTREPO/pull/202 then cancelled the VM. The complete column shows that order as `finished`. Trace: `output/Traces/smoketest/issue-149/bc-7d0528d4-94c6-48ea-8606-672634e99fd2.jsonl`. Session log: `output/logs/2026-11-18T01-23-03Z/CursorCloudFactory.md`.
