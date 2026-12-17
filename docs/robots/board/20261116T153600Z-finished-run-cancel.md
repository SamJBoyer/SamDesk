# A finished cloud run cannot be cancelled, so it never leaves running

## Issue

Cursor Cloud Factory hands a run off when the pull URL appears, stores `finished` on `CLOUDSETTLED`, then cancels the VM. cursor-sdk 1.3 answers `CancelRun` on an already finished run with HTTP 400 `[run_not_cancellable] Run is already finished`. The manager treated every cancel error as "the VM may still be billing" and retried forever. The `CLOUDRUN` hash stayed `running` with an empty `pr_url` and `cancel_pending`, and the board only moves an order to complete once that hash is gone. Success is not written to the `CLOUDFINISHED` stream, so the running column never noticed the settlement.

Seen on agent `bc-ad8c719f-d396-4761-919a-484f4492855c`, order `43f82ddc81a940619aefedb05f7d1bc0`, pull `SMOKETESTREPO` #196. The session log is `output/logs/2026-11-16T15-15-12Z/CursorCloudFactory.md`.

## Change

`CloudFactoryManager.runtime._stop_run` treats a terminal provider status (`finished`, `error`, `cancelled`, `expired`) as already stopped and does not call `cancel_run`. If the status still says running but the RPC returns `run_not_cancellable` (or the SDK's "already in terminal status" / "cancel is not applicable"), that stop counts as done too. The manager then drops the live hash on the existing success path. A cancel that fails for any other reason is still retried.

The stuck hash for that order was deleted. `CLOUDSETTLED` was already `finished` with the pull URL, so the board can show it on complete. The factory process that is already running still has the old code loaded; restart that back-end before the next run finishes.
