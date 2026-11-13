# Contracts and security leftovers: Redis URL helpers, ensure_clone, Selkies auth, Redis auth, URL logging

Found 2026-11-13 in a read-only sweep. Deferred: none of these bite today
(the code paths are unused, or the exposure is loopback only), but each one
should be settled while the Redis and container layout is being redone.
Items 3 and 4 are speculative and say so.

## 1. Redis URL helpers break on IPv6 and unix URLs

`redis_url_with_auth` (`source/contracts/samdesk_contracts/supervisor_client.py:112-126`)
rebuilds the netloc from `parsed.hostname`, which drops the brackets of an
IPv6 literal. `redis_url_with_db` (`106-109`) rewrites the path with
`urlunparse`, which wrecks a unix-socket URL. Run against this checkout's
`.venv`:

```
redis_url_with_auth("redis://[::1]:6379/0", "u", "p")  -> redis://u:p@::1:6379/0
redis_url_with_db("unix:///tmp/redis.sock?db=0", 4)    -> unix:/4?db=0
```

`Redis.from_url` rejects the first (`Port could not be cast to integer value
as ':1:6379'`) and the second no longer names a socket. `redis_url_with_auth`
also lowercases the host and has no callers outside `__init__.py` and
`tests/test_redis.py`. `redis_url_with_db` has one caller,
`trace.py:90` (`TRACE_DB`), which only ever sees `redis://host:port/0`. The
tests cover only `localhost` and `127.0.0.1`.

Direction. Build both from `parsed` with `_replace` on the pieces that change
(userinfo only, path only), keep brackets for IPv6, leave `unix://` alone or
move the db into its `?db=` query. Add IPv6 and unix cases to
`tests/test_redis.py` before auth starts using the helper.

## 2. ensure_clone skips the allowlist and passes the URL to git unguarded

`allowlisted_clone_source` (`source/contracts/samdesk_contracts/repo.py:136-154`)
exists to keep clones GitHub-only, with local paths only when allowed.
`ensure_clone` (`repo.py:203-232`) never calls it: it passes
`str(url).strip()` straight to `git clone`, and builds the argv as
`["clone", "--depth", n, url, dest]` with no `--` before the URL
(`227-231`). A URL that starts with `-` (for example `--upload-pack=<cmd>`) is
parsed by git as an option, and `file://`, SSH, or any other transport git
allows by default is accepted unchecked. `_git` sets no `GIT_ALLOW_PROTOCOL` or `-c protocol.*` either
(`repo.py:173-190`).

Neither function has a caller in `source/` today and `tests/` do not reference
`ensure_clone`, so nothing reaches it yet. It is a helper waiting for its first
caller, and that caller will probably pass an order's `repo_url`.

Direction. `ensure_clone` goes through `allowlisted_clone_source` first, puts
`--` before the URL, and sets `GIT_ALLOW_PROTOCOL=https` (plus `file` only when
`allow_local`). Add the test now, before the first caller, with a dash-leading
URL and a `file://` URL.

## 3. Selkies has basic auth off (speculative; Origin check not verified)

The entrypoint starts Selkies with `--enable-basic-auth=false`
(`source/docker/entrypoint.py:152`, `SELKIES_ENABLE_BASIC_AUTH=false` at
`source/docker/Dockerfile:60`) and `--addr=0.0.0.0` inside the container. Compose
publishes it to the host loopback only (`127.0.0.1:8082:8080`,
`source/docker-compose.yml:29`), so other machines cannot reach it. Anything on
the host can: a local process, or a web page in the operator's browser. A
page can open `ws://127.0.0.1:8082/...` (WebSockets are not blocked by the
same-origin policy; the server has to check `Origin`), and a DNS-rebinding page
can reach the HTTP side. A connected client gets keyboard and mouse input in the
canvas desktop, which can dispatch cloud agents and reads the mounted secrets.

Not verified: whether Selkies at the pinned `SELKIES_REF` checks `Origin` or
the `Host` header. That is the first thing to check (open a WebSocket with a
foreign `Origin` header against a running stack and see if the upgrade
succeeds).

Direction. If Selkies does not check `Origin`, enable its basic auth with a
generated per-install password from the secrets folder, or front it with a
small proxy that rejects foreign `Origin` and `Host` values. Document the
choice in the container notes.

## 4. Redis has no auth (network isolation is being added; auth is not)

`redis-server` runs with `--bind 0.0.0.0 --protected-mode no` and no password
(`source/docker/entrypoint.py:235-262`; the docstring says so), published to
host loopback as `127.0.0.1:6379`. Network isolation (the compose `bus`
network, keeping it away from the internet-facing `server` container) is being
added separately. Auth is not. Any process on the host can `FLUSHALL`, write a
`WORK:` hash, or `XADD` to `LAUNCHREQUEST`, which launches a BE with
attacker-chosen `parameters`; the canvas treats the bus as trusted. A browser
page cannot do this directly (Redis 3.2+ closes a connection that begins with
an HTTP `POST` or `Host:` line), so this is a local-process threat, not a
web-page one.

Direction. Decide whether the loopback publish is the intended boundary. If
auth is wanted, `requirepass` (or an ACL user per role: canvas, Supervisor,
node BEs, trace) with the password delivered as a secret file, and
`redis_connect` reading it. That depends on items 1 and 5 here.

## 5. REDIS_URL is logged in full

When Redis is unreachable or the Supervisor is down, these write the URL as is:

- `source/canvas/engine/display_engine.py:461` and `522` (`Skip BE kill ...`,
  `Skip BE launch ... Redis not reachable at %s`, `client.redis_url`);
- `source/canvas/supervisor/redis_bus.py:44-47` (`Redis is not reachable at
  {url}` in the `RuntimeError` message) and
  `source/canvas/supervisor/__main__.py:75-78` (`Supervisor BE running. Redis
  %s`, `handles.redis_url`).

Today the URL has no password, so nothing leaks. Once auth exists, a password
in `REDIS_URL` goes to `output/logs/<session>/canvas.md` and `supervisor.md`.
`RedactingFormatter` (`source/contracts/samdesk_contracts/secrets.py:250-270`)
only masks values it knows by name and that are 8+ characters
(`REDIS_PASSWORD` is on the platform list), matched as an exact substring. It
would miss a password that exists only inside `REDIS_URL`, and a password with
characters `redis_url_with_auth` percent-encodes (`quote(..., safe="")`),
because the logged text then differs from the raw secret.

Direction. Log a redacted form (`scheme://host:port/db`, userinfo removed) via
one helper in `supervisor_client.py`, and use it at all four sites. Keep the
password in a secret file and build the URL inside `redis_connect`, never
logging it. Add a test that a URL with userinfo does not appear in a captured
log.

## 6. `source/contracts/redis/` shadows the `redis` package when it is missing

`source/contracts/redis/` is a docs folder (README, no `__init__.py`), and
`source/contracts/` is on `sys.path` (`apply_import_path`, the image
`PYTHONPATH`). With the real `redis` installed, the regular package wins over
that namespace portion. Without it, `import redis` succeeds and returns an empty
namespace package, so the failure surfaces later as an `AttributeError`
(`redis.Redis`) instead of `ModuleNotFoundError`. That is how
`.github/workflows/issue-lifecycle.yml` appeared to import fine on a bare runner
before it gained an explicit `pip install redis`.

Direction. Move the Redis IPC docs out of an importable name (for example
`source/contracts/docs/redis.md`) during the restructure.
