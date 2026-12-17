<API>

LIST_MODELS(tag_prefix) → [str, ...]
Catalog of the chosen provider (the PROVIDER parameter: `cursor`, the default,
or `anthropic`).
- cursor: from the Cursor SDK. One string per model, including parameter
  variants such as `grok-4.7 effort=xhigh`. Empty when the SDK cannot be asked.
- anthropic: `anthropic:<id>` strings. With `ANTHROPIC_API_KEY` available they
  come from the Models API (`GET /v1/models`); otherwise, or when that call
  fails, the built-in list `claude-sonnet-5-5` (default), `claude-opus-5-5`,
  `claude-haiku-5-5`, `claude-fable-5-2`.
The search field filters which of these the dropdown shows.

SHORT_LIST(tag_prefix) → [str, ...]
Models on the depth queue, oldest first. The depth field caps the length.

SELECT_MODEL(tag_prefix, model) → bool
Add `model` to the depth queue. Picking it again moves it to the newest end.
False when `model` is blank. Past the depth cap, the oldest entry leaves.

USE_MODEL(tag_prefix, model) → bool
Broadcast `model` on the MODEL output. A click on that row in the queue does
this. False when it is not on the queue.

</API>
<connections>

Output for MODEL

MODEL carries one string. Cursor models stay bare (`grok-4.7`,
`composer-2.5 fast=true`), exactly what saved graphs held before the provider
filter, so they read as Cursor. Anthropic models are `anthropic:<id>`
(`anthropic:claude-sonnet-5-5`). A `cursor:` prefix is accepted and read as the
bare value. `samdesk_contracts.wire.factory` has `split_provider`,
`format_provider_model` and `model_for_provider(value, provider)`, which
returns the provider-native text or raises `ModelProviderError`. CursorCloudFactory
and CursorRemoteFactory refuse an Anthropic value with a startup fault.

</connections>
