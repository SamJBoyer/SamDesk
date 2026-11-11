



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
SamDesk-Canvas is a python gui that contains the infinite canvas that nodes are placed onto. An instance of a canvas is called a “graph”. SamDesk-Canvas is a unified front-end to orchestrate anything. Supervisor lives under `SamDesk-Canvas/supervisor/` — it starts each node’s backend so those processes do not lag the canvas, and it keeps them alive across graph switches.
SamDesk Engine (`source/samdesk_engine/`) is the base of the program: Dear PyGui context, viewport, dock slots, and the frame loop. Canvas panels sit on the engine.
SamDesk-Contracts is the shared library (`FeSpec` / `BeSpec`, discovery, Supervisor client, Redis wire).

Design principles: 

    Expressiveness is the priority. The dream is to take any arduous process and turn it into a little digital factory board. This means nodes are designed to be fairly source agnostic. This makes it easier to hijack existing nodes to serve new purposes and serves the “re-useability” purpose of modularity. It is, however, kind of a security vulnerability and makes dependency control a little more difficult. 

What is a node: 


A node is basically just a script. Almost anything can be a node, as long as it has these characteristics: 
Have a pyproject wrapper that contains SAMDESK metadata. This is how the Canvas discovers available nodes.
Have get_fe_spec(), get_be_spec(). Methods that are called by the Canvas or Supervisor to get setup/teardown instructions. 

Implementation of what the methods due is left to node-based implementation. 

Nodes I use:
- Git: holds a git URL and broadcasts it on a GIT source pin to every node it is cabled to
- Folder: broadcasts a folder grant’s name on a FOLDER pin
- Pulse: timer and tap that fire WILDCARD
- Model: picks a Cursor model and broadcasts it on a MODEL pin
- VisionBoard: sticky notes and containers, with pan and zoom
- WorkDispatcher: probes a git remote for a target label and turns issues into tickets. Pressing a ticket publishes a WHATWHY contract for the work stage
- MergeManager: lists pull requests GitHub marks unmergeable and publishes a WHATWHY contract so a factory can fix that pull on its own branch
- WorkStage: joins the model, the ticket, and a pulse, then hands the package to CloudFactory or CloudRemote
- CloudFactory: deploys a Cursor cloud agent
- CloudRemote: the same cloud agent, launched onto a local machine you already have connected
- GitIssueBuilder: a chat that rewrites a request and files a GitHub issue

Planned nodes: 
- Ralph node: takes a local repo and sends agents to work on it until all issues are resolved. Works serially and no sandbox. Used when i'm lazy and just want to bang something out on a clean computer
- Orchestrator: takes a huge design list and breaks them down into smaller pieces, creates issues, and dispatches agents. Natural balancer node. 

</human>


Individual modules:
- SamDesk Engine (`source/SamDesk-Engine/samdesk_engine/`): the base of the program. One `Engine` per process owns the Dear PyGui context, viewport, menu bar, and a five-slot dock, plus the frame loop and Supervisor start-up. It never imports a panel; `source/SamDesk-Canvas/main.py` hands it the panels.
- SamDesk canvas (`source/SamDesk-Canvas/`): endless Dear PyGui canvas hosted as engine panels. Discovers FE nodes from `source/nodes/**/pyproject.toml` (`SamDesk.nodes` manifest) via `get_fe_spec()`. Owns Supervisor (BE started on launch via `ensure_supervisor_running()`; collapsible operator panel). Dropping a node that also has a BE `XADD`s `SUPERVISOR:LAUNCHREQUEST` over Redis. The operator image installs `source/requirements.txt` into `/opt/samdesk` and bind-mounts this worktree; it does not `pip install` nodes. Host run: `python source/run_canvas.py`.
  - Supervisor (`source/SamDesk-Canvas/supervisor/`): Canvas infrastructure — process lifecycle manager (`SUPERVISOR:LAUNCHREQUEST` / `SUPERVISOR:KILLREQUEST` / `RUNNINGNODES`). Not a Catalog node.

- Nodes (`source/nodes/`): one folder per node. `apply_import_path()` puts those directories, `source/SamDesk-Contracts/`, and the canvas/engine roots on `sys.path` and `PYTHONPATH`. Node packages are imported from the worktree. They are not pip-installed.
  - Git (`source/nodes/Git`): FE-only GIT source — a repo URL, a connection lamp, and a GIT out pin that feeds that URL to every cabled GIT sink.
  - Folder (`source/nodes/Folder`): FE-only FOLDER source — broadcasts a folder grant’s name on a FOLDER pin.
  - Pulse (`source/nodes/Pulse`): FE-only WILDCARD timer and tap.
  - Model (`source/nodes/Model`): FE-only MODEL source — search the catalog, queue a model, click a row to broadcast it.
  - VisionBoard (`source/nodes/VisionBoard`): FE-only sticky-note board with containers, pan, and zoom. No cables.
  - CloudFactory (`source/nodes/CloudFactory`): FE + BE node — follows Cursor **cloud** agents to a PR. The work stage publishes the order on this node's WHERE pin; this panel does not take a GitHub URL or issue text. See [`source/nodes/CloudFactory/README.md`](source/nodes/CloudFactory/README.md).
  - CloudRemote (`source/nodes/CloudRemote`): FE + BE node — the same cloud agent, launched onto a local machine chosen in the dropdown. See [`source/nodes/CloudRemote/README.md`](source/nodes/CloudRemote/README.md).
  - GitIssueBuilder (`source/nodes/GitIssueBuilder`): FE-only chat that files a GitHub issue on the cabled repo.
  - WorkDispatcher (`source/nodes/WorkDispatcher`): FE-only tool that lists `agent-ready` GitHub issues. A ticket click publishes a WHATWHY contract — a `WORK:<order_id>` hash, then that key on `WORK:<sink_id>` — to the cabled work stage. See [`source/nodes/WorkDispatcher/README.md`](source/nodes/WorkDispatcher/README.md).
  - MergeManager (`source/nodes/MergeManager`): FE-only tool that lists PRs whose merge-check `mergeable` status failed and publishes a WHATWHY contract whose `ref` is that pull request's branch. Catalog id `merge_manager`, title MERGEMANAGER. See [`source/nodes/MergeManager/README.md`](source/nodes/MergeManager/README.md).
  - WorkStage (`source/nodes/WorkStage`): FE-only stage. MODEL, WHATWHY, and WILDCARD come in; it adds the model and publishes the package on the cabled factory WHERE pin.

Shared contract: `samdesk-contracts` package in `source/SamDesk-Contracts/` (`FeSpec` / `BeSpec`, entry-point discovery, Supervisor client). Redis IPC docs live alongside it. Import it by putting `source/SamDesk-Contracts/` on `PYTHONPATH` (`apply_import_path()` does this).

## Tests

`pytest` from the repo root. The suite boots the real canvas on Xvfb, drops nodes from the Catalog, fires the widgets' real callbacks, and asserts the Redis payloads and git state that result — so bugs at module seams get caught mechanically. Canvas tests need `DISPLAY` and a local Redis. See [`docs/humans/specs/integration_testing.md`](docs/humans/specs/integration_testing.md).

## Environment

Project env for pytest is the repo `.venv` (Python 3.13), not conda:

```bash
python -m venv .venv
.venv/bin/python -m pip install -r source/requirements.txt -r source/requirements-dev.txt
```

On Windows the interpreter is `.venv\Scripts\python`. `.vscode/settings.json` points the Cursor interpreter at `.venv` and auto-activates it in integrated terminals. Host extras (1Password keyring) are `source/requirements-host.txt`. Operator Canvas is Docker, not that host env — rebuild with `python tools/scripts/up.py`.

`source/requirements.txt` says node packages are imported from the worktree, not pip-installed. After the venv install, `apply_import_path()` (and `python source/run_canvas.py`) put Contracts, Engine, Canvas, and each node directory on `PYTHONPATH`. Do not `pip install -e` Canvas, Contracts, or Nodes.

Redis defaults to `redis://127.0.0.1:6379/0` (`REDIS_URL`). On Windows, avoid `localhost` — Docker Redis binds IPv4 only and `localhost` often resolves to `::1` first, adding ~2s per client connect. Canvas boot flushes Redis only when `DEV_FLUSH_MODE` is explicitly `1` / `true` / `yes` / `on` (default off).

## Containers

`python tools/scripts/up.py` builds and starts the operator compose project (`source/docker-compose.yml`): `canvas` (`samdesk-canvas`), `server` (`samdesk-server`), and `redis-insight`. The canvas container starts `redis-server` and publishes the Dear PyGui desktop through Selkies at [http://127.0.0.1:8082](http://127.0.0.1:8082). Host clients use `redis://127.0.0.1:6379/0`. The `server` service runs the webhook receiver and spawns the ngrok tunnel to that receiver. It publishes no host ports. The tunnel address and the delivery logs are written under `output/ingress/`.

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
