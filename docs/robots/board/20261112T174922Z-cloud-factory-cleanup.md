# Cloud Factory cleanup

## Issue

The boards were still titled Cloud Factory and Cloud Remote. Cloud Remote was a two-column board (queued and running) and its public methods returned ticket dicts and aborted by agent id. The remote layout now includes a completed-order column and an id-based API.

## Change

Title bars are `CURSOR CLOUD FACTORY` and `CURSOR REMOTE FACTORY` (`samdesk_contracts.chrome`). Catalog slugs stay `cloud_factory` and `cloud_remote`.

Both front-ends show queued, running, and complete. Cloud Remote uses the factory's three-well width and adds one row: depth, the remote dropdown, and the status lamp. `layout.png` on Cloud Remote is that reference. `MAX_DEPTH` is a front-end parameter on the remote too; the backend launch packet still receives only `MACHINE`.

Cursor Remote Factory public API (`source/nodes/CloudRemote/API.md`), all keyed by `tag_prefix`:

- `list_queued_orders` -> order ids; `remove_queued_order(order_id)`
- `list_running_cloud_agents` -> order ids; `abort_cloud_agent(order_id)` (not agent id)
- `list_completed_orders` -> order ids; `get_completed_order_status(order_id)`; `dismiss_completed_order(order_id)`
- `list_available_remote` -> remote ids; `select_available_remote(remote_id)`

`remote_id` is the machine name in the dropdown. Worker UUIDs are still not shown. Dismiss still hides a completed ticket on this front-end only and does not write `CLOUDFINISHED`.

The sketch labels the queue button Abort. The button stays `remove`, matching the Cursor Cloud Factory and `remove_queued_order`. Running is `abort`. Complete is `dismiss`.

## Notes

An earlier card said Cloud Remote kept two wells and left failures in the queue. That is no longer true: a finished, failed, or cancelled order lands on the complete column, same as the cloud factory. The two boards still do not list each other's running agents (`REMOTERUN` vs `CLOUDRUN`).
