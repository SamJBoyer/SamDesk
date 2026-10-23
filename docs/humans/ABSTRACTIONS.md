# ABSTRACTIONS

The abstractions implemented in this repo. Keep this file accurate so it remains a reliable orientation while the repo changes.

## The interrogative model

Every ticket a factory receives answers five questions. They meet on the work stage, which hands the factory one package.

- **Who** is the model, including parameters such as `effort=xhigh`. The model node reads the list from the Cursor SDK. A search field filters that list; picking one adds it to a depth queue. Clicking a queued row broadcasts that model on the model cable.
- **What** is the git repo. **Why** is the request: what the user wants, and the pictures and other context on the ticket. They travel together on the whatwhy cable. WorkDispatcher and MergeManager already watch that repo on their own git sink, and they publish the repo with the request. The work stage has no git sink of its own. They do not choose a model.
- **Where** is the factory the work stage is cabled to. That factory is the computer the files are edited on, and the package names it.
- **When** is `now`. A wildcard cable can reach the work stage the same way it reaches pulse. The value stays `now`.

The factory reads who as the model it launches, what as the repo, and why as the instructions. Pictures stay on the package with the request.

## Tickets and runs

A **ticket** is a GitHub issue a person wants an agent to do. A **run** is a cloud agent working on one. They live in two different places, and the repo keeps them apart on purpose.

### The `agent-ready` label is intake, and a person owns it

A person applies the label to say "do this." WorkDispatcher lists issues carrying it (the label is configurable, `agent-ready` is the default). Nothing in this repo writes labels. Code does not move a ticket through `dispatched`, `in-progress`, `in-review`, or `agent-failed`; those labels were removed because they copied run state onto GitHub, where it drifted from the truth and failed without an error.

### Where a run stands lives in Redis

The factories keep the record, and it is the only record:

- `WORK:<order_id>`: the order WorkDispatcher published. Carries `issue` and `repo_url`.
- `CLOUDRUN:<agent_id>` (CloudFactory) and `REMOTERUN:<agent_id>` (CloudRemote): a launched run, with `status` and, once it opens one, `pr_url`.
- `CLOUDFINISHED`: a stream with one entry per order that ended in `startup_error`, `error`, or `cancelled`. Success is never written here; success is the pull request.
- `CLOUDQUEUE:<sink_id>`: orders CloudRemote is holding for a free machine.

### A claim is derived, never stored

WorkDispatcher decides whether a ticket is taken by reading that registry (`_issue_claims`). A ticket is **claimed** while it has a live run, a run that has handed off a pull request, a held remote order, or an order the dispatcher itself just sent. A ticket whose newest order **failed** is offered again with a red lamp. A ticket whose newest order was cancelled, or that has no order, is simply offered. There is no state to reset and no sweep, because nothing is written that could go stale.

If Redis cannot be read the board shows an error and lists nothing, rather than guess.

### GitHub is told one thing: `Closes #N`

When a run hands off a pull request, CloudFactory appends `Closes #<issue>` to the pull request body (`link_pr_to_issue`). That is the whole write. `dev` is not the default branch, so GitHub ignores the keyword on its own; `.github/workflows/issue-lifecycle.yml` runs when a pull request into `dev` closes and, if it merged, closes each linked issue as completed with a `Closed in <sha>` comment. A pull request closed without merging changes nothing. The workflow fails (red run) if a linked issue cannot be closed.

Known edge: a ticket whose pull request is closed without merging stays hidden from the board, because its run still holds it. There is no GitHub signal for that case any more.

## Secrets and folder grants

A credential is a name (`GH_TOKEN`, `CURSOR_API_KEY`), never a value in a graph or in git. A node lists the names it reads in `secrets.yaml`. `get_secret(name)` reads a file in `SAMDESK_SECRETS_DIR` first, then the environment. The Supervisor passes a back-end only the names on its `BeSpec.secrets`. Front-ends share the canvas process, so their declarations are enforced by `tests/test_secret_policy.py`.

1Password holds every value; there is no store file. The host reads each secret with `op read op://SamDesk/<NAME>/credential` (`secrets.op.env` can point a name elsewhere). `op` signs in one way: the service account token that `python tools/scripts/secret_store.py set-token` keeps in the OS keychain. There is no environment, `.env`, or desktop-app fallback, and the token is given to `op` alone: never to the canvas environment, a back-end, or the container. Launchers resolve values on the host, and the desktop canvas resolves them the same way at startup, first clearing any copy of those names from its environment. In the container they arrive as files under `/run/secrets`, and `/workspace/.env` is an empty mask. `NGROK_AUTHTOKEN` and `GITHUB_WEBHOOK_SECRET` stay on the host. The ingress reads them there, and compose does not hand them to the canvas.

A folder grant is a short name for a directory on this computer. Graphs and the FOLDER cable carry the name. `resolve_folder` and `connected_folder` turn that name into a path where the code runs, and refuse a path that climbs out of the grant. The policy is `docs/humans/secrets.md`.

## JSON cable

A JSON source publishes one JSON object, the same object on every cable. A JSON sink accepts only a JSON source. The sink's text field is a dotted path (`body.action`, `body.pull_request.title`, `body.pull_request.merged`). When a payload arrives, the sink receives the value at that path and the value keeps its JSON type: string, number, boolean, object, or array. A blank path does nothing. A missing path does nothing, and the sink does not invent a value. A step that lands on an array or object is that array or object. The path does not index into a list. The source does not trim the object per sink. What the sink does with the value is that node's job.

## Git Webhook

Git Webhook is the starting node for a signed `pull_request` delivery. The host ingress checks `X-Hub-Signature-256` and writes the whole packet — `event`, the delivery id, and the GitHub body — to `metrics/ingress/pull-requests.jsonl`. Ping is not written. A failed signature is not written. The node reads that file. It does not open a socket, does not hold `NGROK_AUTHTOKEN` or `GITHUB_WEBHOOK_SECRET`, and does not check the signature.

The face shows the latest packet in short form: action, number, title, and whether it merged. `merge_commit_sha` is not that flag. A read returns recent packets, newest first, each one whole. On each packet that arrives while the node is watching, it publishes `{event, delivery, body}` on its JSON source. `event` is the header value. `body` is the GitHub object itself, including `action`, `number`, and the whole `pull_request`, `repository`, and `sender` objects. The node does not publish `WORK` and does not emit a pulse.
