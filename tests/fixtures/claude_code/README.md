Claude Code `--output-format stream-json` captures for `tests/test_claude_code_factory.py`.

- `real_no_credential.jsonl`: REAL output of the pinned CLI (2.1.351) run as a non-root
  user with no credential: `system/init`, a synthetic assistant error message, and the
  terminal `result` (`is_error`, `api_error: no_credential`). Captured 2026-12-17 with no
  network call and no account.
- `real_tool_loop_mock_api.jsonl`: REAL output of the pinned CLI (2.1.351) run offline against a
  local mock of the Messages API that always answers with a Bash `tool_use` (`--max-turns 2`):
  `system/init`, two `assistant` `tool_use` events, two `user` `tool_result` events, and the
  `error_max_turns` `result`. Captured 2026-12-17 in a throwaway container with a fake API key and
  no network call to Anthropic.
- `synthetic_pr_run.jsonl`: SYNTHETIC. Hand-written to the documented schema to cover
  thinking, `tool_use`, `tool_result`, `rate_limit_event` and a successful `result` with
  usage and cost. It was not produced by the CLI.
