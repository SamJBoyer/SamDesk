# Server container (ngrok and the webhook receiver leave the host)

## Issue

The webhook receiver (`tools/scripts/ingress.py`) and ngrok ran as detached processes on the host. `up.py`, `launch.py`, and `down.py` started and killed them by PID, the installer put ngrok on the host with winget, and the tunnel depended on whatever ngrok version and saved authtoken that computer had. That agent was once refused as "too old".

## Change

- New compose service `server` (`source/server/`), its own container `samdesk-server`. It is neither the Engine, the Supervisor, nor the canvas, and imports none of them. One process, `server.py`, does two jobs: the receiver on `127.0.0.1:8090` inside the container, and an ngrok child that publishes only that port. No ports are published on the host.
- `source/server/Dockerfile` is `python:3.13-slim` plus the ngrok binary copied from `ngrok/ngrok:3`. `source/server/ngrok.yml` keeps the agent's local API on the container's loopback. `server.py` is bind-mounted, so editing it needs a container restart, not a rebuild.
- Routes and behavior are the ones `ingress.py` had: `/health`, `/github/webhook` (503 without the secret, 401 for a bad `X-Hub-Signature-256`), `/mcp` (401).
- `NGROK_AUTHTOKEN` and `GITHUB_WEBHOOK_SECRET` come from 1Password the way `CURSOR_API_KEY` and `GH_TOKEN` do: `resolve_launch_secrets`, then compose environment-sourced file secrets, then `/run/secrets/<NAME>`. Only the `server` service lists them; the canvas does not. Inside `server`, the authtoken goes to the ngrok child's environment alone.
- `tools/scripts/stack_env.py`: `COMPOSE_SECRETS` is now `CANVAS_SECRETS + SERVER_SECRETS` (four names). `compose_env()` also sets `NGROK_DOMAIN` from `ngrok.json` in the config folder (`{"domain": "bar.ngrok.dev"}`), or empty.
- Output moved from the host config folder to `output/ingress/` (bind-mounted at `/data`): `pull-requests.jsonl` (unchanged path and shape, read by the GitWebhook node through `json_cable.delivery_log()`), `events.jsonl` (was `ingress-events.jsonl` in the config folder; nothing read it), and `state.json` (`public_url`, `error`).
- `tools/scripts/ingress_status.py` replaces `ingress.py`. It only reads `state.json` and reports the address, or the server's reason there is none. `up.py` and `launch.py` clear the state, start the stack (`launch.py` starts only `server` beside a canvas that is already running), and print the report. `down.py` is a plain `compose down`.
- `installer/install.ps1` no longer installs ngrok or asks for its token.

## Notes for the next agent

- `read_only: true` on the `server` service does not work: compose writes env-sourced secrets into `/run/secrets`, and the start fails with "in read-only service". `no-new-privileges` is set instead.
- The packet written to `pull-requests.jsonl` repeats the shape of `samdesk_contracts.json_cable.packet` because that package imports third-party modules a stock Python image lacks. `tests/test_ingress.py::test_only_a_pull_request_reaches_the_cable_log` reads the server's output back through `json_cable` so the two cannot drift.
- Because only changed services are recreated, `up.py --build` after a canvas change leaves `server` and its tunnel running. `down` stops both.
- A free ngrok name changes when the `server` container is recreated. Reserve one in `ngrok.json` to keep it.
- A receiver started by the old `ingress.py` may still be listening on host port 8090. It is harmless and not part of the stack; end it by hand.
- `docs/robots/ROBOTS.md` was not edited. Its `ingress.py` entry and the line saying the secrets stay on the host are out of date until a synthesis issue merges this card.
