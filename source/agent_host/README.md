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
| The CLI bills the API | the child environment is exactly `CLAUDE_CODE_OAUTH_TOKEN`, `GH_TOKEN` (the value of `AGENT_GH_TOKEN`), `HOME`, `PATH`, `GIT_TERMINAL_PROMPT=0`, `TMPDIR`; `ANTHROPIC_API_KEY` is not even in the container's secrets |
| The agent prints its tokens (`env`, `gh auth status -t`, `/proc/self/environ`) | it holds both in its environment, so the runner **redacts** before it writes: the exact values, their base64 (all three alignments, URL-safe too) and URL-encoded forms, and anything shaped like a GitHub or Anthropic credential (`redact.py`), in every `events.jsonl` line, in `stderr.log` (line-based; for a stream with no newline the tail, at least twice the longest secret encoding and never under 600 bytes, is held back unredacted and redacted together with the next read, and the cut is moved left of any secret it would split) and in the `result` text kept in `state.json`. A token written with JSON `\uXXXX` escapes would decode to the real token downstream, so a line that contains `\u` is decoded, every string in it redacted, and the clean line is what gets written. The canvas redacts again on its side, on the decoded strings too |
| The agent writes lines into the CLI's stdout itself (`> /proc/<claude pid>/fd/1`) | stdout is agent output, never trusted: lines are capped at 256 KiB, the file at 64 MiB (a `result` line counts too), nesting is bounded **before** `json.loads` (a line of 200,000 `[` is skipped and counted in `events_skipped`, and a pump never dies on a bad line), only the **first** `result` event is kept, and its text is stripped of control characters. The verdict never comes from it: a forged line can change a label, nothing else |
| The agent's own GitHub token is too strong | agent-host has its own secret `AGENT_GH_TOKEN`, not the canvas's `GH_TOKEN`: create a **fine-grained** personal access token limited to the target repositories with Contents and Pull requests read and write, and nothing else (no Workflows, no Administration), store it in the 1Password `SamDesk` vault as `AGENT_GH_TOKEN` (field `credential`). Without it every job is refused with `AGENT_GH_TOKEN is not set`. The canvas keeps `GH_TOKEN` for its own lookups |
| Slot users share `/tmp`, `/dev/shm` | each run gets `TMPDIR` inside its own home (0700); `/tmp` and `/var/tmp` are tmpfs of the container; and the runner deletes a slot user's files in `/tmp`, `/var/tmp`, `/dev/shm` (as that user) before and after each run |
| The next run on a slot user reads an earlier run's files | when a run settles (nothing of the slot alive) its workspace and home are given to root with mode 0700 through an `O_NOFOLLOW` fd, so no slot user can enter them, the owner's uid included; they stay for `RETAIN_HOURS` for debugging. Cleanup hands one back to its slot user just before purging it **as that user** (symlink-safe), and only while that slot has no run (the loop that starts runs is the one that cleans). Every slot process runs with `umask 077`, so a file it leaves in `/tmp` is not readable by another slot |
| `doctor` races a job | `doctor` reserves its slot with a file the runner honours (`agent-control/reserved/<n>`, created `O_EXCL`, ignored when older than 10 minutes), checks the slot again after reserving, and only then runs; it uses the same six-name environment, `TMPDIR`, `umask` and `prlimit` as a job and redacts what it prints |
| A slot is dirty | a process that survives SIGKILL before a run takes that **slot out of service** (the run is a `startup_error`, the heartbeat shows `unhealthy`), and with every slot out the runner refuses jobs until it restarts |
| One slot starves the others | `RLIMIT_NPROC` 768 per slot user (`prlimit`): 4 x 768 = 3072, leaving about 1000 of the container's `pids_limit` (4096) for the runner and its threads. `RLIMIT_NPROC` counts processes of a **uid across the host**, not of the container (the slot uids 1101..1104 are container-local only in practice, because no user-namespace remap is configured: another process of uid 1101 on the host counts too). Without `prlimit` the runner refuses to run a job (`startup_error`) and says so in `info.json` (`prlimit: false`). There is no memory cap per slot: Node reserves a large address space, so `RLIMIT_AS` would break the CLI |
| IPv6 bypasses the filter | `agent-net` has `enable_ipv6: false`, and the runner fails closed: a routable IPv6 address with no usable `ip6tables` means no jobs |
| A fork bomb / flood | `pids_limit: 4096`; stdout is read through a pipe, lines capped at 256 KiB, the file at 64 MiB, stderr at 256 KiB |
| The token in a git config | the home `.gitconfig` has only identity and `helper = !gh auth git-credential`; `gh` reads `GH_TOKEN` from the environment |

Capabilities: `cap_drop: ALL`, then `CHOWN DAC_OVERRIDE FOWNER KILL SETGID SETUID
NET_ADMIN` (own and chown the workspaces, become the slot users, kill their processes,
edit the egress filter). `no-new-privileges`, no published ports, no
`host.docker.internal`.

What it does **not** do: it is one network namespace and one `/tmp`, so slot users share
`/tmp` and the loopback with each other (each run is killed before the next starts in the
same slot, but two parallel slots see each other's loopback listeners). The agent can
use the internet, GitHub through `AGENT_GH_TOKEN`, and the subscription. It is not a sandbox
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
skips it; skipped when the egress filter is not installed). It only uses a slot that is idle (no run
record, no process) and refuses when there is none. `RETAIN_HOURS` (default 24) is how long a settled workspace stays.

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
