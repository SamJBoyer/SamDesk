# Containerized MegaDesk

The operator Canvas (Dear PyGui) and Redis pair run inside Docker. **Selkies**
(WebRTC, with a websocket fallback) publishes the Xvfb desktop so a browser
can drive it.

MachineFactory sandboxes (`Nodes/Factory/MachineFactory/Dockerfile`)
are a separate image. Do not mix their build context or users with this one.

## Run

From the worktree root, with Docker Desktop running:

```bash
python scripts/up.py
```

Then open [http://127.0.0.1:8082](http://127.0.0.1:8082). Selkies streams the
Xvfb framebuffer. The Canvas viewport is undecorated and sized to the display
so the graph fills the frame (no window manager — `maximize` is a no-op).

Stop with `python scripts/down.py`.

Daily open (no rebuild): `python scripts/launch.py`. That starts Docker Desktop
on Windows when the engine is down, brings the compose stack up if the canvas
container is not already serving, then opens the browser.

Put a shortcut on the Windows desktop:

```bash
python scripts/install_desktop_icon.py
```

The icon runs `launch.py`. Use `up.py` when you need a rebuild.

Redis-only (no Canvas / Selkies):

```bash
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

Score whether the stream fills the display (after the stack is up):

```bash
python scripts/preview.py
```

That writes `preview/preview.png` and `preview/preview.json`. Exit `0` means
aligned (no true-black letterbox).

## Ports

All publishes bind **loopback only**, same rule as Supervisor auto-provision.

| Port | Service |
|------|---------|
| `127.0.0.1:8082` | Selkies (browser) |
| `127.0.0.1:15900` | Selkies WebRTC ICE mux (UDP + TCP) |
| `127.0.0.1:6379` | Redis (host clients: `REDIS_URL=redis://127.0.0.1:6379/0`) |
| `127.0.0.1:5540` | Redis Insight, opt-in: `docker compose --profile insight up` |

Inside the Canvas container, `REDIS_URL` is `redis://redis:6379/0` (compose
DNS). Do not point that container at `127.0.0.1` — that is its own loopback,
not the Redis service.

Selkies listens on container port `8080`; compose maps it to host `8082`.
The ICE mux is `15900` on both sides. That port sits below the Windows
ephemeral range (`49152` and up). Hyper-V excludes blocks in that range,
and publishing `59000` failed with a socket-permission error, which left
`megadesk-canvas` in `Created` and never started it.

## Volumes

Compose bind-mounts the worktree at `/workspace`. That mount is the Contracts,
Canvas, and Nodes the process imports. `Graphs/` and `Logs/` are inside it, so
graphs and Supervisor session transcripts survive container recreation.
`Logs/CURRENT` is the live session pointer for a live run.

`python scripts/up.py` still passes `--build`. Docker reuses cached layers.
Apt and the Selkies venv are installed before `requirements.txt`, so editing
that file reruns only the MegaDesk pip install. Apt and pip downloads stay in
BuildKit cache mounts, outside the image. A new node is a folder on the mount;
restart the canvas and discovery picks it up. Host pytest uses a repo `.venv`,
not an install inside the image.

## Environment

`CURSOR_API_KEY` and `GH_TOKEN` reach the canvas as compose file secrets in
`/run/secrets` (`MEGADESK_SECRETS_DIR`), not as environment variables, so
`docker inspect` does not show them. `scripts/up.py` and `scripts/launch.py`
resolve them on the host: from the launching shell, then the encrypted
`secrets.age`, then a legacy `.env`. They also bind-mount this computer's
folder grants at `/resources/<name>`. `/workspace/.env` is masked by an empty
placeholder. Plain `docker compose up` fails unless both names are set in the
shell. [`Docs/secrets.md`](secrets.md) is the policy and the store's how-to.

Compose still interpolates a worktree `.env` for the non-secret keys (see
`.env.example`): `DEV_FLUSH_MODE` (defaults off; set truthy to wipe Redis on
canvas boot), and `SCREEN_WIDTH` / `SCREEN_HEIGHT` (Xvfb + Canvas viewport;
default 1920×1080).

The Canvas container sets `MEGADESK_FILL_DISPLAY=1` and
`MEGADESK_VIEWPORT_DECORATED=0` so the GLFW window fills the framebuffer, and
`MEGADESK_FRAME_PACE_MS=33` because Xvfb has no vsync. Selkies resize
(`SELKIES_ENABLE_RESIZE`) updates Xvfb via RandR; the canvas follows that size.

Selkies runs in a Python 3.12 venv (`/opt/selkies-venv`) because its encoder
wheels are cp312. MegaDesk itself runs from `/opt/megadesk`, a Python 3.13
venv that has installed `requirements.txt`. Node code is not installed into
that venv; `PYTHONPATH` points at the bind-mounted worktree.
A true-black browser frame with a healthy canvas container is almost
always Selkies failing to start capture (`SOFTWARE_ENCODERS` vs the
pinned pixelflux wheel); see `Docs/Bugs/selkies_black_screen_pixelflux.md`.

## What this does not do

- **MachineFactory sandboxes** need the host Docker engine. This compose file
  does not mount `docker.sock`.
