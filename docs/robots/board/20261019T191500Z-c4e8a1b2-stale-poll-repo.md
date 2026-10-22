# stale poll results after a git change

Task note, not a function card.

**Issue.** WorkDispatcher and PRManager copied AutoIntegrate's poll stack without the URL stamp. After the GIT cable moved, the previous repo's rows stayed until the next poll. A poll that had already started for the old URL could return later and paint that list again. PRManager rows carried no repo, so reject paired the live cable with the row's PR number and could close that number on the new repo.

**Change.** Both nodes now follow AutoIntegrate. `_sync_url_from_connection` records the first URL and clears the board when the cable moves or drops. Poll messages (`status`, `sync`, and WorkDispatcher's `labels`; PRManager's `conn` too) carry the URL they were fetched for. `_accepts_repo` drops any other URL. A message that omits the URL still applies, which is how previews and direct fixture feeds work.

PRManager copies that URL onto the row (`MergeIssue.repo_url`). Reject, pull, and the local checkout path use the row's repo. The completion messages carry it too, so a reject or pull that finishes after the cable has moved does not hide a row or rewrite status on the new board. Dismissed and rejected PR numbers clear with the board; they are not shared across repos.

**Behavior to know.** The first cable does not clear and does not fetch. The board stays Idle until a poll. WorkDispatcher dispatch was already safe: the ticket is stamped with its repo and the order uses that URL.
