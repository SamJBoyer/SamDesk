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


we're doing a re-arrangment. the only things at the room folder should be files that start with a dot (.gitignore, .vscode, etc.) and the folders source, tests, tools, graphs, metrics, and docs. we're implementhing this method of organization: 


docs: stores documentation about what the project is, what the project does, and the status of the project. all documentation belongs in here 

source: the code for the project. if the everything else besides the source folder was deleted, the project should still be mostly runnable with some quick installation work. source is the heart of the project 

tests: contains all the testing code for source. if tests were deleted, ti shouldn't effect the project's ability to run. 

tools: scripts and stuff that helps agents/users work inside the project. if tools were deleted it shouldn't affect the project's runnability 

metrics: observibility metrics like logs, performance tracking ,etc. 


-------------






SamDesk is written in 3 parts: 

SamDesk-Canvas is a python gui that contains the infinite canvas that nodes are placed onto. An instance of a canvas is called a “graph”. SamDesk-Canvas is a unified front-end to orchestrate anything. 


SamDesk-Supervisor is a python back-end manager that controls the lifecycles of each node’s backend. This allows node’s to have asynchronous backends that don’t lag the entire Canvas. It also stops you from losing all your work if you fat finger the close button or switch graphs. Also in-control of logs via pipes from node's procs. 

Design principles: 



What is a node: 


A node is basically just a script. Almost anything can be a node, as long as it has these characteristics: 
Have a pyproject wrapper that contains SAMDESK metadata. This is how the Canvas discovers available nodes.
Have get_fe_spec(), get_be_spec(). Methods that are called by the Canvas or Supervisor to get setup/teardown instructions. 


Implementation of what the methods due is left to node-based implementation. 


