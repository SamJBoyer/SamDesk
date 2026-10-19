# redis-provision-removal

Task note, not a function card.

**Issue.** Redis had three startup paths. Compose ran a sibling `redis` service (`samdesk-redis`) plus an opt-in Redis Insight container. The supervisor, if `REDIS_URL` did not answer and the host was loopback, `docker run` a second Redis (and Insight when `SAMDESK_REDIS_INSIGHT` was set), including `--requirepass` when `REDIS_PASSWORD` was set. `scripts/start_redis.py` tried compose, then fell back to that provisioner. Inside the canvas container `REDIS_URL` was `redis://redis:6379/0`, so provision never ran there: the entrypoint only waited for the sibling. The fallback could not work in the container (no Docker socket, host not loopback) and existed for a case the stack does not have.

**Change.** The canvas container always starts `redis-server` (`docker/entrypoint.py` `start_redis`) and sets `REDIS_URL=redis://127.0.0.1:6379/0` before Canvas. The supervisor only connects (`connect_handles` in `SamDesk-Canvas/supervisor/redis_bus.py`). Compose publishes `127.0.0.1:6379:6379` from the canvas service. The server binds `0.0.0.0` inside the container so Docker's proxy can forward that port; snapshotting is off. A new container is a new Redis.

**Removed.** `provision_redis`, Docker/Insight/password provision, `SamDesk-Canvas/supervisor/redis_provision.py`, the compose `redis` and `redis-insight` services, the `redis-data` volume, `scripts/start_redis.py`, `scripts/stop_redis.py`. Singleton, alive, and consumer-group helpers moved to `redis_bus.py`.

**Behavior to know.**
- `python -m supervisor` does not start Redis. If nothing is listening, it exits.
- The image must be rebuilt (`python scripts/up.py`) before a running container has `redis-server`. An old `samdesk-redis` container still bound to host `6379` will block the canvas publish; remove it (`docker rm -f samdesk-redis samdesk-redis-insight`) before the next up. `docker compose up` does not drop removed services unless `--remove-orphans` is passed.
- `docs/robots/ROBOTS.md` still lists `start_redis.py` and `stop_redis.py` (Scripts section) and says `up.py` runs Redis and Canvas as a pair. `README.md` repeats those lines. A synthesis issue should delete them. The container write-up is `docs/humans/container.md`.
- Tests: `tests/test_docker_stack.py`, `tests/test_docker_entrypoint.py`, `tests/test_redis.py` (54 passed). The image was not rebuilt in this change.
