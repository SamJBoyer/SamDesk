<API>

set_gh_url(tag_prefix, url)
Write the GitHub repo URL into the field and broadcast it on the gh pin. The URL field calls this on Enter. A blank URL clears it and the lamp goes idle.

get_remote_status(tag_prefix) → str
The connection lamp: idle, checking, reachable, rate_limited, or unreachable. Empty when that tag is not hosted.

</API>
<connections>

GH source

</connections>