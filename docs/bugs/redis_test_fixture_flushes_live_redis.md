# Plain pytest flushed the live compose Redis (fixed)

Found 2026-10-10 while preparing a test run with the operator stack up.

`tests/conftest.py` captured the operator URL before the fence as
`REDIS_URL or DEFAULT_REDIS_URL`. With `REDIS_URL` unset that was
`redis://127.0.0.1:6379/0`, the port compose publishes for `samdesk-redis`.
The `redis_client` fixture switched to that URL and ran `flushdb()` before and
after every Redis test. Inside the canvas container, `REDIS_URL` is
`redis://redis:6379/0`, so `docker compose exec canvas python -m pytest` did
the same.

## Fix

`redis_url_for_tests` keeps an explicit `REDIS_URL` only when it is not the
compose bus. Unset, empty, and the live compose URL stay on
`redis://127.0.0.1:6390/0`. `redis_client` skips rather than `flushdb` that
bus, including any database index on the same host and port.
