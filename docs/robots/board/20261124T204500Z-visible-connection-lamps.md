# Visible connection lamps

## Issue

The connection lamp on Issue Selector was drawn with a fully transparent color whenever the node had not yet reached GitHub, so the node looked like it had no status lamp. Branch Selector's status lamp still used grey for idle and orange for a rate limit.

## Change

A connection lamp is always a visible dot.

- Red is the resting color: no URL, no repo cable, a failed check, and a rate limit. Git still reports `idle` for a blank URL. The canvas log still says `Rate limit exceeded`.
- Pulsing blue is only while a check is in flight.
- Green is only after the remote answers.

Branch Selector's header lamp uses that same legend: `green: connected · blue: connecting · red: error`. Its row lamps are unchanged. Issue Selector ticket lamps and Merge Resolver row lamps are unchanged.

`LAMP_OFF` is gone. Painting a lamp with alpha 0 is what hid the light.

## Notes

`docs/robots/ROBOTS.md` was not edited. It still says Git's lamp is orange on a rate limit. Cursor Skill still uses its own legend.

Headless: `tests/test_chrome.py`, `tests/test_git_poll.py`, `tests/test_action_parity.py`, and the non-canvas tests in `tests/test_branch_selector.py` — 76 passed. Canvas under Xvfb: `tests/test_gh_access_node.py`, `tests/test_branch_selector.py`, `tests/test_merge_resolver_target.py`, `tests/test_git_preview.py`, `tests/test_issue_selector_sequence.py`, and `tests/test_node_layout.py` — passed aside from Redis skips. Previews of `empty` show a red dot on Git, Issue Selector, Merge Resolver, and Branch Selector. `one` shows that dot green, with the ticket lamp still orange and the merge row lamp still red.
