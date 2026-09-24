# CloudFactory

Sends Cursor cloud agents to work on a repo and open a pull request. One order
in, a GitHub PR out via Cursor `auto_create_pr`. CloudFactory does **not**
publish success `CLOUDFINISHED`; it cancels the VM on the first PR URL so a
later commit cannot open a second PR. `CLOUDFINISHED` is failures and operator
cancel only.

## Halves

| Half | What it does |
|------|--------------|
| FE (`cloud_factory_frontend/app.py`) | Queued orders, each with its own status lamp, running agents, abort |
| BE (`CloudFactoryManager/`) | Consume `CLOUDORDER`, launch cloud agents, follow them until a PR URL, cancel the VM; `CLOUDFINISHED` only on failure / cancel |

The column labels turn amber when Redis cannot be reached. A read that fails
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

WorkDispatcher publishes `CLOUDORDER`. This node does not take a GitHub URL
or issue text of its own. The FE **abort** on the queued column writes `CLOUDFINISHED` with
`cancelled` (no `agent_id` if nothing has launched yet); the BE then skips that
order instead of starting a VM. **abort** on the running column cancels the live
agent.

The launch path talks to the SDK through ``AsyncClient.launch_bridge`` (the
sync ``Agent.create`` path ``select()``s a pipe and raises ``WinError 10038``
on Windows):

```python
agent = await client.agents.create(
    model=model, api_key=key,
    cloud=CloudAgentOptions(
        repos=[{"url": url, "startingRef": ref or "dev"}],
        auto_create_pr=True, skip_reviewer_request=True,
    ),
)
```

Empty `ref` is `dev` at launch — MegaDesk's working branch. Repos only need this branch.

## Wire

| Where | Key | Carries |
|-------|-----|---------|
| db 0 stream | `CLOUDORDER` | `order_id`, `repo_url`, `ref`, `title`, `instructions`, `model`, `auto_pr`, `pictures`, `issue` |
| db 0 stream | `CLOUDFINISHED` | `agent_id`, `order_id`, `status`, `pr_url` |
| db 1 hash | `CLOUDRUN:<agent_id>` | `order_id`, `repo_url`, `title`, `status`, `pr_url`, `run_id` |

All defined once in `megadesk_contracts.wire.cloud`, on the shared status
vocabulary in `megadesk_contracts.wire.factory`, and imported by both halves.

The registry on db 1 is the source of truth, not anything held in memory. Orders
launch in under a second; the runs they start take minutes and outlive any process
here, so `CLOUDRUN:<agent_id>` is written **before** the order is acked. The first
PR URL is stored on that hash (`status` stays `running`) and the VM is cancelled;
that is the handoff. `CLOUDFINISHED` fires for `startup_error`, `error`, and
operator `cancel` only — never `status=finished`.

## The two failure modes, kept apart

`AgentStartupError` means the run never started — auth, config, rate limit — and
reports as `startup_error` with no `agent_id`, because none exists. A run that
started and failed reports as `error` with its id, and the transcript is what to
look at. Only the first is retried, and only when Cursor says it is retryable:
`retry_after` is honored, and after three attempts the order is reported rather
than retried forever. A blind retry of a launch that actually succeeded would open
a second pull request.

## Requirements

- `CURSOR_API_KEY`, and a GitHub repo with Cursor's GitHub app connected
- `cursor-sdk` from the repo `requirements.txt` (the node itself is discovered from its manifest, not installed)

`python -m CloudFactoryManager models` lists the models the account can use — the
fastest way to check the key works. `python -m CloudFactoryManager runs` prints the
registry, which is what the FE renders.

A launch that fails with `[validation_error] Image 1: Image URL returned status 404`
is a private-repo screenshot. Issue bodies store those at
`github.com/user-attachments/assets/…`, and that URL 404s unless the request
is a logged-in browser — Cursor's fetcher is not, and neither is a token sent
at that same URL. CloudFactory loads the issue HTML
(`application/vnd.github.html+json`), downloads the short-lived signed
`private-user-images` URL, and sends the bytes inline. If that download fails
the picture is left off the prompt and the order still starts.

A launch that fails with `[validation_error] Failed to verify existence of branch
'<ref>'` is almost never about the ref. Cursor says the same thing for every
branch, including the repository's real default, when the repo is not connected
to the account behind `CURSOR_API_KEY`. CloudFactory asks
`client.list_repositories()` / `client.repositories.list()` *before*
`agents.create`, so that case is logged as a GitHub-app problem and never
starts a VM. An empty list means the app is not connected at all; a list that
omits this repo means this repo is not on the account. The same hint is
appended if Cursor still returns the branch-verification error.

## Testing

`FakeCloudFactory` returns `bc-` ids and a canned PR URL, so
`tests/test_cloudfactory_flow.py` exercises the real consumer group, the real
registry and the real canvas without a VM or a pull request. The completing poll
returns `running` plus that URL — not MegaDesk `finished`. The cut for the launch
options themselves is one level higher — `cloud_launch_options` / `CloudAgentOptions.to_json()`
— because a bare URL in `repos` never reaches the network.
