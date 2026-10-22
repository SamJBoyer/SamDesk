# Scheduler

Hold WORK and release it onto a factory. Cable WorkDispatcher (or any WORK
source) into this node, and cable this node into CloudFactory or CloudRemote.

**Serial** (default) keeps one released job in flight. The next waiting job
starts when the factory settles the one that is out — a pull URL, or a
failure / cancel on `CLOUDSETTLED`.

**Parallel** forwards every unblocked job as it arrives. That is the same
shape as cabling the dispatcher straight to the factory.

A job may also name a predecessor. WorkDispatcher copies `Depends-on: #N` /
`After: #N` / `Blocked by #N` from the ticket onto the WORK hash as `after`.
That job stays blocked until that issue or order has a factory outcome.
Clicking a waiting row releases it anyway.

The board is the queue. The lamp on a row is waiting, blocked (orange),
running (blinks), done (green), or failed (red). Remove drops a job that
has not been released.
