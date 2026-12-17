# Model node provider filter; the MODEL cable carries a provider

## Issue

#554 (project #548, Claude factories, wave 1). Branch `claude/554-model-provider-filter`, PR into `dev`. Closes #554.

## MODEL cable format (for #555 and #556)

The MODEL cable stays one string, so Work Stage, Task Stage, WORK hashes (`who`/`model`), `SHORT_LIST`, and saved graphs need no schema change.

| Provider | Wire value | Example |
|---|---|---|
| Cursor | the bare string saved graphs always held; extras stay as `key=value` tokens | `grok-4.7`, `composer-2.5 fast=true` |
| Anthropic | `anthropic:<id>` | `anthropic:claude-sonnet-5-5` |

Rules: a value with no known prefix is Cursor (legacy). `cursor:<...>` is accepted and read as the bare value. Anthropic values carry no extras.

Helpers in `samdesk_contracts.wire.factory` (read this before writing the Claude factories):

- `split_provider(value) -> (provider, rest)`; `provider_of(value)`.
- `format_provider_model(provider, model)`: builds the wire string, idempotent.
- `model_for_provider(value, "anthropic")`: the provider-native text (`claude-sonnet-5-5`), `""` for a blank value (apply your own default), or raises `ModelProviderError`. A Claude factory should catch it and raise `AgentStartupError(str(exc))`, which is what the Cursor factories do.
- Constants: `PROVIDERS`, `ANTHROPIC_MODELS`, `DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-5-5"`.

The WORK order's `model` / `who` field carries the same wire string; `cloud_order_from_work` passes it through untouched.

## Changes

- Model node: new `PROVIDER` parameter (`cursor` default, `anthropic`), a provider combo in the view, and a `set_provider` input. LIST_MODELS returns the chosen provider's catalog. Switching to Anthropic with no Anthropic model queued queues and broadcasts `anthropic:claude-sonnet-5-5`.
- Anthropic catalog loads on the model's worker next to the Cursor one (nothing on the view path). With `ANTHROPIC_API_KEY` (declared in the node's `secrets.yaml`, read with `get_secret`) it is a plain HTTPS `GET https://api.anthropic.com/v1/models` with `x-api-key` and `anthropic-version: 2023-06-01`, no SDK. Without a key, or when the call fails, it is the static list. The key is never logged or stored. Getting the key into the container is #553.
- `CursorCloudFactory.launch` (and so `CursorRemoteFactory`) refuses an Anthropic value with a non-retryable `AgentStartupError` before anything reaches Cursor.
- Docs: Model `API.md`, `parameters.yaml`, `secrets.yaml`, `source/contracts/README.md`, CursorCloudFactory README.

## Tests

`tests/test_model_provider.py` (format, saved Cursor graph unchanged, provider swap and sonnet default, key/no-key/failed catalog with no key in logs, both Cursor factories refuse). `tests/test_simple_source_models.py` expects `PROVIDER` in the parameters; the catalog tests stub the Anthropic call.

## Follow-ups

- The Task Stage / Work Stage still show the string as is; nothing validates provider against the factory it is cabled to until launch.
