<API>

No method. A WHEN arrival is the only trigger. With REPO, TARGET, and COMMAND all present, one WORK_ORDER goes out, unless those values equal the order already delivered (then nothing goes out and the face says `already sent`). A changed input sends nothing until the next WHEN. A WHEN retries an undelivered order, to the inputs that missed it only. A TARGET that is `#N` or an issue URL is the issue to act on. A branch TARGET is the ref.

</API>
<connections>

Input for WHEN
Input for REPO
Input for TARGET
Input for COMMAND
Output for WORK_ORDER

</connections>
