# Cursor Cloud Factory

Sends Cursor cloud agents to work on a repo and open a pull request. One order
in, a GitHub PR out via Cursor `auto_create_pr`. CursorCloudFactory does **not**
publish success `CLOUDFINISHED`; it stops the agent on the first PR URL so a
later commit cannot open a second PR. The order is reported finished only after
the agent is confirmed stopped (below). A fix ordered onto a branch that already
has a pull request is the exception: that URL is already there, so the run
stays up until Cursor reports finished, and finished is a handoff onto the
existing pull even when no new URL appears. `CLOUDFINISHED` is failures and
operator cancel only.

## Halves

| Half | What it does |
|------|--------------|
| Model (`cloud_factory_model.py`, on `samdesk_contracts.runner.factory`) | Reads the registry into queued orders, running agents, and a complete column for finished, failed, and cancelled orders; serves the actions (abort, remove, dismiss, the lists). Runs in the headless graph runner. Declares the BE, so a runner keeps it running |
| View (`cloud_factory_frontend/app.py`) | Draws the model's state. `MAX_DEPTH` reserves that many rows in each well; further orders scroll |
| BE (`CloudFactoryManager/`) | Subscribe to `WORK:<input_id>`, load the `WORK:<order_id>` hash, launch cloud agents, follow them until a PR URL (until Cursor finishes, for a fix on an existing branch), cancel the VM, link the pull to its issue; `CLOUDFINISHED` only on failure / cancel |

All follow-up (the issue link, the completion) is the BE's; the model and the
view only read what it records and write a cancel or an abort. A graph in the
running set keeps its BE whatever the canvas shows (`source/contracts/redis/runner.md`,
"Factories"). The view sends abort and remove requests to the runner.

The column labels turn red when Redis cannot be reached. A read that fails
after the ping does the same and leaves those rows on the board.

## How a cloud agent works

- Cursor clones the repo **onto its own VM** and pushes a branch itself, so the
  input is a URL. There is no local sandbox or sidecar to manage.
- The agent sees **the pushed remote, not your working tree**. Uncommitted work is
  invisible to it.
- The repo must exist on GitHub with Cursor's GitHub app connected.
- Run ids are durable and prefixed `bc-`, so a restarted BE reattaches by id
  instead of losing track of a running agent. It reattaches with
  `list_runs(agent_id, runtime="cloud")`, because status and PR live on the
  **run**: `agents.get` answers with an `SDKAgentInfo` whose `status` is `None`
  for a cloud agent and which carries no PR, so polling it reports `running`
  forever. `get_run` is no help either — it answers `Run <id> not found` for
  cloud runs. The PR is at `run.git.branches[*].pr_url`.
- Stopping the agent is `client.cancel_run(run_id, agent_id=...)` for each live
  run, or `AsyncRun.cancel()` when the client has no `cancel_run`. `AsyncAgent` has
  no `cancel`. `close()` sends `CloseAgent` and only drops the local handle,
  so the VM keeps working and spending. Reject, abort, the first-PR handoff,
  and a failed run call that stop. A send that fails after `create` uses the
  same stop and does not call `close()`.

Task Stage writes a `WORK:<order_id>` hash and publishes that key on this node's input. The hash carries who, what, when, where, and why; `model` is who. An `anthropic:<id>` model (Model node provider filter) is refused with a startup fault, never sent to Cursor. This node does not take a GitHub URL
or issue text of its own. The FE **abort** on the queued column writes `CLOUDFINISHED` with
`cancelled` (no `agent_id` if nothing has launched yet); the BE then skips that
order instead of starting a VM. **abort** on the running column stops the live
agent and files the order as failed (`error`) on the complete column. The
complete column lists orders that finished, failed, or were cancelled. Selecting a ticket and pressing **dismiss** removes it from that
column only. Dismiss does not write `CLOUDFINISHED`. The settlement hash stays,
so a new front-end instance shows the order again.

The launch path talks to the SDK through ``AsyncClient.launch_bridge`` (the
sync ``Agent.create`` path ``select()``s a pipe and raises ``WinError 10038``
on Windows):

```python
agent = await client.agents.create(
    model=model, api_key=key,
    cloud=CloudAgentOptions(
        repos=[{"url": url, "startingRef": ref}],
        auto_create_pr=True, skip_reviewer_request=True,
    ),
)
```

An empty `ref` is resolved at launch. CursorCloudFactory asks Cursor which repos
this account can see, then lists remote heads and clones from the first of
`dev`, `agents`, `master`, and `main` that exists, in that order. The
connection check is logged first (`Cursor lists …`); the branch choice is
logged after (`Selected base branch <name> for <url>`). A repo Cursor cannot
see fails here as a GitHub-app problem, not as "Could not list branches". If
none of those branches exist, launch fails with a startup error that names the
candidates — it does not assume `dev`. An order that already carries a `ref`
(a conflict fix on the PR branch, for example) uses that ref and does not probe.

## Wire

| Where | Key | Carries |
|-------|-----|---------|
| db 0 hash | `WORK:<order_id>` | `order_id`, `repo_url`, `ref`, `title`, `instructions`, `model`, `who`, `what`, `when`, `where`, `why`, `auto_pr`, `pictures`, `issue`, `graph`, `created` (epoch seconds; the board sorts by it) |
| db 0 pub/sub | `WORK:<input_id>` | the Redis key of that hash. A publish is what starts work; a leftover hash does not |
| db 0 list | `CLOUDQUEUE:<input_id>` | order ids the BE holds in memory (waiting out a retryable launch failure), oldest first |
| db 0 stream | `CLOUDFINISHED` | `agent_id`, `order_id`, `status`, `pr_url` |
| db 0 hash | `CLOUDRUN:<agent_id>` | `order_id`, `repo_url`, `title`, `status`, `pr_url`, `run_id`, `issue`, `repo`, `ref` |

A recovered order keeps its attempt count and retry time (`CLOUDQUEUEMETA:<input_id>`).
Before it asks Cursor to create an agent the BE writes `CLOUDLAUNCHING:<order_id>`;
if a crash leaves that mark with no `CLOUDRUN`, the order is settled as `error`
(`launch-unknown`) and never launched again, because an agent may be running.
An unsettled order on no line, with no run, older than 90 s shows as `undelivered`
and can be removed. Settled rows keep the issue and repo so the claim outlives
the `WORK` hash, and a start-up sweep gives older settled hashes their TTL.
After a restart the BE recovers the orders listed in `CLOUDQUEUE:<input_id>`, and
only those that have no `CLOUDRUN` and no `CLOUDSETTLED`, so an order that was
launched, aborted, rejected or finished is never launched a second time. It does
not scan `WORK:*`. Settling an order puts a 30 day TTL on its `WORK` hash
(`SETTLED_WORK_TTL_SEC`); an unsettled hash never expires. The board lists every
unsettled order and the 12 newest settled ones. Its model emits a snapshot only
when the board changed, not on every 1.5 s poll.

`WORK` is defined once in `samdesk_contracts.wire.work`. `CLOUDFINISHED` and
`CLOUDRUN` are defined once in `samdesk_contracts.wire.cloud`, on the shared
status vocabulary in `samdesk_contracts.wire.factory`. Both halves import those
modules.

The registry on Redis is the source of truth, not anything held in memory. Orders
launch in under a second; the runs they start take minutes and outlive any process
here, so `CLOUDRUN:<agent_id>` is written when Cursor mints the id, before the
prompt is accepted (`queued`), and updated to `running` once the run id exists.
The first PR URL cancels the VM and deletes that hash. Handoff is recorded on
`CLOUDSETTLED:<order_id>` (`finished` plus the PR URL) and does not XADD.
An order whose `ref` is not `dev`, `agents`, `master`, or `main` is a fix on an
existing branch: the URL is stored on that hash only once Cursor reports
finished, and a missing URL is filled from the order's issue number.
An order that carries `fixes_pr` (Merge Resolver sets it to
the pull's number) is that kind of fix whatever its `ref` is called, so a pull
whose head is `dev` or `main` does not open a second pull request or write
`Closes #N`. Without the field the `ref` rule above still applies. The number is
copied onto the `CLOUDRUN` hash.
`CLOUDFINISHED` fires for `startup_error`, `error`, and operator `cancel` only —
never `status=finished` — and is capped with `MAXLEN ~`. The same outcome is
also stored on `CLOUDSETTLED`, which is what a later poll trusts after the
stream has trimmed.

## Finished means the agent is stopped

When the factory reports an order `finished`, its cloud agent is stopped and
nothing from it reaches GitHub afterwards. cursor-sdk 1.5.5 has no call that
ends an agent, only `cancel_run` on one run, and an agent can hold several runs
(for example a new one that Cursor starts to act on a CI failure). So:

- The first PR URL does not report anything. The back-end marks the live hash
  (`cancel_pending`, `settle=handoff`) and stops the agent: `runtime.cancel`
  lists **every** run of the agent, cancels each live one, and lists again until
  none is live (up to `CANCEL_VERIFY_CHECKS` checks, `CANCEL_VERIFY_SEC` apart).
  Only then does the manager link the pull to its issue (`Closes #N`), write
  `CLOUDSETTLED` `finished` with the URL and drop the hash.
- While that is in progress, and while a failed stop is being retried, the order
  stays in the **running** column with the status `PR open · stopping agent`.
  It is not under completed.
- After the handoff the factory keeps watching the agent for
  `WATCH_AFTER_HANDOFF_SEC` (30 minutes, in `manager.py`: a CI cycle is minutes,
  so one cycle plus slack). Every `WATCH_CHECK_SEC` (30 s) it lists the agent's
  runs and cancels any new live one. Each is logged as a warning and counted
  (`relapses` on `CLOUDRUNWATCH:<agent_id>`), and the window restarts, so an
  agent that will not stay stopped keeps being watched. A restart of the
  back-end resumes the watch from Redis. The board shows it: while the watch
  key has `relapses` above 0, the order's completed row reads
  `finished · N late run(s) cancelled` (it stays under completed).
- Logs. Every stop and every watch check writes one line to
  `CursorCloudFactory.runtime`: `Cloud agent <id> runs at stop|verify N|...:
  <run>=<status>, ...`. A cancel that never landed (`could not stop agent ...`,
  `cancel_pending` on the hash), a cancel aimed at a run that had already ended
  (`already <status>; cancel is not applicable` beside the run list), and a run
  Cursor started later (`started run(s) ... after its order was reported
  finished`) can be told apart from those lines.
- A fix on an existing branch follows the same stop-then-record order.

## A cancel that fails is retried

Every stop of a VM (the first-PR handoff, a failed run, a finished fix) goes
through one path. If `cancel` raises, the run may still be running and billing,
so its `CLOUDRUN` hash is kept and marked `cancel_pending` (with what to do
once it lands). The outcome is already recorded, so each later poll only
retries the cancel, without asking Cursor about the run again, and then drops
the hash or records the fix. For a handoff nothing is published, written to
`CLOUDSETTLED`, or linked to the issue until the cancel lands, and never twice. A run Cursor has
already finished, failed, or cancelled is not still billing: `cancel_run`
answers `[run_not_cancellable]` and `AsyncRun.cancel` refuses a terminal
status. That stop counts as done, the live hash is dropped, and the order
leaves the running column.

## SDK calls time out

The manager has one thread, so one SDK call that never answers would stop every
order and every poll behind it. Each call has 120 s (`SDK_CALL_TIMEOUT_SEC`);
a launch gets one limit per step (bridge, create, send, clean-up) and a wider
backstop over all of them. A timeout cancels the call and raises
`AgentStartupError` while launching and `AgentRunError` while polling or
cancelling, which the paths above already handle. The bridge is started once
however many callers ask for it at the same moment.

## The two failure modes, kept apart

`AgentStartupError` means the run never started — auth, config, rate limit — and
reports as `startup_error` with no `agent_id`, because none exists. A run that
started and failed reports as `error` with its id, and the transcript is what to
look at. Only the first is retried, and only when Cursor says it is retryable:
`retry_after` is honored, and after three attempts the order is reported rather
than retried forever. A blind retry of a launch that actually succeeded would open
a second pull request.

## Requirements

- `CURSOR_API_KEY` and `GH_TOKEN` (declared in `secrets.yaml`; the BE sees no other secret), and a GitHub repo with Cursor's GitHub app connected
- `cursor-sdk` from the repo `requirements.txt` (the node itself is discovered from its manifest, not installed)

`python -m CloudFactoryManager models` lists the models the account can use — the
fastest way to check the key works. `python -m CloudFactoryManager runs` prints the
registry, which is what the FE renders.

A launch that fails with `[validation_error] Image 1: Image URL returned status 404`
is a private-repo screenshot. Issue bodies store those at
`github.com/user-attachments/assets/…`, and that URL 404s unless the request
is a logged-in browser — Cursor's fetcher is not, and neither is a token sent
at that same URL. CursorCloudFactory loads the issue HTML
(`application/vnd.github.html+json`), downloads the short-lived signed
`private-user-images` URL, and sends the bytes inline. If that download fails
the picture is left off the prompt and the order still starts.

A launch that fails with `[validation_error] Failed to verify existence of branch
'<ref>'` is almost never about the ref. Cursor says the same thing for every
branch, including the repository's real default, when the repo is not connected
to the account behind `CURSOR_API_KEY`. CursorCloudFactory asks
`client.list_repositories()` / `client.repositories.list()` *before*
`agents.create`, so that case is logged as a GitHub-app problem and never
starts a VM. An empty list means the app is not connected at all; a list that
omits this repo means this repo is not on the account. The same hint is
appended if Cursor still returns the branch-verification error.

## Session transcript

While a run is `running` and has no `pr_url`, short lines are written to the
process logger `CursorCloudFactory.runtime`. Supervisor already stores that
process's stdout in `metrics/{session}/CursorCloudFactory.md`. CursorRemoteFactory uses the
same follow task with logger `CursorRemoteFactory.runtime` (startup is
`CursorRemoteFactory.manager`), and its lines land in `CursorRemoteFactory.md` under those
names. A line is a short
agent-id suffix, a kind (`status`, `usage`, `cost`, or a follow event such
as `replay` or a stream error), and text. Agent dialogue — assistant text,
thinking, and tool calls — is not logged; it goes only to the run's trace
(see Traces below). Token totals are log lines only — they are not written
to the node or to `CLOUDRUN`.

`launch` returns as soon as the `bc-` id exists. The Send stream is followed
on the SDK loop and does not block the manager thread. `run.events()` is
that stream plus the resume offset; `run.stream()` drops the offset and is
used only when `events()` is absent.

Checked against installed `cursor-sdk` 1.0.32:

- `AsyncClient.launch_bridge` does **not** accept `stream_timeout`.
  `client_timeout=None` would disable unary calls as well as streams, and
  `with_options(stream_timeout=None)` drops ownership of the bridge
  subprocess. The path that works is to set the owning client's
  `_transport.stream_timeout = None` after launch. `None` is the SDK's
  "no timeout" value, so Send and ObserveRun are not cut at 600 seconds.
  Unary calls keep their default.
- A stream that ends or errors while `CLOUDRUN` is still `running` with no
  `pr_url` resumes with `run.observe(after_offset=...)` (`ObserveRun`) from
  the last offset that task saw. The cursor stays in the task. Before every
  ObserveRun the task calls `list_runs(agent_id, runtime="cloud")`. That is
  what puts the cloud run in the bridge registry. ObserveRun on an empty
  registry calls `Agent.getRun` without `runtime: "cloud"`, and the local
  store answers `Run <id> not found`. `get_run` is still not used.
- If ObserveRun still fails with `Run <id> not found` or
  `not_found: Unknown run`, the task polls `run.conversation()`. It appends
  new turns, and new steps on the turn already in progress — one cloud run
  is often a single turn that keeps growing. That path logs
  `conversation a few seconds behind` and prefixes later lines with
  `conversation`. In cursor-sdk 1.0.32 a cloud `Run.conversation()` waits
  until the stream ends, and `agent.list_messages()` raises unimplemented
  for cloud agents, so this poll is only the fallback when ObserveRun still
  reports the run missing. Live lines after a restart come from ObserveRun
  once `list_runs` has registered the run.
- A backend restart has no Send stream. The manager starts the same follow
  for each `CLOUDRUN` that is still `running`, has a `run_id`, and has no
  `pr_url`. The first step is `list_runs(runtime="cloud")`, then ObserveRun.
  The first block is marked `replay` because starting ObserveRun with no
  cursor can reprint earlier turns once.
- On handoff or error, one `agent.get_usage()` call logs `raw_cost_cents`
  and `charged_cents` when the RPC returns them. Cost is eventually
  consistent: a miss is a `cost` line with no figures, not a failed run.
  A stream error does not rewrite `CLOUDRUN` and does not emit
  `CLOUDFINISHED`.

## Traces

Every launched agent also gets a trace. Traces are always on and do not
replace the session lines above. Records and the session lines go to Redis
db 1 (`AGENTTRACE`, `AGENTLOG`; see `contracts/redis/README.md`), and
the Engine's trace-sync thread files them:

```text
metrics/Traces/<graph>/issue-<n>/<agent_id>.jsonl
metrics/Traces/<graph>/issue-<n>/<agent_id>.log
```

With Redis unreachable the BE appends records to the `.jsonl` itself.

`<graph>` is the stem of the graph file that dispatched the order (the WORK
`graph` field). It is `no-graph` when the order has none. `<n>` is the
GitHub issue number, or the folder is `no-issue`. To find one run for one
issue on one graph, list that folder. The `bc-` id in the file name is the id
on `CLOUDRUN` and in the session log's `Cloud agent <id> trace <path>` line.

Each line is a JSON object with `ts`, `kind`, and `agent_id`:

| `kind` | Carries |
|--------|---------|
| `run` | first line: `run_id`, `graph`, `issue`, `order_id`, `repo_url`, `title`, `model`, `prompt`, `pictures` (count) |
| `thinking` | `text` — one whole reasoning block; stream fragments are joined; `thinking_duration_ms` when Cursor sends it |
| `assistant` | `text` — one whole assistant block, joined the same way |
| `tool_call` | stream: `call_id`, `name`, `status`, `args`, `result`, `truncated`, one line per status change. Conversation step: `call` (the step body as Cursor sent it) |
| `status`, `usage`, `task`, `system`, `user`, `request` | the SDK message fields |
| `reattach`, `replay`, `conversation_fallback`, `stream_error`, `cost` | follow events that match the session log lines |

Lines read through the `conversation()` fallback carry `"source": "conversation"`.
A restarted BE finds the launch's file by agent id and appends to it. A
`replay` line means the lines after it may repeat earlier ones. A run launched
before traces existed is filed under `no-graph/no-issue`.

Tool I/O is whatever Cursor sends. `result` is empty while a call is still
`running`, and `truncated` marks the fields Cursor shortened. Events that
carry only an `interaction_update` (token and shell-output deltas) are
skipped by the follow, so they are not traced; the finished messages they
build up to are. Nothing rotates or prunes `metrics/Traces/` yet.

## Testing

`FakeCloudFactory` returns `bc-` ids and a canned PR URL, so
`tests/test_cloudfactory_flow.py` exercises the real WORK subscription, the real
registry and the real canvas without a VM or a pull request. The completing poll
returns `running` plus that URL — not SamDesk `finished`. The cut for the launch
options themselves is one level higher — `cloud_launch_options` / `CloudAgentOptions.to_json()`
— because a bare URL in `repos` never reaches the network.
