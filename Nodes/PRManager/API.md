<API>

LIST_TICKETS
POLL_REMOTE

</API>
<connections>

Sink for GIT
Sink for POLL

</connections>

POLL_REMOTE (`poll_remote`) performs one mergeable-PR refresh. Callers own
the schedule — frequency, backoff, and when to run. PR Manager does not poll
on a timer, at startup, or while idle. A POLL or WILDCARD cable is the usual
caller; an orchestrator may call `poll_remote(tag_prefix)` directly.
