# contracts / server / compose / scripts lock-in fixes

Nine targeted fixes before the structural refactor. No refactors.

**Compose and server changes only take effect on the next launch.** The live
stack was not touched. Run `python tools/scripts/up.py` (or `down.py` then
`up.py`) to pick up the new `bus` / `ingress` networks and the `server.py`
edits. The first launch creates `samdesk_bus` and `samdesk_ingress`. The
canvas and redis-insight move off `samdesk_default`, so both recreate.
`server.py` is bind-mounted, so a server restart alone applies the receiver
fixes, but the network split needs the recreate.

## What changed

1. `.github/workflows/issue-lifecycle.yml` now runs `actions/setup-python`
   (3.13) and `pip install "redis>=5.0.0"` before `python tools/scripts/issue_lifecycle.py`.
   Correction to the original report: the bare-runner import did not fail
   today. `source/contracts/redis/` (a docs folder with no `__init__.py`)
   becomes a namespace package named `redis` when real `redis` is absent, so
   `import redis` in `supervisor_client` succeeds by accident. Any real use of
   the client would still break, and the accident disappears if that folder is
   renamed. The explicit install removes the dependence.
2. `installer/install.ps1` `Invoke-Native` sends native stdout to the host
   (`| Out-Host`) and returns `[int]$LASTEXITCODE`. Callers of `$code -ne 0`
   (git clone, venv, pip, shortcut) and `Install-WithWinget` now get an int.
   Checked on Windows PowerShell 5.1 and pwsh with `cmd /c echo hi`. The file is
   still pure ASCII.
3. `docker-compose.yml`: `canvas` and `redis-insight` share the `bus` network;
   `server` is alone on `ingress`. `server.py` never touches Redis or the canvas
   (`tests/test_docker_stack.py` pins that). Redis still has no password and
   still listens on all container interfaces. Residual: Docker Desktop's
   `host.docker.internal` is reachable from every container, so a compromised
   server container can still reach the host-published `127.0.0.1:6379`. Only
   Redis auth (deliberately not added now) closes that.
4. `source/server/server.py`
   - `content_length()` accepts ASCII digits only. A bad value is 400, one over
     `MAX_BODY` is 413, both before any read. `_Handler.timeout` is 30 s and a
     stalled body read is 408.
   - `signature_ok` compares bytes, so a non-ASCII header is 401, not `TypeError`.
   - ngrok output: `redact_token` replaces the token value (it no longer drops
     every line containing "authtoken"). `ngrok_failure` matches `"lvl":"eror"`
     (ngrok's spelling), `error`, and `crit`, finds `ERR_NGROK_<n>` by regex
     (it sat inside JSON escapes before), and reports ERR_NGROK_105/107 as
     `ngrok rejected NGROK_AUTHTOKEN (<code>); check the token`. The message is
     built, never copied from the line. Any `eror` line now sets `state.json`
     `error`; `watch_tunnel` clears it once a public URL shows up.
5. `human_gate.github_request` also catches `OSError`,
   `http.client.HTTPException`, `ValueError`, and `UnicodeDecodeError`, and
   returns a failed `GitHubResult`. `_get_pages` returns `ok` only when the
   list has at most `limit` rows, whichever page the surplus lands on (it used
   to truncate silently when the surplus was on a short page).
6. `wire/signal.py` `FieldInbox.drain` skips a malformed message with a warning
   (channel, error type, size; never the payload) and returns the rest.
7. Traces: `secrets.redact_json` (new) redacts every string in a structure, keys
   included. `TraceFile.write` calls it before `json.dumps`, so a secret with a
   newline, quote, or backslash is caught. `TraceFile.log` redacts the AGENTLOG
   line before whitespace collapse. `engine/trace_sync.py` (read only, not
   edited) files stream entries as they arrive and does not redact; a record
   published by anything other than `TraceFile` is not covered.
8. `secrets.scoped_env` drops every `OP_*` variable (`OP_PREFIX`), unless a node
   declares that exact name.
9. `tools/scripts/launch.py`: a running canvas that never answers now gets
   `compose restart canvas` (then a wait and `server` start). If restart fails
   it falls back to the full `up -d`. Restart recreates the in-container Redis
   (the bus starts empty).

## Tests

New: `tests/test_server_hardening.py`, `tests/test_wire_signal.py`,
`tests/test_trace_redaction.py`, `tests/test_launch_script.py`. Extended:
`test_human_gate_github.py` (workflow install guard, connection failures,
pagination), `test_installer.py` (`Invoke-Native` shape), `test_docker_stack.py`
(networks), `test_secrets.py` (`OP_*`), `test_ingress.py` (one ngrok assertion
updated for the new 105 message), `test_issue_lifecycle.py` (see below).

## For the next agent

- `wire/work.py` (another agent's in-flight edit) now raises `WorkUndelivered`
  when nobody is subscribed. `tests/test_issue_lifecycle.py::place_order`
  tolerates it. Four tests outside this change fail on it:
  `test_cloudremote_flow.py` (restart cases) and `test_ticket_dispatcher_sequence.py`
  (failed / taken tickets) dispatch with no listener.
- Not done on purpose (bug notes): `redis_url_with_auth` / `redis_url_with_db`,
  `NODE:SHUTDOWN` TTLs, `redis_connect` socket timeouts, Selkies auth,
  `ensure_clone` allowlist.
- `docs/robots/ROBOTS.md` (Containers, Redis, GitHub REST, Host secrets,
  Scripts) needs a synthesis pass for: the two networks, the `OP_*` rule, trace
  redaction before serialization, `github_request` catching connection errors,
  `_get_pages` semantics, `launch.py` restarting a dead canvas, and the new
  server request limits.
