# Cloud agent session lines are one streamed token each

Resolved: agent dialogue (assistant text and tool calls) no longer goes to the
session log or `AGENTLOG`. It is only in the trace `.jsonl`. Session lines
keep status, usage, stream errors, replay / fallback marks, and cost.

Found 2026-10-10 in session `2026-10-10T18-20-30Z` (`cloud_remote.md`, agent
`bc-…fd3401c3`, model grok-4.7). The trace had two whole `assistant` records;
the session log had the same two sentences as about 60 lines, one word each.
`Transcript._log_message` joined fragments for the trace but also sent each
one to `_emit`, which wrote the session line and the `AGENTLOG` line.

Resolved: CloudRemote names its own loggers. Session lines in
`cloud_remote.md` are tagged `cloud_remote.runtime`. The startup line is
`cloud_remote.manager: CloudRemoteManager up`. CloudFactory stays
`cloud_factory.runtime` and `cloud_factory.manager`. `cloud_factory.md`
itself has no agent lines.
