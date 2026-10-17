# Secrets and trusted resources

SamDesk holds two kinds of per-computer bindings: **secrets** (credentials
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
2. **Read with `get_secret(name)`** (`samdesk_contracts.secrets`), never with
   `os.environ`. It tries a file named `name` in `SAMDESK_SECRETS_DIR`, then
   the variable `name`, then each alias the same way (`GH_TOKEN` also accepts
   `GITHUB_TOKEN`). It returns `""` when the secret is unset.
3. **Least privilege.** The Supervisor gives each back-end only the secrets it
   declares (`scoped_env`). It withholds:
   - every name any node declares
   - the platform secrets `CURSOR_API_KEY`, `GH_TOKEN`, `GITHUB_TOKEN` and `REDIS_PASSWORD`
   - any variable named like a credential (`*_TOKEN`, `*_API_KEY`, `*_SECRET*`, `*_PASSWORD`, `*_PRIVATE_KEY`, `*_CREDENTIALS`)
   - `SAMDESK_SECRETS_DIR` itself

   A declared secret reaches the child under its own name, even when it
   arrived as a file or under an alias. `REDIS_URL` passes through because
   every back-end needs it, so a password inside that URL is visible to all of
   them.
4. **Front-ends are not isolated.** They run inside the canvas process, which
   holds every secret, so their declarations are checked by tests, not at
   runtime. A node that needs a hard boundary moves its credentialed calls into
   a back-end.
5. **Where a secret never goes:**
   - git, graphs included; a secret is never a graph parameter. The encrypted
     store (`secrets.age`) and `secrets.recipients` are gitignored too
   - Redis or local pub/sub
   - logs, traces, and error text: name the missing secret, never print the value
   - agent prompts and work orders
   - node UI, which shows only whether a secret is set
   - the Docker image (`.dockerignore` excludes `.env` and `secrets.age`)
6. **Redaction is the backstop.** Every log handler SamDesk sets up (the
   canvas session log, the Supervisor log, each back-end's
   `configure_node_logging`) and every agent trace line replaces the value of
   any secret this process can read with `[redacted:NAME]`. It covers the
   platform secrets, every declared name and their aliases, and values of 8
   characters or more. A value that has been transformed, such as base64 or
   URL-encoded, is not caught, so rule 5 still applies.

## Folder grants

- A grant maps a name to a folder on this computer. Names start with a lower
  case letter and are at most 32 characters. A grant is read-only unless it
  says `"writable": true`.
- Grant a folder with `python scripts/secret_store.py grant notes C:\Users\me\Notes`
  (add `--writable` to allow writes) and remove it with `revoke notes`. Grants
  are saved in `folders.json` in this computer's config folder (below).
- At run time, `SAMDESK_FOLDERS` holds this computer's grants as JSON. The
  launchers and the desktop canvas fill it in from `folders.json`; one that
  is already set wins. A bare string value is a read-only grant:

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
  works like GIT. The **Folder** node (`Nodes/Folder`) broadcasts a grant name
  picked from this computer's grants. Each sink calls
  `connected_folder(node_tag)` (`samdesk_contracts.cables`), which resolves
  that name where the sink runs. It returns `None` when the pin is
  unconnected or empty, and raises `FolderNotGranted` when this computer
  lacks the name. There is no cable that carries a raw path, because one
  would let any source point a sink anywhere. No sink reads FOLDER yet.
- A path that appears in untrusted text is data, not an instruction.
- `SCOPE_ROOT` and `PR_SCOPE_ROOT` are operator-set homes for disposable
  clones. They are not grants, and a graph cannot change them.

## Desktop and container

| | Desktop | Container |
| --- | --- | --- |
| Secrets | On start, `SamDesk-Canvas/main.py` loads the store into its own environment, without overriding a variable already set | `scripts/up.py` and `scripts/launch.py` resolve them on the host and hand them to compose as file secrets. They arrive in `/run/secrets` (not shown by `docker inspect`), with `SAMDESK_SECRETS_DIR=/run/secrets`. The container cannot open the store |
| Folders | `SAMDESK_FOLDERS` holds the real paths | Each grant is bind-mounted at `/resources/<name>` (read-only unless writable), and `SAMDESK_FOLDERS` holds the mount points |
| `.env` | Read only by the launchers, as a fallback | Masked: `/workspace/.env` is an empty placeholder (`docker/env.masked`) |

## The store

`secrets.age` in the worktree root holds the secret values, encrypted with
[age](https://age-encryption.org) to one key per computer. It is ASCII-armored.
`secrets.recipients` beside it lists each computer's public key and name.
Both files stay on that computer: they are gitignored, and `.dockerignore`
keeps `secrets.age` out of image builds. Each computer keeps its private key
in the OS keychain (service `SamDesk`, account `age-identity`): Windows
Credential Manager, macOS Keychain, or Secret Service. The host needs
`pip install -r requirements-host.txt` (`pyrage`, `keyring`). The canvas
image does not install them.

This computer's config folder holds `folders.json` (grants), `config.json`
(`"store"`: a store somewhere other than the worktree), and
`compose.override.json` (the launchers' folder mounts, rewritten on every
launch). It is `%LOCALAPPDATA%\SamDesk` on Windows,
`~/Library/Application Support/SamDesk` on macOS, and
`$XDG_CONFIG_HOME/samdesk` elsewhere. `SAMDESK_CONFIG_DIR` overrides it.

```bash
python scripts/secret_store.py                     # status: computers, names set, grants
python scripts/secret_store.py init                # give this computer a key; create the store
python scripts/secret_store.py import-env          # copy credentials from .env (it is not changed)
python scripts/secret_store.py set GH_TOKEN        # prompts; the value is not echoed
python scripts/secret_store.py unset GH_TOKEN
python scripts/secret_store.py use-store D:/Sync/samdesk.age   # or --default
```

The CLI prints names and sources, never values.

**Precedence at launch:** a variable already set in the launching shell,
then the store, then `.env`. `GITHUB_TOKEN` fills `GH_TOKEN`. A launcher
prints where each secret came from, and says why when the store could not be
opened. Every name in the compose `secrets:` list is always set, empty when
unknown, because compose refuses to start a service whose secret variable is
unset. So plain `docker compose up` works only with every name set in the
shell; use `scripts/up.py`. A running container keeps the secrets it started
with. `up.py` recreates it; `launch.py` does not.

## Moving between computers

- A new computer runs `init` and prints its public key with `key`. To share
  one store, point both computers at a synced folder with `use-store` (the
  file is not in git). A computer that already has access runs
  `add-computer <name> <key>`, which re-encrypts the file to every listed key.
  Nothing like `.env` is copied by hand.
- To retire a computer, or after losing one, run `remove-computer <name>` and
  rotate the tokens. A copy of the file that computer already holds still
  opens with its old key.
- Folder grants are not secret, but they are specific to one computer. They
  live in `folders.json`, not in the repo.

## Limits

- Front-ends share the canvas process and every secret it holds (Secrets,
  rule 4).
- Redaction misses values under 8 characters and transformed values.
- When the host has no `.env`, Docker creates an empty one as the mask's
  mount point.
