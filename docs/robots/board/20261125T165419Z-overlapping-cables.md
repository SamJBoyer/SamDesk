# Overlapping cables

## Issue

Issue Selector's four output pins were bare node attributes. A bare attribute has no height, and this node's item spacing is 0, so ImNodes drew work order, command, target, and WHEN at one point on the right edge. Hover keeps the first pin when two centers are the same distance from the cursor, so the pin underneath could not be grabbed. The crop is the WHEN triangle with a quad corner at its tip.

Other catalog nodes were measured at zoom 1 and 2. Their same-edge pins already sit on separate rows. The closest pair is Issue Selector's WHEN input and REPO input, 11px apart. The triangle and the quad clear each other, and each center is still the nearer pin.

## Change

The four outputs are created as their own rows: work order under the status, command between the controls and the list, the ticket well on the target output, and WHEN under the list. Each empty row is a 13px drawlist (`_PIN_SLOT`), shorter than a row, and it scales with zoom. Tooltips are created immediately after their pins. Moving a pin later leaves the tooltip behind, and Dear PyGui will not reparent one.

Item spacing on Issue Selector stays 0. Spacing on top of these rows would be a second strip.

## Notes

`tests/test_pin_clearance.py` hosts every catalog node and reads pin centers from the ImNodes pool (`samdesk_ui.node_select`). Same-edge outlines must clear at zoom 1 and 2. Do not stack bare output attributes on this node again.
