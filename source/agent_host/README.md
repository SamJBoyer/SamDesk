# agent-host

The container that runs Claude Code for ClaudeCodeFactory (#555, #569). A coding agent
with a full shell (`--permission-mode bypassPermissions`) must not run next to the
canvas: on one loopback it would reach the password-less Redis and the MCP server, and
anything root there trusted in a directory it can write, it could forge. So it has a
container of its own, and the canvas reaches it only through files.

The job and run file format is `source/contracts/agent-control.md`. The canvas side is
`source/nodes/ClaudeCodeFactory/ClaudeCodeManager/`.

## What is in it

- Ubuntu, Node 22, the pinned `@anthropic-ai/claude-code` (`CLAUDE_CODE_VERSION` in the
  Dockerfile; the build fails if `claude --version` differs), `git`, `gh`, `iptables`.
- `agent_host/`, a **standard-library-only** Python runner. It imports nothing from
  SamDesk, and the image holds nothing of SamDesk: no Redis, no selkies, no checkout.
- Users `agent1`..`agent4` (uid 1101..1104), one per concurrent run, no home directory,
  no sudo, no capabilities.

## Isolation

| Threat | What stops it |
|---|---|
| The agent reaches Redis / MCP / any SamDesk service | its own compose network `agent-net` (shared with no other service), **and** an egress filter the runner installs before it takes any job (`firewall.py`): every private, link-local, CGNAT, multicast range is `REJECT`ed, loopback and Docker's DNS stay open, the internet is open. Needed because on Docker Desktop a container reaches the host's loopback-published ports (6379, 8765) through `host.docker.internal`, and verified below to reach the canvas network without the filter |
| The runner takes jobs with no filter | it fails closed: `egress` must be `filtered` in `heartbeat`, else every job is a `startup_error` |
| The agent reads the control channel or the secrets | `agent-control` and `/run/secrets` are mode 0700 root (the runner locks the latter at start); slot users cannot traverse them |
| One agent reads another's workspace | each workspace and home is `0700`, owned by that slot user; `/agent-work` is `0711` root, so a slot user can reach its own directory and list nothing |
| The agent forges what the canvas reads | it can't: the runner reads stdout/stderr through pipes and writes `state.json`, `events.jsonl` and `stderr.log` in `agent-control`, which no slot user can see. The canvas reads only those files and GitHub's REST API, never a path in a workspace |
| Root follows a planted symlink | root only creates (`mkdir` and `O_EXCL | O_NOFOLLOW`, `lchown`) in directories no slot user can write, and an existing name is an error. The clone and checkout run **as the slot user**; root never runs git in a workspace. Cleanup runs `purge` as the slot user (links are unlinked, never entered) and root only `rmdir`s the empty directory |
| A process outlives its run (`setsid`, a double fork) | stopping kills **every process of the slot uid** by `/proc` scan, repeated until two scans find none; the runner does this before a run, on cancel, on timeout, when the CLI exits, and on start-up for all slots |
| The CLI bills the API | the child environment is exactly `CLAUDE_CODE_OAUTH_TOKEN`, `GH_TOKEN`, `HOME`, `PATH`, `GIT_TERMINAL_PROMPT=0`; `ANTHROPIC_API_KEY` is not even in the container's secrets |
| A fork bomb / flood | `pids_limit: 4096`; stdout is read through a pipe, lines capped at 256 KiB, the file at 64 MiB, stderr at 256 KiB |
| The token in a git config | the home `.gitconfig` has only identity and `helper = !gh auth git-credential`; `gh` reads `GH_TOKEN` from the environment |

Capabilities: `cap_drop: ALL`, then `CHOWN DAC_OVERRIDE FOWNER KILL SETGID SETUID
NET_ADMIN` (own and chown the workspaces, become the slot users, kill their processes,
edit the egress filter). `no-new-privileges`, no published ports, no
`host.docker.internal`.

What it does **not** do: it is one network namespace and one `/tmp`, so slot users share
`/tmp` and the loopback with each other (each run is killed before the next starts in the
same slot, but two parallel slots see each other's loopback listeners). The agent can
use the internet, GitHub through `GH_TOKEN`, and the subscription. It is not a sandbox
against the GitHub token.

## One run

1. Claim `jobs/<id>.json` into `claimed/`, take a free slot (jobs wait if all are busy).
2. As root: `mkdir` `/agent-work/<id>` and `/agent-work/.home/<id>` (exclusive), hand them
   to the slot, write `.gitconfig`, `pr-title.txt`, `pr-body.md`, pictures.
3. As the slot user: `git clone`, `git checkout -B <branch> origin/<base>` (new) or
   `git checkout <branch>` (fix).
4. As the slot user, in its own session: `claude -p --output-format stream-json --verbose
   --model M --permission-mode bypassPermissions --max-turns N --session-id U`, the
   prompt on **stdin** from a root-written file (verified: the CLI reads it), so no title or
   text reaches a shell string. `gh pr create` has no title-file option, so the prompt tells
   the agent to use `--title "$(cat {HOME}/pr-title.txt)" --body-file {HOME}/pr-body.md`.
5. Pump stdout/stderr into `runs/<id>/`, watch the timeout and `cancel/<id>`.
6. When the CLI exits: kill whatever of the slot is left, write `state.json` (`exited`,
   with the exit code and `result`).

## Operating it

```
docker compose logs agent-host
docker compose exec agent-host python3 -m agent_host doctor [--no-run]
```

`doctor` checks the secrets (names only), the egress filter, `claude --version`, `git`,
`gh`, `claude auth status`, and a one-turn dry run (a little subscription usage, `--no-run`
skips it). `RETAIN_HOURS` (default 24) is how long a settled workspace stays.

Create the OAuth token on a computer logged in with the subscription:
`claude setup-token`, then store it as `CLAUDE_CODE_OAUTH_TOKEN` in the 1Password
`SamDesk` vault (see `docs/robots/board/20261217T130000Z-553-claude-image-secrets.md`).

## Tests

`tests/test_agent_host.py` runs the real runner with a fake `claude` shell script and a
local bare repository, as root with the real slot users (it skips otherwise; CI runs it
under `sudo`). It covers the run, cancel of a `setsid` escapee, the timeout, a restarted
runner, a planted symlink, a hostile `.git/config`, bounded output, all slots busy, and
fail-closed networking. `tests/test_docker_stack.py` checks the compose file: no shared
network with canvas or server, only the two secrets, `agent-work` not mounted in the
canvas.
