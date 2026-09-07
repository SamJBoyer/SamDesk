# Containerized MegaDesk

MegaDesk's native home is Windows plus the `MEGADESK` conda env. This stack
runs the same Canvas (Dear PyGui) and Redis pair inside Docker and publishes
the desktop through **noVNC** (VNC over a websocket) so a browser can drive it.

MachineFactory sandboxes (`.cursor/Dockerfile`, `Nodes/Factory/MachineFactory/Dockerfile`)
are separate images. Do not mix their build contexts or users with this one.

## Run

From the worktree root, with Docker Desktop running:

```bash
docker compose up --build
```

Then open [http://127.0.0.1:6080](http://127.0.0.1:6080). The page autoconnects
and stretches the Canvas framebuffer to fill the browser window, mapping
pointer coordinates on the same X/Y scales.

Stop with `Ctrl+C` in that terminal, or `docker compose down`.

Redis-only (host Canvas still uses the `MEGADESK` env):

```bash
conda activate MEGADESK
python scripts/start_redis.py
```

That starts the `redis` service from the same compose file. It does **not**
start Canvas. `python scripts/stop_redis.py` removes the Redis containers
without `compose down` of Canvas.

If `megadesk-redis` already exists from an older `docker run` (Supervisor
auto-provision), remove it once before the first compose up:

```bash
docker rm -f megadesk-redis
```

## Ports

All publishes bind **loopback only**, same rule as Supervisor auto-provision.

| Port | Service |
|------|---------|
| `127.0.0.1:6080` | noVNC (browser) |
| `127.0.0.1:6379` | Redis (host clients: `REDIS_URL=redis://127.0.0.1:6379/0`) |
| `127.0.0.1:5540` | Redis Insight, opt-in: `docker compose --profile insight up` |

Inside the Canvas container, `REDIS_URL` is `redis://redis:6379/0` (compose
DNS). Do not point that container at `127.0.0.1` — that is its own loopback,
not the Redis service.

Raw VNC (`5900`) stays inside the Canvas container; only websockify is published.

## Volumes

`Graphs/` and `Logs/` bind-mount from the worktree so graphs and Supervisor
session transcripts survive container recreation. `Logs/CURRENT` is the live
session pointer, same as a native run.

Code changes require `docker compose build` (packages are editable-installed
at image build). Reinstall after node/contracts packaging changes is already
what `scripts/refresh_nodes.py` / `refresh_contracts.py` do on the host.

## Environment

Compose interpolates a worktree `.env` if present (see `.env.example`). Useful
keys: `CURSOR_API_KEY`, `GH_TOKEN`, `OPENAI_API_KEY`, `DEV_FLUSH_MODE`,
`SCREEN_WIDTH` / `SCREEN_HEIGHT` (Xvfb + Canvas viewport; default 1920×1080),
`VNC_PASSWORD` (blank = no VNC password, local loopback only).

The Canvas container sets `MEGADESK_VIEWPORT_DECORATED=0` so the GLFW window
fills the framebuffer under the window manager, and `MEGADESK_FRAME_PACE_MS=33`
because Xvfb has no vsync.

## What this does not do

- **MachineFactory sandboxes** need the host Docker engine. This compose file
  does not mount `docker.sock`.
- **Host pytest** still owns Redis DBs 14/15 on whatever `REDIS_URL` the test
  process uses. Do not hand the compose Redis live pair (0/1) to pytest; the
  suite remaps live URLs to 14/15 itself.
- **Cloud Agent VMs** keep using `.cursor/Dockerfile` + `install.sh` / `start.sh`.
