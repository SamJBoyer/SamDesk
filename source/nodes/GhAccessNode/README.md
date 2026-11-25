# GH Access Node

Broadcasts one GitHub repository URL and the branch chosen for it.

The URL field is the REPO output: `{"repo_url": url}`, or `{}` when the field is blank. Enter writes the URL. The connection lamp checks that GitHub can see the repo, on the same timer, ETag, and rate-limit wait as before. The branch dropdown under the URL lists that repo's branches from the same poll. Choosing one holds `{"ref": name}` on TARGET. The choice is saved as `BRANCH`. Changing the URL clears the choice and loads the new repo's branches. A blank URL clears the field and the lamp goes idle.

IssueSelector, MergeResolver, BranchSelector, and IssueBuilder read the URL from a REPO input. A graph saved with a `gh` or `git` cable still opens on those REPO pins.
