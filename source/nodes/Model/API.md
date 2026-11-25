<API>

LIST_MODELS(tag_prefix) → [str, ...]
Catalog from the Cursor SDK. One string per model, including parameter
variants such as `grok-4.7 effort=xhigh`. Empty when the SDK cannot be asked.
The search field filters which of these the dropdown shows.

SHORT_LIST(tag_prefix) → [str, ...]
Models on the depth queue, oldest first. The depth field caps the length.

SELECT_MODEL(tag_prefix, model) → bool
Add `model` to the depth queue. Picking it again moves it to the newest end.
False when `model` is blank. Past the depth cap, the oldest entry leaves.

USE_MODEL(tag_prefix, model) → bool
Hold `{"model": model}` on the MODEL output. A click on that row in the queue
does this. An empty choice holds `{}`. False when it is not on the queue.

</API>
<connections>

Output for MODEL

</connections>
