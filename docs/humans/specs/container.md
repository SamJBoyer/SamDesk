# Containerized SamDesk

The operator Canvas (Dear PyGui) runs in one Docker container. That container
starts its own `redis-server`. **Selkies** (WebRTC, with a websocket fallback)
publishes the Xvfb desktop so a browser can drive it.

MachineFactory sandboxes (`Nodes/Factory/MachineFactory/Dockerfile`)
are a separate image. Do not mix their build context or users with this one.

## Run

From the worktree root, with Docker Desktop running:

```bash
python tools/scripts/up.py
```

Then open [http://127.0.0.1:8082](http://127.0.0.1:8082). Selkies streams the
Xvfb framebuffer. The Canvas viewport is undecorated and sized to the display
so the graph fills the frame (no window manager — `maximize` is a no-op).

Stop with `python tools/scripts/down.py`.

Daily open (no rebuild): `python tools/scripts/launch.py`. That starts Docker Desktop
on Windows when the engine is down, brings the compose stack up if the canvas
container is not already serving, then opens the browser.

Put a shortcut on the Windows desktop:

```bash
python tools/scripts/install_desktop_icon.py
```

The icon runs `launch.py`. Use `up.py` when you need a rebuild.

Score whether the stream fills the display (after the stack is up):

```bash
python tools/scripts/preview.py
```

That writes `preview/preview.png` and `preview/preview.json`. Exit `0` means
aligned (no true-black letterbox).

## Ports

All publishes bind **loopback only**.

| Port | Service |
|------|---------|
| `127.0.0.1:8082` | Selkies (browser) |
| `127.0.0.1:15900` | Selkies WebRTC ICE mux (UDP + TCP) |
| `127.0.0.1:6379` | Redis inside the canvas container (`REDIS_URL=redis://127.0.0.1:6379/0`) |

The entrypoint starts `redis-server` and sets `REDIS_URL` before Canvas.
Processes in the container and clients on the host use that same URL. The
server listens on every container interface so Docker can forward the
published port; the publish itself is loopback-only. Snapshotting is off.
A new container starts a new Redis.

Selkies listens on container port `8080`; compose maps it to host `8082`.
The ICE mux is `15900` on both sides. That port sits below the Windows
ephemeral range (`49152` and up). Hyper-V excludes blocks in that range,
and publishing `59000` failed with a socket-permission error, which left
`samdesk-canvas` in `Created` and never started it.

## Volumes

Compose bind-mounts the checkout at `/workspace`. Code is imported from
`/workspace/source`. `graphs/` and `metrics/` sit beside `source/`, so
graphs and Supervisor session transcripts survive container recreation.
`metrics/CURRENT` is the live session pointer for a live run.

`python tools/scripts/up.py` still passes `--build`. Docker reuses cached layers.
Apt and the Selkies venv are installed before `requirements.txt`, so editing
that file reruns only the SamDesk pip install. Apt and pip downloads stay in
BuildKit cache mounts, outside the image. A new node is a folder on the mount;
restart the canvas and discovery picks it up. Host pytest uses a repo `.venv`,
not an install inside the image.

## Environment

`CURSOR_API_KEY` and `GH_TOKEN` reach the canvas as compose file secrets in
`/run/secrets` (`SAMDESK_SECRETS_DIR`), not as environment variables, so
`docker inspect` does not show them. `tools/scripts/up.py` and `tools/scripts/launch.py`
resolve them on the host, from 1Password only. The container never gets the
1Password token. They also bind-mount this computer's
folder grants at `/resources/<name>`. `/workspace/.env` is masked by an empty
placeholder. Do not use a plain `docker compose up`: it would read those names
from your shell instead. [`secrets.md`](secrets.md) is the policy and the 1Password how-to.

Compose still interpolates a worktree `.env` for the non-secret keys (see
`.env.example`): `DEV_FLUSH_MODE` (defaults off; set truthy to wipe Redis on
canvas boot), and `SCREEN_WIDTH` / `SCREEN_HEIGHT` (Xvfb + Canvas viewport;
default 1920×1080).

The Canvas container sets `SAMDESK_FILL_DISPLAY=1` and
`SAMDESK_VIEWPORT_DECORATED=0` so the GLFW window fills the framebuffer, and
`SAMDESK_FRAME_PACE_MS=33` because Xvfb has no vsync. Selkies resize
(`SELKIES_ENABLE_RESIZE`) updates Xvfb via RandR; the canvas follows that size.

Selkies runs in a Python 3.12 venv (`/opt/selkies-venv`) because its encoder
wheels are cp312. SamDesk itself runs from `/opt/samdesk`, a Python 3.13
venv that has installed `requirements.txt`. Node code is not installed into
that venv; `PYTHONPATH` points at the bind-mounted worktree.
A true-black browser frame with a healthy canvas container is almost
always Selkies failing to start capture (`SOFTWARE_ENCODERS` vs the
pinned pixelflux wheel); see `Docs/Bugs/selkies_black_screen_pixelflux.md`.

## What this does not do

- **MachineFactory sandboxes** need the host Docker engine. This compose file
  does not mount `docker.sock`.
