# A stalled order hid the issue until Issue Selector was deleted

## Issue

Clicking an agent-ready issue in Issue Selector dropped the row and remembered the order id. `issue_claims` treats that session order as taken for 15 minutes when Redis has the WORK hash but no run, no remote queue entry, and no settled row. That is the order the factory never started: Task Stage accepted the publish and then held it (WHEN cabled, nothing pulsed) or could not hand it on (no TASK input). The factory board stays empty. The next poll on the same node still omits the issue. A new Issue Selector has an empty session set, so the same hash is not a claim and the issue comes back. The reported reproduction is a click with no TARGET branch selected. That click still sends, and `ref` stays empty so the factory would choose the base branch. What hides the issue is the session claim on an order the first listener never passed on, so the factory board stays empty.

A forwarded order is different. Task Stage rewrites `input_id` to the factory. A startup failure on that order is already `FAILED` (`could not start`) and the issue comes back marked, including while the session still remembers the order id.

## Change

- `dispatch_work` records the first input on `handed_to` and does not overwrite it when a later stage republishes the same order.
- Issue Selector passes a session order into `issue_claims` only when `input_id` is no longer `handed_to`, or the hash has no `handed_to`, or the hash cannot be read. An order still on its first node does not hide the ticket. The next poll shows it. A forwarded order with no run yet stays claimed for `SESSION_CLAIM_TTL_SEC`, and a settled `startup_error` or `error` still shows the failed lamp.

## Notes

`docs/robots/ROBOTS.md` was not edited. It still describes the 15 minute session claim with no mention of `handed_to`. Merge Resolver still passes its whole session set; this filter is only in Issue Selector.
