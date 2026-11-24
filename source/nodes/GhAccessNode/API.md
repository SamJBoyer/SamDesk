<API>

set_gh_url(tag_prefix, url)
Write the GitHub repo URL into the field and broadcast it on the repo pin. The URL field calls this on Enter. A blank URL clears it and the lamp is red. Changing the URL clears the selected branch and refreshes the branch list.

get_remote_status(tag_prefix) → str
The connection lamp: idle, checking, reachable, or unreachable. Idle is a blank URL and the lamp is red. A rate limit is unreachable; the canvas log names it. Empty when that tag is not hosted.

The branch dropdown lists that repo's branches. Choosing one broadcasts the name on the target pin. The choice is the BRANCH parameter.

</API>
<connections>

REPO output
TARGET output

</connections>
