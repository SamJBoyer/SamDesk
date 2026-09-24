# Suggestions: MegaDesk subnodes, specs, and discovery

Working notes from the 2026-09-17 canvas / subnode discussion. Not a protocol change. Do not treat this as live `node_protocol.md`.

The product is a Dear PyGui graph engine with two shells (native Windows and Docker + Selkies). Subnodes should feel like classic node graphs (compact boxes, typed edges, canvas-level zoom). Catalog today is `importlib.metadata` group `MegaDesk.nodes`, which indexes the **running env**, not the `Nodes/` tree.

---

## 1. Keep the three specs

One node identity, three optional halves:

| Spec | Owner | Job |
|---|---|---|
| **FeSpec** | Canvas | Compact graph body: title, a few controls, typed pins. `build(parent, *, tag_prefix, width, height)`. |
| **BeSpec** | Supervisor | Local process: `argv` + `cwd`. |
| **InspectSpec** | Canvas inspector pane | Dense UI when that member is selected (ticket lists, PR tables, run monitors). |

Getters on the same shim:

```python
def get_fe_spec(parameters=None) -> FeSpec | None: ...
def get_be_spec() -> BeSpec | None: ...
def get_inspect_spec(parameters=None) -> InspectSpec | None: ...
```

Missing function or `None` means that half does not exist. FE-only, BE-only, inspect-only, and any mix are all valid.

Do not fold inspect into a `native_graph` flag forever. Do not invent HTTP/Redis “node metadata APIs” to find nodes.

---

## 2. Visual contract (subnodes)

Canvas zoom is already the right scaling model. The break is two host types:

| Family | Examples | What it is |
|---|---|---|
| `native_graph=True` | Git (~280×72), Pulse, Oscillator / Chroma / Stage | Classic box, pins on the `dpg.node` |
| default (`False`) | WorkDispatcher (~780px kanban), PRManager, CloudFactory, AutoIntegrate | Mini-app in a scrolling `child_window`, pins bolted on after |

Git/Pulse already match the principles (proportionate scale, classic nodes, edges first). Productivity FEs do not: wheel-zoom then has to scale a dashboard.

**One host type.** Every graph member is the compact native node. No scrolling content shell. Canvas owns title, costume, cut, position, zoom.

**Fixed size, canvas zoom.** Width/height are spec constants (~200–320 wide; height = pin rows + a few controls). Operators do not drag-resize. Lists do not grow the node.

**Pins are why it is on the graph.** A graph member declares typed pins. No pins → it is a panel, not a node. Catalog and Supervisor stay pinned chrome.

**Dense UI is the inspector.** Ticket columns, PR lists, run tables live in a pinned inspector when that member is selected (same chrome pattern as Supervisor). The node shows lamps, a couple of fields, and cables.

Example: WorkDispatcher on the board is GIT in, WORK out, label, depth, count. Inspector holds the two columns. CloudFactory is WORK in + run lamps on the node; run table + abort in the inspector.

`native_graph` should become the default (then the only graph host), not a demo-only flag.

---

## 3. Discovery: identities, not specs

Discovery finds **identities**. The three getters are how one identity answers “which halves do I have?” They are not three catalogs.

### Stop

- **`importlib.metadata` / `MegaDesk.nodes` as the source of truth.** That is env-dependent. Windows, Docker, and a stale conda install can disagree while the same `Nodes/` tree is on disk. `refresh_nodes.py` and per-node `pip install -e` lines in `docker/Dockerfile` exist because of this. The operator image currently installs a subset of `Nodes/` (WorkDispatcher, AutoIntegrate, PRManager, CloudFactory, Demo, Git, Pulse); other packages in the tree are invisible in that env unless patched by hand.
- **A root `nodes.json` you have to remember to edit.** Second registry; it will drift from the tree.
- **Callables in YAML.** Identity is data; behavior stays Python.
- **Two catalogs for first-party nodes** (entry points + filesystem). Optional pip-plugin indexer later, not for shipped nodes.

### Unit

One file, one name, three optional specs:

```text
Nodes/**/<name>_node.py
```

`work_dispatcher_node.py` → `work_dispatcher`. `oscillator_node.py` → `oscillator`. Nested folders (`Factory/`, `HumanGates/`, `Demo/`) are grouping only; they are not part of the name. Demo already fits: three `*_node.py` in one folder, three identities.

That name is the same string graphs store as `node_name` and Supervisor already gets as `node_endpoint`.

**Shim rule:** top-level imports are stdlib + `megadesk_contracts` only. Dear PyGui, GitHub clients, `cursor-sdk` stay inside the getters. Supervisor can import `cloud_factory_node` and call `get_be_spec()` without pulling a GUI stack.

`FeSpec.name` must equal the filename key. On load, if they differ, log and **the filename wins**.

### Where it looks

Use the existing worktree helper: `resolve_worktree_root() / "Nodes"`.

| Root | Role |
|---|---|
| `<worktree>/Nodes` | shipped product (Windows install and Docker `COPY` of the same tree) |
| `MEGADESK_NODES_ROOT` | override when the MSI layout is not “canvas’s parent” |
| `MEGADESK_NODES_PATH` | extra plugin dirs (optional, later) |

Scan `*_node.py`, skip `__pycache__` / tests. Put the file’s parent on `sys.path`, `importlib.import_module("<name>_node")`. `BeSpec.cwd` is that parent. `parameters.yaml` stays beside the shim.

Canvas and Supervisor **share this indexer** in `megadesk_contracts`. They do not each invent a catalog.

Capability is probed by calling the getter, not by flags in a sidecar. If a yaml said `be: true` and `get_be_spec()` returned `None`, that would be a lie. Skip the flags.

### When code actually loads

| Moment | What runs |
|---|---|
| Boot / palette | walk files → names. Load a shim only if you need description/icon, or call `get_fe_spec()` once the shim is cheap |
| Drop / graph open | `get_fe_spec(parameters=…)` then `build()` |
| Selection | `get_inspect_spec(parameters=…)` then inspector `build()` |
| `LAUNCHREQUEST` | `get_be_spec()` then `Popen` |

Do not import every node app at canvas start. Do not have Supervisor pre-import every FE.

### Contracts API (replace entry-point scan)

- `discover_nodes()` → name, root, module path
- `load_fe_spec(name, parameters=None)`
- `load_be_spec(name)`
- `load_inspect_spec(name, parameters=None)`
- `discover_frontends()` / `discover_backends()` become filters over that index (`get_*` is not `None`)

Palette stays `megadesk:<name>`. `FeSpec.backends` still names which BE identities to launch; those names resolve in the **same** index.

### Packaging

`pyproject.toml` entry points stop being runtime. First-party nodes do not need `pip install -e Nodes/…` to appear. Docker stops listing each node. The MEGADESK env / lockfile still installs **libraries** (`redis`, `cursor-sdk`, DPG). Discovery is “is the file in `Nodes/`?”, not “did setuptools write dist-info?”.

---

## 4. Suggested order of work

1. **Catalog is the tree.** Filesystem discovery in `megadesk_contracts`. Canvas + Supervisor both call it. Dockerfile stops listing each node. Lockfile absorbs first-party deps. Graph `node_name` unchanged.
2. **Inspector panel.** Same chrome pattern as Supervisor (collapsible rail). Selection drives it. `InspectSpec` fills the pane; `FeSpec.build` stays the compact node.
3. **Fold productivity FEs.** Git/Pulse/demos already match. WorkDispatcher / AutoIntegrate / PRManager / CloudFactory: strip inner `child_window` lists onto `get_inspect_spec()`, keep pins + a short header on `get_fe_spec()`. New nodes follow that only.

Do not rewrite `FeSpec` / `BeSpec` fields except `native_graph` becoming the default. Do not fork nodes per OS. Do not keep two host types.
