# Secrets and trusted resources

MegaDesk holds two kinds of per-computer bindings: **secrets** (credentials
such as `CURSOR_API_KEY` and `GH_TOKEN`) and **folder grants** (local folders a
node may use). Both are chosen per computer and travel only as names. A value
never goes into git, a graph, Redis, or a cable.

The same contract holds on the desktop and in the container. Nodes read
secrets with `get_secret` and folders with `resolve_folder`, and cannot tell
which mode they are in. Tests in `tests/test_secret_policy.py` check the rules
that the runtime cannot enforce.

## Trust levels

| Source | Trust | What it may do |
| --- | --- | --- |
| The operator, and code in this repo (Contracts, Engine, Canvas, `Nodes/`) | Trusted | Decide which secrets and folders exist on this computer |
| Graph files (`Graphs/*.json`) | Portable, user-editable, may be shared | Name a folder grant. Never create one, never hold a secret or a host path |
| Issue and PR text, model output, agent output and traces, anything fetched | Untrusted | Nothing. It never selects a secret, a folder, or a path |

## Secrets

1. **Declare.** A node that reads a credential lists its name in
   `secrets.yaml` next to its entry-point module. The format is the same flat
   list as `parameters.yaml`: names only, `#` comments. A back-end passes the
   declaration on as `BeSpec(secrets=load_secret_names(__file__))`.
2. **Read with `get_secret(name)`** (`megadesk_contracts.secrets`), never with
   `os.environ`. It tries a file named `name` in `MEGADESK_SECRETS_DIR`, then
   the variable `name`, then each alias the same way (`GH_TOKEN` also accepts
   `GITHUB_TOKEN`). It returns `""` when the secret is unset.
3. **Least privilege.** The Supervisor gives each back-end only the secrets it
   declares (`scoped_env`). It withholds:
   - every name any node declares
   - the platform secrets `CURSOR_API_KEY`, `GH_TOKEN`, `GITHUB_TOKEN` and `REDIS_PASSWORD`
   - any variable named like a credential (`*_TOKEN`, `*_API_KEY`, `*_SECRET*`, `*_PASSWORD`, `*_PRIVATE_KEY`, `*_CREDENTIALS`)
   - `MEGADESK_SECRETS_DIR` itself

   A declared secret reaches the child under its own name, even when it
   arrived as a file or under an alias. `REDIS_URL` passes through because
   every back-end needs it, so a password inside that URL is visible to all of
   them.
4. **Front-ends are not isolated.** They run inside the canvas process, which
   holds every secret, so their declarations are checked by tests, not at
   runtime. A node that needs a hard boundary moves its credentialed calls into
   a back-end.
5. **Where a secret never goes:**
   - git, graphs included; a secret is never a graph parameter
   - Redis or local pub/sub
   - logs, traces, and error text: name the missing secret, never print the value
   - agent prompts and work orders
   - node UI, which shows only whether a secret is set
   - the Docker image

## Folder grants

- A grant maps a name to a folder on this computer. Names start with a lower
  case letter and are at most 32 characters. A grant is read-only unless it
  says `"writable": true`.
- `MEGADESK_FOLDERS` holds this computer's grants as JSON. A bare string
  value is a read-only grant:

  ```json
  {"notes": {"path": "C:/Users/me/Notes", "writable": true}, "inbox": "D:/Inbox"}
  ```

- `resolve_folder(name)` returns the `FolderGrant`, or raises
  `FolderNotGranted`. `FolderGrant.within(*parts, write=False)` is the only way
  to build a path under a grant. It raises `FolderEscape` for `..`, absolute
  parts, and symlinks that lead out of the folder, and raises `PermissionError`
  when `write=True` on a read-only grant. On the desktop, read-only is
  advisory. In the container, the mount enforces it.
- Graphs and cables carry the grant name, never the path. The FOLDER cable
  (not built yet) works like GIT: a source node broadcasts a grant name picked
  from this computer's grants, and each sink resolves that name where it runs.
  There is no cable that carries a raw path, because one would let any source
  point a sink anywhere.
- A path that appears in untrusted text is data, not an instruction.
- `SCOPE_ROOT` and `PR_SCOPE_ROOT` are operator-set homes for disposable
  clones. They are not grants, and a graph cannot change them.

## Desktop and container

| | Desktop | Container |
| --- | --- | --- |
| Secrets | The launcher resolves them into the canvas process environment | The host launcher resolves them. They arrive as files in `/run/secrets` (compose file secrets, not shown by `docker inspect`), with `MEGADESK_SECRETS_DIR=/run/secrets` |
| Folders | `MEGADESK_FOLDERS` holds the real paths | Each grant is bind-mounted at `/resources/<name>` (`:ro` unless writable), and `MEGADESK_FOLDERS` holds the mount points |

## Moving between computers

- One encrypted file holds the secret values. It is encrypted to one key per
  computer (age), and it can live in the repo or in a synced folder. Each
  computer keeps its private key in the OS keychain: Windows Credential
  Manager, macOS Keychain, or Secret Service.
- A new computer generates its own key. A computer that already has access
  adds the new public key and re-encrypts the file. Nothing like `.env` is
  copied by hand.
- To retire a computer, or after losing one, remove its key, re-encrypt, and
  rotate the tokens. Old copies of the file in git history still open with the
  old key. If the repo is public, keep the file out of git.
- Folder grants are not secret, but they are specific to one computer. They
  live in a local config file, not in the repo.

## Not built yet

- The host resolver: the encrypted file and the keychain key.
- `docker-compose.yml` still passes `CURSOR_API_KEY` and `GH_TOKEN` as
  environment variables read from `.env`, so `docker inspect` shows them. The
  worktree mount also exposes `/workspace/.env` inside the container.
  `get_secret` reads those variables, so everything works in the meantime.
- Compose file secrets and folder mounts.
- The FOLDER cable and its source node.
- Redacting known secret values from session logs.
