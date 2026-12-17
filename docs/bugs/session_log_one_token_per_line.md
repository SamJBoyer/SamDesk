Status (2026-11-13): resolved. Verified by reading: `Transcript._log_message` sends assistant and thinking text only to the trace (`_trace_fragment`, `source/nodes/CursorCloudFactory/CloudFactoryManager/transcript.py:575-598`); `_emit` is used for status and usage lines. The Remote loggers are now named `CursorRemoteFactory.runtime` / `.manager` (the `cloud_remote.*` names below are from before the rename). Tests: `tests/test_cloud_session_loggers.py`, `test_installed_sdk_messages_keep_dialogue_out_of_the_session_log`.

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
