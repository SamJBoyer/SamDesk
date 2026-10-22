# PR manager status line

Task note, not a function card.

**Issue.** A GitHub 403 is one long sentence: the user id, then “If you reach out to GitHub Support… request ID …”. PRManager painted that sentence on the status row, so the node clipped it mid-id. The same string went to `log_fe_error`. The request id changes on every poll, so the “already logged” check never matched and `canvas.md` gained a `pr_manager:` line per poll.

**Change.** `_calm_status` rewrites a rate-limit failure to `Rate limit exceeded` before the row and the canvas log see it. Any other status that carries the GitHub support trailer loses the user id and the request id. Other status text is left as written. One rate limit now logs once, until a later success calls `clear_fe_error`.
