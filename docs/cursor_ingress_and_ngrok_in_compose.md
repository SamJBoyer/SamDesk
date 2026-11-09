# Ingress and ngrok in compose
_Exported on 11/9/2026 at 10:39:00 PST from Cursor (3.29.9)_

---

**User**

I think the project would be improved if ingress and ngrok ran as parts of the compose instead of running on the host computer. 

---

**Cursor**

I'll start by looking at how ingress and ngrok currently run.

PowerShell, not bash. I'll use the edit tools directly.

---

**User**

pause. Explain the pros and cons of moving ingress to the compsoe

---

**Cursor**

I've stopped. I've already edited some files, and I'm not touching anything else until you decide. So far I've changed `docker-compose.yml`, `stack_env.py`, `up.py`, `launch.py` and `down.py`. I've added `source/ingress/server.py` and `tools/scripts/ingress_status.py`, and deleted `tools/scripts/ingress.py`. None of it has been tested or committed. Tests, docs and the installer are still unchanged.

## What I was building
Two compose services replace the host process:
- **`ingress`:** the webhook receiver on a stock `python:3.13-slim` image. It publishes no ports.
- **`ngrok`:** the official `ngrok/ngrok:3` image, pointed at `ingress:8090`.

## Pros

- **Nothing runs on the host except Docker.** Today `ingress.py` spawns a detached Python process and an ngrok process, and tracks them with PIDs and `taskkill`. Compose replaces all of that with `up` and `down`.
- **The installer gets simpler.** The host no longer needs ngrok from winget.
- **ngrok stays current.** Your host copy recently hit the "agent too old" error. A pinned image tag avoids that.
- **Secrets are tighter.** `NGROK_AUTHTOKEN` reaches only the ngrok container. `GITHUB_WEBHOOK_SECRET` reaches only the receiver. Both arrive as files in `/run/secrets`, the same way as the canvas secrets. Neither is visible to the other service, and neither touches the host process environment.
- **The tunnel is isolated.** Today the receiver binds `127.0.0.1:8090` on the host, where any local process can reach it. In compose it's reachable only on the compose network. The receiver runs read-only with `no-new-privileges`.
- **It restarts and reports health.** Compose gives you restart policies, a healthcheck, and `depends_on: service_healthy`, so ngrok starts only once the receiver answers. The current setup has hand-written polling and state files.
- **Behaviour matches across machines.** It no longer depends on how WinGet installed ngrok on Windows.

## Cons

- **The host's ngrok login stops working.** Today ngrok falls back to a token saved by `ngrok config add-authtoken`. After the move, `NGROK_AUTHTOKEN` must be in your 1Password vault. I couldn't confirm it's there, because `secret_store check` only tests two secrets. If it isn't, the tunnel will be down until you add it.
- **The public URL may change.** If ngrok isn't using a reserved domain, you get a new URL whenever the container is recreated. That already happens on the host, and a reserved domain fixes it either way.
- **The canvas and tunnel are tied together.** `compose down` or `up --build` now tears down the tunnel as well. The old host process outlived the canvas. If GitHub webhooks should keep arriving while the canvas is rebuilt, that behaviour is lost.
- **Slower first run.** Two images get pulled (`python:3.13-slim` and `ngrok/ngrok`). I already pulled `ngrok/ngrok:3` while checking it.
- **Config and tests change.**
  - The receiver code moves from `tools/` to `source/ingress/`, because project code belongs in `source`.
  - `test_ingress.py`, `test_docker_stack.py` and `test_installer.py` need updating.
  - `COMPOSE_SECRETS` grows from 2 names to 4.
  - The ROBOTS, design and README docs go stale, and the root `README.md` and `AGENTS.md` can't be edited by agents.
  - I'd add a new board card, as `DOCSTRUCT` requires.
- **The status check is more roundabout.** The launcher can no longer ask a local process for the URL. The receiver writes the address to `output/ingress/state.json`, and the launcher reads that file. It's an extra moving part.
- **The receiver duplicates the packet format.** `samdesk_contracts` pulls in `redis` and other third-party packages when imported, so the stock image can't use it. The receiver is standard library only and repeats the small `{event, delivery, body}` shape. I planned a test to catch drift. The alternative is to reuse the 2 GB canvas image, which I think is worse.
- **A bind-mounted `output/ingress` is writable by an internet-facing container.** The risk is small, because it's one folder and the receiver checks the HMAC before writing, but the host process had it too.
- **An unverified assumption.** `--inspect=false` might hide the ngrok API on port 4040, which would stop the receiver from reading the URL. The host code appears to work this way, but I haven't tested it in the container. I'd test it with your real token.

## Alternatives
- **Only ngrok in compose:** the receiver stays on the host and ngrok reaches it through `host.docker.internal`. You'd still run a host process, so this gives up most of the benefit.
- **Keep the host setup** and just fix the ngrok version issue. It's less work, but the PID handling stays.

One decision affects the design: should the tunnel survive a canvas rebuild? If yes, I'd put `ingress` and `ngrok` in a separate compose project, or under a `profiles:` entry that `up.py` doesn't recreate. If not, what I've started is fine.

Should I continue as designed, change course, or revert my edits?

---

**User**

Ok. I think its cleaner if ngrok lives in the container. We can modify the secret injection to use the NGROK_AUTHTOKEN and GITHUB_WEBHOOK_SECRET, which are in the vault already. Both these new secrets should work in a similar way to the current CUROSR_API_KEY and GH_TOKEN. I don't think ngrok should be ENGINE_LEVEL, I think it should have its own process standalone from the supervisor and canvas called "server". what do you think? 

---

**Cursor**

I agree with giving it its own process called `server`, separate from the supervisor and canvas. It's a different kind of thing. The Engine draws panels and runs the frame tick, and the supervisor manages node back-ends. Neither should own a public-facing receiver. `server` would be a new level in your vocabulary, a peer of Selkies and Redis rather than part of the canvas stack. I haven't touched the ontology and won't unless you ask.

The secrets plan works as you describe. `NGROK_AUTHTOKEN` and `GITHUB_WEBHOOK_SECRET` go through the same path as `CURSOR_API_KEY` and `GH_TOKEN`: 1Password, then compose environment, then a file in `/run/secrets`. The only open question is which container mounts them.

"In the container" could mean two things, and the choice matters.

**A. `server` is its own compose service** (my recommendation)
- It's one process that runs the receiver and spawns ngrok. The binary comes from `COPY --from=ngrok/ngrok:3` in a small Dockerfile, so ngrok is no longer a separate service.
- It holds both secrets, and the canvas never sees them. The canvas runs agent and node code, and any file in `/run/secrets` is readable by that code. A public-facing process shouldn't share a container with it.
- It gets its own restart policy and healthcheck.
- `up --build` only recreates services whose config changed. Rebuilding the canvas wouldn't restart the tunnel, which answers the concern I raised earlier. Only `down` stops it.
- The receiver stays standard library only, with the duplicated packet shape and a test to catch drift.

**B. `server` is another process in the canvas container**, started by `entrypoint.py` next to Xvfb, Redis and Selkies.
- It's simpler to set up: no new service, and ngrok goes into the existing Dockerfile.
- The receiver could import `samdesk_contracts.json_cable` directly, so there'd be no duplicated packet shape.
- The webhook secret and ngrok authtoken would sit in the same container as every node.
- A canvas rebuild or restart would also restart the tunnel.
- The existing test `test_canvas_image_does_not_install_ngrok` reflects a deliberate "canvas never gets these" rule, which B would reverse.

I'd go with A, with one `server` service rather than my earlier two-service split. It matches your "standalone process" idea and keeps the secrets contained.

Under either option, the host-side `ingress.py` goes away, and the installer stops installing ngrok.

**Server design**

> **Where should `server` (receiver + ngrok) run?**
> - Its own compose service/container named `server` (Recommended) ✔
> - A separate process inside the canvas container, started by entrypoint.py

> **What should I do with the edits I've already made?**
> - Rework them into the single `server` design ✔
> - Revert them and start clean

Now update `up.py` and `launch.py` for the single `server` service.

Pre-existing: that test needs Dear PyGui, which the host venv doesn't have. I'll skip it and run the rest.

`server` is now its own compose service. It runs the webhook receiver and ngrok together in one container, and nothing runs on the host any more.

I tested it with your real vault secrets, and it worked:

- **Tunnel:** it came up at `https://nimble-parchment-marsupial.ngrok-free.dev` and the container reported healthy.
- **Public routes:** through the tunnel, `/health` returned 200, a bad signature 401, `/mcp` 401 and `/` 404.
- **Signed webhook:** a signed `ping` posted through the public URL was accepted with 204.
- **Tests:** the secret, ingress, docker stack, installer and log session tests pass (78). `test_json_cable.py` can't run on the host venv because it needs Dear PyGui. I didn't run the canvas integration tests.
- **Not run:** I didn't run `up.py` or `launch.py` end to end. I only started `server` through the same `compose_env()` and report code they use.

## How it works
- **Process and image:** `server.py` receives webhooks on the container's own loopback and runs ngrok as a child process. The image is `python:3.13-slim` plus the ngrok binary copied from `ngrok/ngrok:3`, so you get a current agent without a host install. No ports are published.
- **Secrets:** `NGROK_AUTHTOKEN` and `GITHUB_WEBHOOK_SECRET` come from 1Password and arrive as files in `/run/secrets`, like the two canvas secrets. Only `server` gets them. The canvas doesn't, and the ngrok child process gets only the authtoken.
- **Output:** pull-request packets still go to `output/ingress/pull-requests.jsonl`, so the GitWebhook node is unaffected. The tunnel address goes to `output/ingress/state.json`.
- **Launchers:** `up.py` and `launch.py` start `server` with the rest and print the public URL, or the reason there isn't one. `launch.py` starts it alone next to a canvas that's already running. `down.py` is now a plain `compose down`.
- **Reserved domain:** `ngrok.json` still works. It's passed to compose as `NGROK_DOMAIN`.
- **Cleanup:** I deleted `tools/scripts/ingress.py`, removed ngrok from the installer, and added a board card at `docs/robots/board/20261109T183000Z-server-container.md`. I didn't edit `ROBOTS.md`, so its `ingress.py` entry is out of date until it's synthesized from the card.

## Things to know
- Rebuilding the canvas with `up.py --build` leaves `server` and its tunnel running, because compose only recreates services that changed. `down` stops both.
- My first version used `read_only: true`, and compose refused to start the container. Compose writes env-sourced secrets into the container at start. I dropped it and kept `no-new-privileges`.
- Your host still has the old receiver (python PID 16788) listening on port 8090. It's harmless and I didn't kill it, so you can end it by hand.
- Your free ngrok name changes whenever the `server` container is recreated, unless you reserve a domain in `ngrok.json`.
- The receiver writes the same `{event, delivery, body}` packet shape that `json_cable.py` reads, because that package can't be imported on a stock Python image. A test reads the server's output back through `json_cable` so the two can't drift.

I did not touch the ontology. `server` is a new kind of thing alongside `ENGINE_LEVEL` and `SUPERVISOR_LEVEL`, so you may want to name it there.

