# cancel around launch

Task note, not a function card.

**Issue.** The queue cancel only XADDs `CLOUDFINISHED` `cancelled`. That releases a ticket once a run is registered (`_honor_reject`) and when `reject()` runs before any launch. Two paths left the order in the retry set:

- Cancel while Cursor is minting the id. The agent is cancelled and not registered, but an earlier retryable attempt is still counted, so `poll_orders` keeps the order.
- Cancel during retry backoff. The next pass logs "already settled; skipping" and returns. `_attempts` is still under the cap, so the order stays pending. On CloudRemote it stays at the head of `CLOUDQUEUE`, and every later order waits behind it.

A cancelled order is not a failure. WorkDispatcher offers the ticket again. Nothing writes `agent-failed`.

**Change.** Both settled checks call `_forget_retry`, which drops `_attempts` and `_blocked_until`. `poll_orders` then drops the order. The minted agent is still cancelled and not written to `CLOUDRUN`. A retryable failure with no cancel still stays pending and still launches once.

- module: `CloudFactoryManager/manager.py`
- signature: `_forget_retry(self, order_id) -> None`
- when: The order already has a `CLOUDFINISHED` entry, before launch or after Cursor minted an id the operator had already refused.
