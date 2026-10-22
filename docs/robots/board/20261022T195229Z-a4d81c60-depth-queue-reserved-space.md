# depth queue reserved space

Task note, not a function card.

**Issue.** WorkDispatcher, MergeManager, and CloudFactory sized their list wells to the rows that existed, capped by `MAX_DEPTH`. The node grew and shrank as tickets arrived and left.

**Change.** Those wells reserve `MAX_DEPTH` rows up front, so the node extends downward by that depth and stays there. Only the depth field resizes it. Extra rows still scroll; nothing is dropped. A blank drawlist holds the unused rows (`depth_pad` on the dispatcher and merge board; CloudFactory's existing empty filler), because a child window publishes no screen rect. CloudRemote has no depth field and keeps the two-slot board.

**Behavior to know.** Default depth is still 2. An empty board and a one-row board are the same height. `preview_fixtures` for `many` sets depth to the row count, so that preview is taller.
