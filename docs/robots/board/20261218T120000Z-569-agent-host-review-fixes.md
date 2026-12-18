# agent-host: security review fixes

## Issue

#569, PR #570 (`claude/569-agent-host`). A second, independent security review said "merge after fixes". This card is what changed and how it was checked. The first card (`20261217T150000Z-569-agent-host.md`) describes the design.

## Blockers

- **B1, tokens in the control volume.** The agent holds both tokens in its environment, so `env`, `gh auth status -t` or `/proc/self/environ` put them in the CLI's stdout and stderr, which the runner copied raw. `redact.py`: the exact values, their URL-encoded forms, their base64 forms (standard and URL-safe, all three alignments) and anything shaped like a GitHub or Anthropic credential are replaced by `[redacted]` in every `events.jsonl` line, in `stderr.log` (now line-based with a 600-byte carry, so a token cut by a read boundary is caught), in the `result` text and the `detail` in `state.json`. Test: a fake `claude` prints its environment in all those forms, on stdout and on stderr across the 64 KiB boundary, in the result text, and the whole control volume is searched for each form.
- **B2, forged and hostile stdout lines.** The agent shares the CLI's uid and can write into its stdout. A line of 200,000 `[` made `json.loads` raise `RecursionError`, which killed the pump thread. Now: nesting is bounded before parsing (`json_depth_exceeds`, string-aware), every line is handled under `except Exception` and counted in `events_skipped`, only the **first** `result` is kept, result lines count against the 64 MiB cap, and the result text has control characters stripped. The verdict still comes from GitHub; a forged line can only change a label. Tests: a bomb line then the real result then a forged second one; depth unit tests.

## Should-fix

1. **doctor** uses only an idle slot (no run record, no process) and refuses when there is none; it skips the dry run when the egress filter is not installed.
2. **Slot isolation.** `TMPDIR` is a 0700 directory in the run's home (the child environment is now six names); `/tmp`, `/var/tmp` (tmpfs with `exec`, since Docker's default is `noexec`) and `/dev/shm` are scrubbed of the slot user's files before and after each run, by a helper that runs **as that user**; root's own probes (`info()`) use `agent-control/.root-home` (0700), not `/tmp`.
3. **IPv6.** `enable_ipv6: false` on `agent-net`; the runner fails closed when the container has a routable IPv6 address and `ip6tables` is unusable. Test with a fake `/proc/net/if_inet6`.
4. **Surviving processes and links.** A `kill_uid` that fails before a run takes the slot out of service (`unhealthy` in the heartbeat; with every slot out, jobs are refused). `fs.py` opens every component of a path with `O_NOFOLLOW | O_DIRECTORY` and uses `dir_fd`, `mkdir` and `fchown`/`fchmod` on the opened directory: a link in the middle or at the end of the path is an error and nothing is changed through it. `RLIMIT_NPROC` 1024 per slot user, through `prlimit` (the CLI is started as `prlimit --nproc=1024 -- claude ...`). No memory cap: Node's address space makes `RLIMIT_AS` unusable.
5. **A token of its own for the agent.** New secret `AGENT_GH_TOKEN` (fine-grained, target repositories, Contents and Pull requests read/write, no Workflows or Administration) in agent-host only, mounted from compose and `stack_env.AGENT_HOST_SECRETS`, in `PLATFORM_SECRETS`, documented in `secrets.op.env` and `source/agent_host/README.md`. The child still sees it as `GH_TOKEN` (what `gh` reads). The canvas keeps `GH_TOKEN` for its own lookups. A missing `AGENT_GH_TOKEN` refuses the job (`startup_error`: "AGENT_GH_TOKEN is not set ... fine-grained ..."). Tests: compose, `stack_env`, `test_secret_policy`, `test_ingress`, runner.
6. **CI firewall test** removes its rules in a `finally` (`firewall.remove_egress_filter`) and asserts they are gone.

## Nits

Root picture fetches have a 30 s total budget and a 30 MB total size cap; `_watch` uses a monotonic clock; `prepare()` raises if it cannot lock `/run/secrets`.

## Verified

- `test_agent_host.py`: 30 passed as root with the real slot users in the agent-host image (29 plus the firewall test, which ran and cleaned up with `--cap-add NET_ADMIN`; without it that one is skipped). `test_docker_stack.py`, `test_secret_policy.py`, `test_ingress.py` pass.
- Throwaway containers, network and volumes (`cc569iso*`, removed) with the compose file's options after these changes (caps, tmpfs `/tmp` with `exec`, the two new secrets, a network without IPv6): the runner started and installed the filter, `info.json` showed both secrets, `doctor` passed its checks, and as `agent1` the canvas stand-in's Redis and the host-published port were refused while `api.github.com` and `api.anthropic.com` answered; `/agent-control`, `/run/secrets` and `/agent-work/.home` were denied. (A first run showed Docker's tmpfs default is `noexec`; the compose entry now says `exec`.)

## Not verified

`docker compose up` of the real file; the CI sudo step on GitHub; a real subscription run; memory limits per slot.
