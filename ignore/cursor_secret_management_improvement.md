# Secret management improvement
_Exported on 9/26/2026 at 18:04:59 EDT from Cursor (3.19.7)_

---

**User**

I want to improve the way that we manage secrets in MegaDesk. I want to preserve it having a good split between being containerized and also a desktop app, or having the same functionality that could be split both ways. I want to have some kind of secret injection that's better than just the .env file. It's because the .env is really hard when you're transferring it from computer to computer. I also want to add file paths as a resource that a connector can use, I think it would make sense to figure out those kinds of secret and trusted things, or a clear policy on that right now if we're going to expand

---

**Cursor**

I'll start by mapping how secrets and config flow through MegaDesk today (the `.env`, Docker, Supervisor, and connectors), then come back with a proposal.

Now let me look at how secrets are actually consumed by the Supervisor and nodes.

I haven't changed anything yet. Today MegaDesk has two tokens, `CURSOR_API_KEY` and `GH_TOKEN`, passed around as plain environment variables, and every process receives both. I'd replace that with one per-computer store that resolves both secrets and folder paths by name. Each node would get only what it declares, and the same contract would work on the desktop and in the container. Before I build it, I need three decisions from you (below).

**What's weak today**

- `docker-compose.yml` passes the tokens through `environment:`, so anyone can read them in plain text with `docker inspect megadesk-canvas`.
- The whole worktree is mounted at `/workspace`. Any process in the container can read `/workspace/.env`.
- The Supervisor gives every back-end a full copy of its own environment. That means Pulse and the demo nodes get your GitHub token too:

```226:232:c:\Users\WORKER\Desktop\MegaDesk\MegaDesk-Canvas\supervisor\process_registry.py
    env = os.environ.copy()
    env[ENV_UNIQUE_ID] = unique_id
    env[ENV_NODE] = spec.name
    env[ENV_LOG_PATH] = str(log_path)
    # The graph values the FE asked this BE to start with; read them back with
    # megadesk_contracts.parameters_from_env().
    env[ENV_PARAMETERS] = parameters or ""
```

- Most GitHub calls come from front-ends: GitIssueBuilder, WorkDispatcher, AutoIntegrate, PRManager and Git. All of them run inside the canvas process, so none of them can be given their own separate token.
- Nothing stops a token or a path like `C:\Users\WORKER\...` from being typed into a graph parameter, and `Graphs/*.json` is tracked in git. File paths have the same moving-between-computers problem as `.env`.
- Redis has no password by default, so it must never carry a secret.

**Proposed design**

- **Declare names, not values.** Each node lists the secrets and folders it needs in a small file next to its `parameters.yaml`. Graphs refer to a folder by name (for example `notes`), never by an absolute path.
- **One store per computer, resolved on the host at launch.** The store backend is swappable (question 1). A new computer should need one step at most, such as pasting one key, instead of copying `.env` around.
- **The same contract in both modes.** Nodes call a Contracts helper like `get_secret("GH_TOKEN")` or `get_resource("notes")`, and never know which mode they're in:
  - On the desktop, the launcher resolves values straight into the process.
  - In the container, the launcher resolves them on the host. Secrets reach the container as files under `/run/secrets`, which `docker inspect` doesn't show. Each granted folder is mounted at `/resources/<name>`, read-only unless the grant says read-write.
- **Least privilege.** The Supervisor passes each back-end only what it declared.
- **Where it lives.** The declaration format and reader go in Contracts, the injection goes in the Supervisor, and the resolving goes in the launch scripts. It stays out of the engine.

**Draft policy**

- **Trust levels:**
  - Code in the repo and you at the keyboard are trusted.
  - Graph files can name grants but can't create them.
  - Issue and PR text, and anything a model or agent produces, is untrusted and can never pick a secret or a folder.
- **Secrets never go in:** git (graphs included), Redis or pub/sub messages, logs and traces, agent prompts or orders, image layers, or node UI. The UI only shows whether a secret is set or missing.
- **Folders:** read-only by default, read-write only when granted explicitly. A resolved path can't climb out of its grant with `..`. Agents running on your machine, such as CloudRemote workers, only work inside granted folders.
- **Limit:** inside the canvas process, per-node limits are a convention that tests check, not a hard wall. A hard wall means moving the GitHub calls into back-ends later.

If you pick the encrypted-file option: when a computer's key leaks, every token ever stored in that file's git history is exposed. Rotate tokens when you retire a machine, and if the repo is public, keep the file in a synced folder rather than in git.

**Secrets and trusted resources**

> **Where should secrets live so they move easily between computers?**
> - Encrypted secrets file that travels with the repo or a synced folder, unlocked by one key per computer kept in the OS keychain (Recommended) ✔
> - A password manager I already use (1Password or Bitwarden CLI); config files only hold references to vault items
> - OS keychain only; I re-enter tokens once on each new computer

> **When you say a connector uses a file path, what is the connector?**
> - A new cable kind, like GIT: a source node broadcasts a folder and cabled sinks use it ✔
> - A node's own access: I grant a node a named folder, no cable involved
> - Both: named folders granted per computer, plus a cable kind that passes one to other nodes

> **How far should the first pass go?**
> - Policy doc, the Contracts declaration and reader, and Supervisor least-privilege injection, with tests; launcher and compose changes next (Recommended) ✔
> - Everything end to end, including the host resolver, compose file secrets, and folder mounts
> - Just write the policy for review first

The shape is clear now. Two back-ends exist today, CloudFactory and CloudRemote, and seven nodes read secrets. I'll check the remaining call sites and existing tests before editing.

Before editing, I'll get a baseline of the non-canvas test suite so I can tell pre-existing failures from new ones.

There's no repo `.venv` on this machine yet, and TESTING.md asks for a Python 3.13 venv rather than conda. I'll check which interpreters are installed.

There's already a `megadesk-test-runner` container up. I'll check how it's set up so I can run the suite there.

A pre-existing collection error exists in `tests/test_redis_provision.py`: it imports a `DEFAULT_REDIS_PORT` that doesn't exist. I'll rerun the baseline and let pytest continue past it.

The tracked graphs are clean: no host paths or tokens. Now I'll start editing, beginning with a shared parser for the flat name lists so `secrets.yaml` reads exactly like `parameters.yaml`.

Now the secrets contract itself.

I'll tighten `scoped_env` and make the name-shape check private.

Now the folder-grant reader, which the future folder cable's sinks will call.

Next, `BeSpec` gets a `secrets` field so the Supervisor knows what each back-end declared.

Now the Supervisor: each back-end's environment is scoped to what it declared.

Next, the existing secret readers switch to `get_secret`.

Now each node that reads a credential declares it. Back-end nodes pass the declaration through `BeSpec`.

Now the tests. First, the contract unit tests plus a Supervisor launch test that captures the environment a back-end actually receives.

Next, a policy test that checks the whole tree. Since front-ends share the canvas process, this test is the only thing that enforces their declarations. Let me confirm the graph file shape first.

Running the new tests in the test-runner container:

All 44 pass. A policy test that always passes proves nothing, so I'll print what the scanner actually detects for each node.

Detection matches what I expected for every node. One more quick check: the scanner flags direct environment reads and undeclared use on sample code.

The scanner catches direct environment reads, human_gate GitHub calls, and `cursor_sdk` imports. Now the policy doc itself, `Docs/secrets.md`.

Now updating `Docs/node_protocol.md` so the node contract mentions `secrets.yaml` and `BeSpec.secrets`.

Now `Docs/ROBOTS.md`: a section on the new API, plus the Supervisor launch bullet.

Now the full suite, as AGENTS.md requires after a contract change. I'll check how the test-runner container is normally driven first, since canvas tests need a display and a test Redis.

Running the full suite (canvas tests included) under Xvfb, using the same command as the earlier engine checkpoint:

The marker filter picked up almost nothing, so I'll rerun the whole suite now that the test Redis is up.

With Redis available: 599 passed, 1 skipped, and 8 failed. The 8 are exactly the ones already listed in the bugs doc, the same set as the last engine checkpoint. I'll remove the throwaway Redis.

No lint errors. A final read of the core module and a look at what changed:

I've built the first pass. Back-ends now receive only the secrets they declare, and nodes read credentials through one reader, `get_secret`. There's a new reader for named folders, and `Docs/secrets.md` sets out the policy. Your `.env` still works unchanged; the encrypted store is the next pass.

On the full suite, with a test Redis running, 599 passed, 1 was skipped and 8 failed. All 8 failures are already filed in `Docs/Bugs/stale_model_and_pr_manager_tests.md` and happen without these changes. The 44 new tests all pass. I started a throwaway test Redis for that run and removed it afterwards.

**What changed**

- **Declaring secrets.** A node that uses a credential lists its name in a `secrets.yaml` next to its `parameters.yaml`, in the same format. Seven nodes now have one:
  - `CURSOR_API_KEY` and `GH_TOKEN`: CloudFactory, CloudRemote, GitIssueBuilder
  - `GH_TOKEN` only: WorkDispatcher, AutoIntegrate, PRManager, Git
- **Reading secrets.** `get_secret(name)` looks for a file in a secrets folder first, then the environment variable. `GH_TOKEN` also accepts `GITHUB_TOKEN`. The existing token reads now go through it.
- **Least privilege for back-ends.** The Supervisor used to hand every back-end a full copy of its environment. Now each one gets only the secrets on its `BeSpec.secrets`. Any other variable that looks like a credential (`*_TOKEN`, `*_API_KEY`, `*_PASSWORD`, and similar) is withheld too, so stray keys in your shell don't leak into nodes.
- **Named folders.** `resolve_folder("notes")` maps a short name to a real folder on this computer, read-only unless the grant says writable. `FolderGrant.within(...)` builds a path under it and refuses anything that would climb out, including `..` and symlinks. The folder cable you chose will carry the name, never the path, and each sink resolves it where it runs.
- **Policy tests.** `tests/test_secret_policy.py` fails when:
  - a node reads a credential without declaring it, or reads one straight from `os.environ`
  - a back-end's declaration doesn't reach its `BeSpec`
  - a graph parameter is a secret
  - a tracked graph contains a token or a host path

**Limits of this pass**

- Front-ends run inside the canvas process, which holds every secret, so only the tests hold them to their declarations. A node that needs a hard boundary has to move its credentialed calls into a back-end.
- Tokens are still visible in `docker inspect` and at `/workspace/.env` inside the container. The next pass fixes both.

**Next pass**

- A host-side resolver: an encrypted secrets file with one key per computer, kept in the OS keychain.
- Compose file secrets instead of environment variables, and bind mounts for granted folders.
- Redacting secret values from logs.
- The folder cable and its source node. I held these back because the node rules require a layout (`layout.png`) and API sign-off from you first.

`AGENTS.md`, `.cursorignore` and `Graphs/mega_cloud.json` were modified outside this work; I left them alone. Nothing is committed.

