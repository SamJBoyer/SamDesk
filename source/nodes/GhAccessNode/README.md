# GH Access Node

Broadcasts one GitHub repository URL and the branch chosen for it.

The URL field is the REPO source. Enter writes the URL. The connection lamp checks that GitHub can see the repo, on the same timer, ETag, and rate-limit wait as before. The branch dropdown under the URL lists that repo's branches from the same poll. Choosing one broadcasts the branch name on the TARGET source. The choice is saved as `BRANCH`. Changing the URL clears the choice and loads the new repo's branches. A blank URL clears the field and the lamp goes idle.

TicketDispatcher, MergeResolver, BranchSelector, and IssueBuilder read the URL from a REPO sink. A graph saved with a `gh` or `git` cable still opens on those REPO pins.
