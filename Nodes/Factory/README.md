# Factory

A Factory deploys agents. It reads orders, builds somewhere for an agent to work,
starts a harness that carries instructions in and results out, and follows the run
until it is over.

[CloudFactory](CloudFactory/README.md) runs the agent on a Cursor-hosted VM.
[CloudRemote](CloudRemote/README.md) is the same cloud agent, with a dropdown
that picks which connected local machine runs the tools. Orders arrive as
WORK from WorkDispatcher or AutoIntegrate.

```text
CLOUDORDER  →  manager.py  →  runtime.py  →  Cursor VM
                  │               ↑
             XADD stream     CLOUDRUN:<agent_id>
                  │               │
                  └───────────────┘
             CLOUDFINISHED (failure / cancel only)
```

The runtime implements `megadesk_contracts.factory.AgentFactory`:

```python
launch(order: Mapping) -> RunHandle    # run_key to track it by, run_id to show
poll(run_key: str)     -> RunStatus    # status, result, detail
cancel(run_key: str)   -> None
```

Status words come from `megadesk_contracts.wire.factory`: `queued`, `running`,
`finished`, `error`, `cancelled`, `startup_error`. `normalize_status` maps
provider vocabulary onto them, and an unknown word reads as `running`.

`AgentStartupError` means no agent ever existed (auth, config, rate limit) and
is the only one retried. A run that started and failed reports `error`.

The FE shows queued work orders and running agents. Each queued order has its
own lamp: cyan and blinking while that order is still booting, amber if that
order dies, and steady when it is ready. The column labels turn amber when
Redis cannot be reached. A read that fails after the ping does the same and
leaves those rows on the board. Node logs are in the Supervisor Logs tab.

## Layout

```text
Nodes/Factory/
  CloudFactory/       WORK → Cursor VM → GitHub PR (CLOUDFINISHED on failure only)
  CloudRemote/        WORK → cloud agent on a named local machine
```

CloudFactory's wire format is `megadesk_contracts.wire.cloud`. CloudRemote
uses `megadesk_contracts.wire.remote` (`REMOTERUN`, `CLOUDMACHINES`,
`CLOUDTARGET`) and the same `CLOUDFINISHED` stream for failure and cancel.
