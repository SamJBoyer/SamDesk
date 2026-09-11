<human>
MegaDesk is my personal work orchestration platform. It built it as an infinitely customizable dashboard where I make custom GUIs (called nodes) to design a visual workflow for anything. 

MegaDesk is written in 3 parts: 
MegaDesk-Canvas is a python gui that contains the infinite canvas that nodes are placed onto. An instance of a canvas is called a “graph”. MegaDesk-Canvas is a unified front-end to orchestrate anything. 
MegaDesk-Supervisor is a python back-end manager that controls the lifecycles of each node’s backend. This allows node’s to have asynchronous backends that don’t lag the entire Canvas. It also stops you from losing all your work if you fat finger the close button or switch graphs. Also in-control of logs via pipes from node's procs. 

Design principles: 

Expressiveness is the priority. The dream is to take any arduous process and turn it into a little digital factory board. This means nodes are designed to be fairly source agnostic. This makes it easier to hijack existing nodes to serve new purposes and serves the “re-useability” purpose of modularity. It is, however, kind of a security vulnerability and makes dependency control a little more difficult. 

What is a node: 


A node is basically just a script. Almost anything can be a node, as long as it has these characteristics: 
Have a pyproject wrapper that contains MEGADESK metadata. This is how the Canvas discovers available nodes.
Have get_fe_spec(), get_be_spec(). Methods that are called by the Canvas or Supervisor to get setup/teardown instructions. 


Implementation of what the methods due is left to node-based implementation. 

Nodes I use:
- WorkDispatcher: probes a git remote for a target label and turns issues into tickets. Pressing the tickets publishes them as CLOUDORDERs for CloudFactory
- CloudFactory: deploys a cloud agent with Cursor.
- PrManager: pull request manager to quickly validate agent's work and merge.
- AutoIntegrate: looks for merge conflicts and allows you to dispatch a cloud agent to merge them via the factory pathway

Planned nodes: 
- Ralph node: takes a local repo and sends agents to work on it until all issues are resolved. Works serially and no sandbox. Used when i'm lazy and just want to bang something out on a clean computer
- Orchestrator: takes a huge design list and breaks them down into smaller pieces, creates issues, and dispatches agents. Natural balancer node. 

</human>


Individual modules:
- MegaDesk canvas (`MegaDesk-Canvas/`): endless Dear PyGui canvas. Discovers FE nodes from `MegaDesk.nodes` via `get_fe_spec()`. Owns Supervisor (BE started on launch via `ensure_supervisor_running()`; collapsible operator panel). Dropping a node that also has a BE `XADD`s `SUPERVISOR:LAUNCHREQUEST` over Redis. Install with `pip install -e MegaDesk-Canvas` (after `pip install -e MegaDesk-Contracts`).
  - Supervisor (`MegaDesk-Canvas/supervisor/`): Canvas infrastructure — process lifecycle manager (`SUPERVISOR:LAUNCHREQUEST` / `SUPERVISOR:KILLREQUEST` / `RUNNINGNODES`; Redis DB 0 streams, DB 1 persistent keys). Not a Catalog node.

- Nodes (`Nodes/`): productivity nodes installed via `pip install -e Nodes/<name>` (or `.[canvas]` where noted).
  - CloudFactory (`Nodes/Factory/CloudFactory`): FE + BE node — follows Cursor **cloud** agents to a PR. Orders come from WorkDispatcher or AutoIntegrate; this panel does not take a GitHub URL or issue text. See [`Nodes/Factory/README.md`](Nodes/Factory/README.md).
  - PRManager: FE-only Dear PyGui tool that lists open PRs whose merge-check `mergeable` status succeeded, pulls the tracked PR into a gitignored `Scope/`, and opens it in the browser, VS Code, or Cursor.
  - Human gates (`Nodes/HumanGates/`): the nodes where a person approves a step. See [`Nodes/HumanGates/README.md`](Nodes/HumanGates/README.md).
    - WorkDispatcher: FE-only tool that lists `agent-ready` GitHub issues and publishes a CLOUDORDER.
    - AutoIntegrate: FE-only tool that lists PRs whose merge-check `mergeable` status failed and orders CloudFactory to fix that pull request on the PR's own branch.

Shared contract: installable `megadesk-contracts` package in `MegaDesk-Contracts/` (`FeSpec` / `BeSpec`, entry-point discovery, Supervisor client). Redis IPC docs live alongside it (DB 0 ephemeral / DB 1 Supervisor persistent).

## Tests

`pytest` from the repo root. The suite boots the real canvas off-screen, drops nodes from the Catalog, fires the widgets' real callbacks, and asserts the Redis payloads and git state that result — so bugs at module seams get caught mechanically. It needs a desktop session (Dear PyGui renders; it is not headless) and a local Redis, and uses DBs 14/15. See [`Docs/integration_testing.md`](Docs/integration_testing.md).

## Environment

Project env is the conda env `MEGADESK` (Python 3.13, at `anaconda3/envs/MEGADESK`) with all packages pip-installed `-e`. `.vscode/settings.json` auto-activates it in every Cursor-integrated terminal (PowerShell, Command Prompt, Git Bash) — new terminals start with `(MEGADESK)` already active. To activate it manually elsewhere: `conda activate MEGADESK`. To reinstall all Nodes from scratch, run `python scripts/refresh_nodes.py` from the MEGADESK env.

Redis defaults to `redis://127.0.0.1:6379/0` (`REDIS_URL`). On Windows, avoid `localhost` — Docker Redis binds IPv4 only and `localhost` often resolves to `::1` first, adding ~2s per client connect. Set `DEV_FLUSH_MODE=0` to skip flushing live DB 0/1 on every canvas boot when you do not need a clean Redis pair.

## Containers

`docker compose up --build` runs Redis and MegaDesk-Canvas in Docker and publishes the Dear PyGui desktop through Selkies at [http://127.0.0.1:8082](http://127.0.0.1:8082). Redis stays on `127.0.0.1:6379` for host clients. See [`Docs/container.md`](Docs/container.md).

## Scripts (`scripts/`)

- `refresh_nodes.py` — uninstalls every node under `Nodes/` (at any depth) from `MEGADESK` and reinstalls it editable, then verifies entry-point discovery.
- `refresh_contracts.py` — reinstalls megadesk-contracts and megadesk-canvas.
- `master_refresh.py` — down_nodes → refresh_contracts → refresh_nodes.
- `down_nodes.py` — stops live Supervisor and managed BEs so locks do not interfere with local work.
- `start_redis.py` — starts the compose `redis` service (`127.0.0.1:6379`). Does not start Canvas.
- `stop_redis.py` — removes Redis containers without `compose down` of Canvas / Selkies.
- `push_dev_local.sh` — pushes local `dev` to `origin/dev`, the branch factories start work from.
