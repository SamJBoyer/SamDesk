## The interrogative model (5is)

The apporpiarte level of context/information for a coding agent in SamDesk can be answered by these 5 itnerrogatives: who, what, when, where why. This is known shorthand as the 5is "five - 'i's"

- **Who** is the model, including parameters such as `effort=xhigh`.
- **What** is the git repo. 
- **Where** are the files being changed? Which computer is implementing the work? 
- **When** should the agent start? 
- **Why** is the request: what does the user wants? Include pictures for context. 

These input fields can be supplied by multiple combinations of nodes. 

## Tickets

A **ticket** is a GitHub issue. Tickets are often used to describe the **what** interrogative. 

--> add how images are handled, how tickets are pushed to github and pulled from github 

## Runs 

A single agent run is structured around github version control and generally consisters of this pattern: 

    a ticket on github is marked as ready --> user combines 5is on SamDesk --> 5is is sent to a factory node for implementation --> --> factory node sends request to computer and monitors trace --> a PR is opened in github

This run cycle isn't strict, and different stages can target different sources of information, work/tickets can be marked in diverse ways. Despite this, the pattern of starting with a ticket in github and ending with a PR in github is generally true, regardless of smaller deviations. 

A factory node is a special node that manages the connection between the agent doing work until that agent pushes to github. 


The factories keep the run in Redis:

- `WORK:<order_id>`: one order. WorkDispatcher and MergeManager publish a whatwhy contract: the repo, the ticket number (`issue`), the request, and its pictures. The work stage writes the five fields on that same hash and publishes it to the factory. Who is the model. What is the repo. Why is the request. Where is the factory, the computer editing the files. When is when the agent should start; the stage writes `now`. A publish on `WORK:<sink_id>` is what starts the factory. A leftover hash does not.
- `CLOUDRUN:<agent_id>` (CloudFactory) and `REMOTERUN:<agent_id>` (CloudRemote): a launched run, with `status` and, once it opens one, `pr_url`.
- `CLOUDSETTLED:<order_id>`: the outcome that lasts. A handoff is `finished` and the pull request URL. A failure or a cancel is stored here too. This is the row a later read trusts.
- `CLOUDFINISHED`: a stream of orders that ended in `startup_error`, `error`, or `cancelled`. Success is never appended. The stream is trimmed.
- `CLOUDQUEUE:<sink_id>`: orders CloudRemote is holding for a free machine.

### A claim is derived, never stored

WorkDispatcher decides whether a ticket is taken by reading that registry (`_issue_claims`). A ticket is **claimed** while it has a live run, a `CLOUDSETTLED` row that handed off a pull request, a held remote order, or an order the dispatcher itself just sent. A ticket whose newest order **failed** is offered again with a red lamp. A ticket whose newest order was cancelled, or that has no order, is simply offered. There is no claim flag to reset and no sweep.

If Redis cannot be read the board shows an error and lists nothing, rather than guess.

### GitHub is told one thing: `Closes #N`

When a run hands off a pull request, CloudFactory appends `Closes #<issue>` to the pull request body (`link_pr_to_issue`). That is the whole write. `dev` is not the default branch, so GitHub ignores the keyword on its own; `.github/workflows/issue-lifecycle.yml` runs when a pull request into `dev` closes and, if it merged, closes each linked issue as completed with a `Closed in <sha>` comment. A pull request closed without merging changes nothing. The workflow fails (red run) if a linked issue cannot be closed.

Known edge: a ticket whose pull request is closed without merging stays hidden from the board. Its `CLOUDSETTLED` row still records the handoff, and nothing on GitHub clears that row.

## Secrets and folder grants

A credential is a name (`GH_TOKEN`, `CURSOR_API_KEY`), never a value in a graph or in git. A node lists the names it reads in `secrets.yaml`. `get_secret(name)` reads a file in `SAMDESK_SECRETS_DIR` first, then the environment. The Supervisor passes a back-end only the names on its `BeSpec.secrets`. Front-ends share the canvas process, so their declarations are enforced by `tests/test_secret_policy.py`.

1Password holds every value; there is no store file. The host reads each secret with `op read op://SamDesk/<NAME>/credential` (`secrets.op.env` can point a name elsewhere). `op` signs in one way: the service account token that `python tools/scripts/secret_store.py set-token` keeps in the OS keychain. There is no environment, `.env`, or desktop-app fallback, and the token is given to `op` alone: never to the canvas environment, a back-end, or the container. Launchers resolve values on the host, and the desktop canvas resolves them the same way at startup, first clearing any copy of those names from its environment. In the container they arrive as files under `/run/secrets`, and `/workspace/.env` is an empty mask. `NGROK_AUTHTOKEN` and `GITHUB_WEBHOOK_SECRET` stay on the host. The ingress reads them there, and compose does not hand them to the canvas.

A folder grant is a short name for a directory on this computer. Graphs and the FOLDER cable carry the name. `resolve_folder` and `connected_folder` turn that name into a path where the code runs, and refuse a path that climbs out of the grant. The policy is `docs/humans/secrets.md`.
