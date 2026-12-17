# test infra lock-in

## What changed

- **Root `pytest.ini`** replaces `tests/pytest.ini` (deleted). `pytest` from the
  repo root now reads it: `testpaths = tests`, `--strict-markers`, marks
  `canvas` and `redis`. Collection no longer wanders into `source/`
  (about 823 tests at the time). `tests/conftest.py` still loads from `tests/`.
  Any note that says `tests/pytest.ini` means the root file now.
- **Live-Redis fence widened** (`tests/conftest.py`, `_is_live_compose_redis`).
  Any `redis://` / `rediss://` URL on port 6379 is refused whatever the host
  (`localhost.`, `127.0.0.2`, `127.1`, `0.0.0.0`, `[::ffff:127.0.0.1]`,
  `host.docker.internal`, `canvas`, ...), and so is a URL with the port omitted
  (the default is 6379). Every `unix://` URL, any other scheme, and any URL that
  does not parse are refused too. A refused URL falls back to the fenced
  `redis://127.0.0.1:6390/0`. Throwaway servers on other ports
  (`redis://127.0.0.1:6391..6395/0`) stay accepted. A throwaway server must not
  be on port 6379 on any host name.
- The autouse fence also removes `SAMDESK_FACTORY_REDIS_URL` (it outranks
  `REDIS_URL` in `resolve_factory_redis_url`). Those two are the only Redis env
  vars source reads. A test that needs the factory URL sets it itself.
- **`redis` mark is automatic.** `pytest_collection_modifyitems` marks every
  test whose fixture closure includes `redis_client` (so also
  `CursorCloudFactory`, `workorders`, `read_stream`), so `-m "not redis"`
  really excludes them.
- **`redis_down` fixture** (conftest) for tests that assert behavior while Redis
  is unreachable. It points both env vars at `redis://127.0.0.1:1/0` and swaps
  `samdesk_contracts.trace.trace_redis` for a client that fails at once (a real
  connect to a closed port costs about 2s per test on Windows). The five
  trace tests that silently assumed a dead fenced port now use it and pass
  with and without a server on 6390.
- `test_frame_pump`: the failing-callback test renders until both counters
  reach 4 (bounded at 2s / 400 frames) instead of a fixed 8 frames; Xvfb has no
  vsync so DPG's frame callbacks lag `render_dearpygui_frame`.
- Tests that create a Dear PyGui context are now `canvas` (forked on POSIX):
  the ten `dpg_context` tests in `test_layout_kit.py`, the three in
  `test_gate_public_api.py`, `test_folder_cable.py`'s folder-node test, and
  `test_git_preview.py`. Every `test_frame_pump.py` test already was.
- `test_node_layout.py`: the `KNOWN_FAILING` xfail is `strict=True`, so a node
  that starts passing must be removed from the table.
- `source/requirements-dev.txt`: `pytest>=8.0,<9.2`. pytest 9.2.0 breaks
  pytest-forked 1.7.5 (every forked test exits status 3 on Linux).
  `pytest-forked` (non-Windows) and `pillow` were already listed.

## Know before you test

- Run against your own throwaway Redis, never 6379:
  `docker run --rm -d --name <yours> -p 127.0.0.1:6391:6379 redis:7 --save "" --appendonly no`
  and `$env:REDIS_URL='redis://127.0.0.1:6391/0'`. With `REDIS_URL` unset or
  closed, `redis_client` tests skip (a full run is slow because each skip waits
  for the 2s connect timeout).
- On the Windows host `tests/test_node_layout.py` showed zoom-proportion
  failures for MergeResolver, TestDispatcher and TicketDispatcher at the time
  of this change (unrelated to this card; `KNOWN_FAILING` is empty).
