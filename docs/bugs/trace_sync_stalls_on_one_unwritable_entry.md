# TraceSync retries one unwritable entry forever and files nothing behind it

Found 2026-11-13 in a read-only sweep. Deferred: the delivery model for traces
(per-entry failure policy, dead letters) is part of the trace/engine
restructure.

## What goes wrong

`TraceSync.sync_once` reads `AGENTTRACE` and `AGENTLOG` with an XREADGROUP
cursor and files each entry with `append_line`
(`source/engine/samdesk_engine/trace_sync.py:70-107`). An entry is acked only
after its line is on disk. When `_file` raises `OSError`, the handler resets
both cursors to `"0"` and re-raises (`trace_sync.py:92-97`). `_run` catches
that, logs `trace sync paused` once (the `_failing` flag, `110-120`), waits
`RETRY_SEC = 5` s, and calls `sync_once` again. With the cursor at `"0"`, Redis
returns this consumer's pending (delivered, unacked) entries, oldest first, so
the same entry comes back first, fails the same way, and the loop never gets
past it. Entries behind it in that stream are never read. The loop also
aborts mid-iteration, so the second stream is not reached when the first
fails.

`append_line` raises `OSError` for anything about that one path: a path over
the Windows 260-character limit (graph and issue directory names are part of
it, `source/contracts/samdesk_contracts/trace.py:124-143`), a directory
sitting where the `.jsonl` should be, a file another process holds open, or a
permissions problem on one tree. None of those is Redis being down, and none
affects the other agents' paths.

A non-`OSError` raised from `_file` (an unexpected record shape) takes a
different bad path: the cursor stays at `">"`, so the entry is neither acked
nor re-read until the engine restarts.

## Trigger

One agent whose trace path cannot be created or written (a long
`graph` / `issue` name on Windows is the likeliest). Its first bad
`AGENTTRACE` or `AGENTLOG` entry blocks filing for every other agent, until
the entry is removed from the pending list (`XACK` by hand) or the path
problem is fixed on disk.

## Evidence

The code above. `tests/test_trace_redis.py` covers happy-path filing and a
restart (`sync_once() == 3`, then `0`, then `1`); nothing exercises a failing
`append_line`.

## Impact

Trace filing stops for the whole engine, silently after the first warning.
The `.jsonl` and `.log` files stop growing while agents keep running, and a
later debug session finds a trace that ends mid-run. The entries stay in the
Redis streams, so they are recoverable until something trims them.

## Direction for the refactor

- Treat a per-entry write failure as that entry's problem: log it with the
  agent id and path (rate-limited per agent), `XACK` it, and optionally copy
  it to a dead-letter stream or a fallback file under `output/`. Keep the
  cursor moving.
- Keep the "pause and retry" behavior only for Redis and group errors, where
  the next attempt can succeed.
- Catch `Exception` around `_file`, not just `OSError`, so a bad record also
  stops blocking the stream.
- Test: a fake client with two entries where the first path is unwritable
  (a directory in the way) must still file the second.
