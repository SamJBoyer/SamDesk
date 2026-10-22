<API>

LIST_JOBS(tag_prefix) → [{id, title, status, after, outbound, issue}, ...]
Jobs this scheduler is holding or has released. Call this to get ids; pass id
to RELEASE_JOB or REMOVE_JOB. Empty when that tag is not hosted.

SET_MODE(tag_prefix, mode) → bool
Point the mode combo at `serial` or `parallel`. Serial keeps one released job
in flight. Parallel forwards every unblocked job. False when that tag is not
hosted.

RELEASE_JOB(tag_prefix, job_id) → bool
Release one id from LIST_JOBS now, even if serial mode would wait or `after`
is still open. Same path as clicking the row. False when the id is absent,
already released, or finished.

REMOVE_JOB(tag_prefix, job_id) → bool
Drop one waiting id from LIST_JOBS before it is released. Same path as the
remove button after selecting the row. False when the id is absent or already
handed to a factory.

</API>
<connections>

Sink for WORK
Source for WORK

</connections>
