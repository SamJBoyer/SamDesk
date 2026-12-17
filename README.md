Start with python tools/scripts/up.py
Stop with `python tools/scripts/down.py`.


```bash
python tools/scripts/install_desktop_icon.py
```

Then open [http://127.0.0.1:8082](http://127.0.0.1:8082)



Agent preview: 

Score whether the stream fills the display (after the stack is up):


# agent preivew stuff 

```bash
python tools/scripts/preview.py
```
That writes `preview/preview.png` and `preview/preview.json`. Exit `0` means
aligned (no true-black letterbox).


SOUTH OF THIS IS JUST TRASH! 

<human>
SamDesk is my personal work orchestration platform. It built it as an infinitely customizable dashboard where I make custom GUIs (called nodes) to design a visual workflow for anything. 

SamDesk is written in 3 parts:
canvas is a python gui that contains the infinite canvas that nodes are placed onto. An instance of a canvas is called a “graph”. canvas is a unified front-end to orchestrate anything. Supervisor lives under `canvas/supervisor/` — it starts each node’s backend so those processes do not lag the canvas, and it keeps them alive across graph switches.
SamDesk Engine (`source/engine/samdesk_engine/`) is the base of the program: Dear PyGui context, viewport, dock slots, and the frame loop. Canvas panels sit on the engine.
contracts is the shared library (`FeSpec` / `BeSpec`, discovery, Supervisor client, Redis wire).

Design principles: 

    Expressiveness is the priority. The dream is to take any arduous process and turn it into a little digital factory board. This means nodes are designed to be fairly source agnostic. This makes it easier to hijack existing nodes to serve new purposes and serves the “re-useability” purpose of modularity. It is, however, kind of a security vulnerability and makes dependency control a little more difficult. 

What is a node: 


A node is basically just a script. Almost anything can be a node, as long as it has these characteristics: 
Have a pyproject wrapper that contains SAMDESK metadata. This is how the Canvas discovers available nodes.
Have get_fe_spec(), get_be_spec(). Methods that are called by the Canvas or Supervisor to get setup/teardown instructions. 

Implementation of what the methods due is left to node-based implementation. 

## Scripts (`tools/scripts/`)

- `up.py` — `docker compose up --build -d`. Starts `canvas` (`redis-server` and the Selkies desktop), `server` (the receiver and its ngrok tunnel, writing `output/ingress/`), and `redis-insight`.
- `down.py` — `docker compose down`.
- `launch.py` — start Docker Desktop if needed, `compose up -d` (rebuild only if that fails), wait for Selkies, open http://127.0.0.1:8082.
- `install_desktop_icon.py` — Windows `.lnk` on the desktop that runs `launch.py`.
- `preview.py` — capture/score the Selkies framebuffer.
- `node_preview.py` — render one node per state and zoom to `preview/nodes/*.png`.
- `issue_lifecycle.py` — close issues named by a merged pull (used by `.github/workflows/issue-lifecycle.yml`).
- `secret_store.py` — 1Password wiring and folder grants on the host.
- `stack_env.py` — compose secrets and folder-grant mounts handed to the canvas container.
