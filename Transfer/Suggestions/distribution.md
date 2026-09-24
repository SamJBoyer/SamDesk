# Two distributions: one product, two shells

Native support is a **Windows desktop** and a **Docker / browser** build. This is not two codebases. The Dear PyGui process, nodes, contracts, and Redis wire stay identical. What differs is how a framebuffer is put in front of that process.

MegaDesk already implements this split. Copy it; do not invent a second architecture.

## What actually differs

```
Windows native                         Docker
─────────────────                      ────────────────────────────
GLFW / Win32 window                    Xvfb :99  (no window manager)
user looks at the OS window            Selkies WebRTC → browser
Redis as a sidecar                     Redis as a compose service
GPU / native DPG                       llvmpipe + fill-display on
```

Selkies is **not** a product dependency. It is a sibling process that publishes an X display to a browser. It does not exist on native Windows, and should not be installed into the app env.

Docker Desktop on Windows **is the Docker distribution**, not a third product. Native Windows is a real DPG window. Same graph JSON, same node packages, same Redis pair.

## Launchers, not forks

| Distribution | Start | User sees |
|---|---|---|
| Windows | conda env + Redis sidecar + canvas `main.py` | Decorated OS window |
| Docker | compose / `scripts/up.py` | Browser at loopback (MegaDesk: `http://127.0.0.1:8082`) |

A native launcher is the twin of the container entrypoint: start Redis if needed, **do not** force fill-display / undecorated chrome, then exec canvas.

MegaDesk map:

- Product: `MegaDesk-Canvas/main.py`
- Container shell: `docker/entrypoint.py` (Xvfb → Pulse → wait Redis → canvas → Selkies)
- Image + compose: `docker/Dockerfile`, `docker-compose.yml`
- Window chrome via env, not `if linux`: `MEGADESK_FILL_DISPLAY`, `MEGADESK_VIEWPORT_DECORATED`
- OS shims stay at the edges (fonts, process kill, `localhost` vs `127.0.0.1`)

Do not fork nodes or the graph model for “the Windows version.”

## Where build variation lives

Keep it **outside** the app, in two install recipes that share one env spec.

1. **Lock Python once.** Conda `MEGADESK` / Python 3.13 + editable packages. Docker already creates that env then `pip install -e` contracts, canvas, nodes. Windows uses the same lockfile, not a second requirements pile.
2. **Selkies stays a Linux sidecar.** MegaDesk isolates it in a Python 3.12 venv (encoder wheels are cp312) while the app stays on 3.13. Never `pip install selkies` into the product env.
3. **Native libs belong to the image, not to nodes.** Mesa, GLFW, Xvfb, fonts, Pulse live in the Dockerfile. Windows gets those from conda-forge / the OS. Nodes must not grow `apt-get` or Win32 installer steps.
4. **Redis is not part of the GUI split.** Always a sidecar. Native Windows can keep using compose Redis on `127.0.0.1:6379`.

Other images (MachineFactory sandbox, Cursor cloud agent Dockerfile) are **not** product distributions. Keep them off the operator image.

## App code: capability flags, not OS forks

Use:

- `MEGADESK_FILL_DISPLAY` / `MEGADESK_VIEWPORT_DECORATED` — container has no window manager; native Windows wants chrome.
- `REDIS_URL` — compose DNS inside the image; `127.0.0.1` on the host.
- Fonts: probe Segoe then DejaVu.

Avoid:

- `if sys.platform == "win32"` in node FE/BE except process/pipe/path bugs.
- A Windows container for the GUI. DPG in a Windows container is a dead end; Selkies wants X11.
- Streaming a native Win32 DPG window through Selkies.
- Two copies of `main.py` or per-OS node packages.

## Shape

```
product/          Canvas, nodes, contracts, graphs   ← identical
launch/native     Redis sidecar + DPG window         ← Windows
launch/container  entrypoint + Dockerfile            ← already MegaDesk
```

Ship:

- **Windows:** conda env, editable installs, shortcut to the native launcher. Redis via Docker Desktop or one bundled Redis — pick one and document it.
- **Docker:** the existing operator image. CI builds that image; that is the portable artifact.

Test the product once (pytest + Redis). Test the shells separately: Selkies/entrypoint stays Linux/Docker; native is “window comes up, Redis connects.” Do not score a Win32 window with the Selkies preview script.

## Decision

The product is a Dear PyGui process talking Redis. Windows is “give it a real window.” Docker is “give it Xvfb and Selkies.” Nodes, graphs, and supervisor stay one tree.

Remaining work is a native launcher plus a shared conda lockfile, not a second architecture.
