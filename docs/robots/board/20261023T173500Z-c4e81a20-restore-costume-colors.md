# Restore costume color weight

Task note, not a function card.

**Issue.** The class-color shift (board `20261022T194836Z-a91c4e70-class-icon-colors.md`) kept one hue per class, and that grouping still holds. The title RGB values were darker and muddier than the instrument headers in the reference canvas: purple `(78, 40, 132)`, rust orange `(124, 58, 16)`, navy blue `(24, 70, 150)`, burgundy pulse `(132, 40, 54)`.

**Change.** `samdesk_contracts.chrome` class pairs only. Titles sit at the same mid-tone weight as those reference headers. Orange is the amber header `(110, 72, 28)` / `(168, 118, 48)`. Blue is the steel-blue header `(32, 84, 140)` / `(52, 130, 204)`. Purple is a clearer violet `(112, 46, 164)` / `(148, 70, 214)`. Pulse red is a clearer crimson `(156, 44, 54)` / `(208, 68, 80)`.

**Behavior to know.** Class sharing is unchanged: Cloud Factory and Cloud Remote stay purple, WorkDispatcher and MergeManager stay orange, Git and the issue builder stay blue, Pulse stays red, Folder stays olive. Paper still clears the titles. Icon rings and fills still clear the ink and paper floors checked in `tests/test_node_icons.py`. Cable accents (`SIGNAL`, `COLOR`, `GATE`, `WORK`) are untouched.
