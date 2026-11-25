<API>

set_gh_url(tag_prefix, url)
Write the GitHub repo URL into the field and hold `{"repo_url": url}` on the repo pin. A blank URL holds `{}` and the lamp goes idle. The URL field calls this on Enter. Changing the URL clears the selected branch and refreshes the branch list.

get_remote_status(tag_prefix) → str
The connection lamp: idle, checking, reachable, rate_limited, or unreachable. Empty when that tag is not hosted.

The branch dropdown lists that repo's branches. Choosing one holds `{"ref": name}` on the target pin. A blank choice holds `{}`. The choice is the BRANCH parameter.

</API>
<connections>

REPO output
TARGET output

</connections>
