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
   - the platform secrets `CURSOR_API_KEY`, `GH_TOKEN`, `GITHUB_TOKEN`, `REDIS_PASSWORD`, `OP_SERVICE_ACCOUNT_TOKEN`, `NGROK_AUTHTOKEN` and `GITHUB_WEBHOOK_SECRET`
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
   - git, graphs included; a secret is never a graph parameter. The value
     lives in 1Password. `secrets.op.env` holds `op://` references, which are
     not secret
   - Redis or local pub/sub
   - logs, traces, and error text: name the missing secret, never print the value
   - agent prompts and work orders
   - node UI, which shows only whether a secret is set
   - the Docker image (`.dockerignore` excludes `.env`), or the container
     itself: it never receives the 1Password token and cannot reach the vault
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
- Grant a folder with `python tools/scripts/secret_store.py grant notes C:\Users\me\Notes`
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
| Secrets | On start, `SamDesk-Canvas/main.py` clears any copy of them from its environment, then reads them from 1Password | `tools/scripts/up.py` and `tools/scripts/launch.py` resolve them on the host and hand them to compose as file secrets. They arrive in `/run/secrets` (not shown by `docker inspect`), with `SAMDESK_SECRETS_DIR=/run/secrets`. The container cannot reach 1Password |
| Folders | `SAMDESK_FOLDERS` holds the real paths | Each grant is bind-mounted at `/resources/<name>` (read-only unless writable), and `SAMDESK_FOLDERS` holds the mount points |
| `.env` | Never a source of secrets. Compose reads it only for the non-secret keys in `.env.example` | Masked: `/workspace/.env` is an empty placeholder (`docker/env.masked`) |

## 1Password

1Password holds every secret value. SamDesk keeps no store file, and no key
file for one. The host calls the 1Password CLI (`op`, installed separately) and
nothing else does.

- **Where a secret lives.** The secret `GH_TOKEN` is the item `GH_TOKEN` in the
  `SamDesk` vault, read as `op://SamDesk/GH_TOKEN/credential`, else
  `.../password`. Name each item exactly as the secret and use an API
  Credential or Password item. `SAMDESK_OP_VAULT` changes the vault.
  `secrets.op.env` in the worktree root points a name at any other `op://`
  reference (`NAME=op://vault/item/field`). References are not secret, so the
  file is committed.
- **How `op` signs in: one way.** `python tools/scripts/secret_store.py set-token`
  keeps the service account token in the OS keychain (service `SamDesk`,
  account `op-service-account-token`), and that is the only source. There is no
  environment-variable token, no desktop-app sign-in, no `.env`, and a variable
  of the same name in your shell does not supply a secret either. `op` runs with
  every `OP_*` variable of the shell removed. With no keychain token, `op` is
  never called and the launchers and canvas start with those secrets unset. The
  token is given to `op` alone. It never enters the canvas process environment
  and never reaches a back-end or the container, and log redaction covers it.
  `set-token` rejects a value that is not shaped like a token.
- **Dependencies.** `pip install -r source/requirements-host.txt` (`keyring`) on the
  computer that launches SamDesk. The canvas image installs nothing for this.

This computer's config folder holds `folders.json` (grants) and
`compose.override.json` (the launchers' folder mounts, rewritten on every
launch). It is `%LOCALAPPDATA%\SamDesk` on Windows,
`~/Library/Application Support/SamDesk` on macOS, and
`$XDG_CONFIG_HOME/samdesk` elsewhere. `SAMDESK_CONFIG_DIR` overrides it.

```bash
python tools/scripts/secret_store.py                 # setup and references; reads no secret
python tools/scripts/secret_store.py check           # read each secret once: ok, or why not
python tools/scripts/secret_store.py check GH_TOKEN  # one name
python tools/scripts/secret_store.py set-token       # prompts; keeps the token in the OS keychain
python tools/scripts/secret_store.py clear-token
```

The CLI prints names and reasons, never values.

**At launch** every value comes from 1Password and nowhere else. A launcher
prints which secrets 1Password supplied, and says why when it could not (no
token, `op` missing, a damaged token, or no such item). Every name in the
compose `secrets:` list is always set, empty when 1Password lacks it, because
compose refuses to start a service whose secret variable is unset. Use
`tools/scripts/up.py`: a plain `docker compose up` would read those names from your
shell or `.env`, which SamDesk does not allow. A running container keeps the
secrets it started with. `up.py` recreates it; `launch.py` does not.

## Moving between computers

- A new computer installs `op`, runs `set-token` with the service account
  token, and then `check`. Nothing is copied by hand: the vault is the one
  source.
- To retire a computer, or after losing one, revoke or rotate the service
  account token in 1Password. Nothing on the computer's disk opens the vault
  without it.
- Folder grants are not secret, but they are specific to one computer. They
  live in `folders.json`, not in the repo.

## Limits

- Front-ends share the canvas process and every secret it holds (Secrets,
  rule 4).
- Redaction misses values under 8 characters and transformed values.
- The desktop canvas calls `op` at startup. A slow or unreachable 1Password
  delays start by up to 15 seconds and leaves those secrets unset. The
  container is not affected: it gets what the launcher resolved.
- The service account token can read every item in its vault. Scope the vault
  to what SamDesk uses.
- When the host has no `.env`, Docker creates an empty one as the mask's
  mount point.
