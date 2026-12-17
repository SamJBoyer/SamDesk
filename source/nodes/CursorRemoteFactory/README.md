# Cursor Remote Factory

A CursorCloudFactory that runs the agent on a machine you already have connected,
instead of a Cursor-hosted VM. Cursor still owns the agent loop and still
opens the pull request. File edits and terminal commands run on the worker
named in the dropdown.

The dropdown lists personal machines from `GET /v0/private-workers?scope=personal`
(`name`, which is `--name` or the hostname). Worker ids are not shown. The
choice is written to `CLOUDTARGET:<member id>` so it takes effect without
restarting the backend. Orders stay queued until a machine is selected.
One agent uses that machine at a time. Later orders stay in the queue, in
the order they arrived, and launch when the running agent finishes, errors,
or is aborted. A launch that is still retrying keeps the front of that line.
Choosing a different idle machine launches the next order there. The line
is remembered across a backend restart: the backend recovers the orders in its
`CLOUDQUEUE:<member id>` list, and only those. It does not scan `WORK:*`, so an
old hash that never reached the queue cannot start a paid agent when a machine
is picked later. (CursorCloudFactory recovers its held orders the same way; the code is shared in `CloudFactoryManager`.) An order sent while this node was not running is refused at its
sender (`WorkUndelivered`) and is not recovered.

## Halves

| Half | What it does |
|------|----------------|
| Model (`cloud_remote_model.py`) | The machine list, the target machine (`MACHINE`, written to `CLOUDTARGET`), queued orders in the BE's `CLOUDQUEUE` order, running agents, and a complete column; the actions. Runs in the headless graph runner. Declares the BE with `MACHINE` |
| View (`cloud_remote_frontend/app.py`) | Remote dropdown, depth, and the three wells, drawn from the model. `MAX_DEPTH` reserves that many rows in each well |
| BE (`CloudRemoteManager/`) | Publish the machine list, launch onto the selected name, follow the run |

The dropdown, abort and remove buttons send actions to the runner. Its model writes the machine selection to `CLOUDTARGET`.

Launch options are CursorCloudFactory's, plus `env.type = machine` and `env.name`
set to the dropdown value. `REMOTERUN:<agent_id>` is the live registry:
`queued` from the moment Cursor mints the id until the run id exists, then
`running`. Handoff, error, and cancel delete that hash. The durable outcome
is the shared `CLOUDSETTLED:<order_id>` row. `CLOUDFINISHED` is still failure
and cancel only, shared with CursorCloudFactory.
The back-end is CursorCloudFactory's, so the handoff rule is too: an order is
finished only once the agent is confirmed stopped (every run cancelled), it
shows as running with "PR open · stopping agent" until then, and the stopped
agent is watched for 30 minutes (`REMOTERUNWATCH:<agent_id>`). See "Finished
means the agent is stopped" in CursorCloudFactory's README.
The two boards do not list each other's running agents. The complete
column lists orders that finished, failed, or were cancelled. Aborting a
running agent writes `error`, so that order stays on the column as failed.
Dismiss removes that ticket from this board only. The settlement hash stays.

## Requirements

- `CURSOR_API_KEY` and `GH_TOKEN` (declared in `secrets.yaml`; the BE sees no other secret)
- A connected My Machines worker (`agent worker start --name <name>`)
- The repo connected to Cursor's GitHub app, same as CursorCloudFactory

`python -m CloudRemoteManager machines` prints the names the dropdown can show.
