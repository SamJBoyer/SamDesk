# Aborted agents stay on the completed column

## Issue

Aborting a running cloud agent recorded `cancelled` and dropped the live hash. A cancel clears the ticket: Ticket Dispatcher offers it again unmarked, and the factory column shows cancelled rather than failed.

## Change

Abort of a running agent now writes `CLOUDFINISHED` / `CLOUDSETTLED` `error`. The complete column keeps the order, and the lamp tip reads `failed`. The VM is still stopped and the `CLOUDRUN` / `REMOTERUN` hash is still deleted, so the running column and a remote machine free up.

Both factory boards do this. Cursor Cloud Factory `abort_cloud_agent` takes an agent id. Cursor Remote Factory takes an order id. `CloudFactoryManager.cancel` is the same abort: it files `error` and drops the hash. A board that writes `error` while the hash is still live is finished by `poll_runs` (`_honor_failure`), which stops the VM and does not append a second stream entry.

Removing a queued order, and `reject`, stay `cancelled`. An order that never launched is still skipped instead of starting a VM.

## Notes

`error` is the wire word. The column calls that outcome failed. Do not add a separate `failed` status. A natural run failure still publishes `error` from `poll_runs` and drops the hash in that same pass; `_honor_failure` is only for a live hash whose outcome is already `error`.
