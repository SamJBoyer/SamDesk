# Factory

A Factory deploys agents. It reads orders, builds somewhere for an agent to work,
starts a harness that carries instructions in and results out, and follows the run
until it is over.

[CloudFactory](CloudFactory/README.md) is the factory that remains: Cursor-hosted
VMs, the cloud agent SDK, a pull request on GitHub. Orders arrive as `CLOUDORDER`
from WorkDispatcher or AutoIntegrate.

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
order dies, and steady when it is ready. Node logs are in the Supervisor Logs tab.

## Layout

```text
Nodes/Factory/
  CloudFactory/       CLOUDORDER → Cursor VM → GitHub PR (CLOUDFINISHED on failure only)
```

The wire format is defined once in `megadesk_contracts.wire.cloud`.
