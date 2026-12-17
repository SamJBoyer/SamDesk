# Complete column on Cloud Factory

## Issue

The factory board showed queued and running work only. A finished order left the board. A failed order stayed in the queue. There was no column for orders that were done.

## Change

`source/nodes/CloudFactory/layout.png` is the three-column reference. The factory front-end adds a `complete` column on the right. It lists orders that finished (a `CLOUDSETTLED` `finished` row, or a handoff that only has a pull URL on `CLOUDRUN`), failed (`error`, `startup_error`), or were cancelled. Each ticket is selectable. `dismiss` removes the selected ticket from the column.

Public methods, same shape as the other columns: `list_completed_orders(tag_prefix)` and `dismiss_completed_order(tag_prefix, order_id)`. Ids come from the list call.

Dismiss does not write `CLOUDFINISHED` and does not delete `CLOUDSETTLED`. The hidden ids live on the front-end instance (`_dismissed`). A new front-end instance shows those orders again.

CloudRemote subclasses this board and does not grow the column. Its node width stays the two-well `BOARD_W`. Factory `DEFAULT_WIDTH` is three wells. Failures stay in CloudRemote's queue.

## Notes

Headings stay lowercase (`queued`, `running`, `complete`) to match the board. The sketch labels every column button Abort; the complete button is `dismiss`. The queue button is still `remove` and the running button is still `abort`.
