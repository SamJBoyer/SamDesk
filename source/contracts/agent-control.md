# agent-control: the job channel between the canvas and agent-host

The ClaudeCodeFactory back-end (canvas container) and the agent-host runner
(`source/agent_host/`) talk through one shared volume, `agent-control`, mounted at
`/agent-control` in both. It is root-owned and mode 0700 in both containers, so no
agent user can read it. There is no network between the two containers (see
`source/agent_host/README.md`). The two sides follow this file; **they share no
code**. The canvas side is `ClaudeCodeManager/control.py`, the runner side is
`agent_host/`.

Everything is JSON in UTF-8 unless noted. Every write is atomic: a temp file in
the same directory whose name starts with `.`, then `rename`. A reader ignores
names that start with `.` or are not a valid order id.

`order_id` is `[A-Za-z0-9_-]{1,64}`. The runner never reads a file whose name is
anything else.

## Layout

```
/agent-control/
  jobs/<order_id>.json        canvas writes; runner claims
  claimed/<order_id>.json     runner moved the job here and gave it a slot
  cancel/<order_id>           canvas writes (any content); runner removes it
  reserved/<n>                `agent_host doctor` holds slot n with this file; the runner gives it no job
  runs/<order_id>/
    state.json                runner writes (the only writer)
    events.jsonl              the agent's stdout, line by line (bounded)
    stderr.log                the agent's stderr (bounded)
    prompt.txt                the prompt as run (placeholders filled)
  heartbeat                   runner, every 5 s
  info.json                   runner, once at start
```

## Job (`jobs/<order_id>.json`), written by the canvas

| Field | Type | |
|---|---|---|
| `version` | 1 | |
| `order_id` | string | same as the file name |
| `repo_url` | string | `https://github.com/<owner>/<repo>`; anything else is a `startup_error` |
| `kind` | `"new"` or `"fix"` | a fix never opens a pull request |
| `base` | string | branch a new order is cut from (a fix: the fix branch) |
| `branch` | string | the new branch (`samdesk/issue-<n>-<8 chars of the id>`), or the fix branch |
| `base_sha` | string | the fix branch's head when the job was written (GitHub REST); echoed on `state.json` |
| `model` | string | `claude-sonnet-5-5`; `[A-Za-z0-9._:-]` only |
| `max_turns` | int | 1 to 2000 |
| `timeout_min` | number | 0.05 to 720 |
| `session_id` | string | a UUID, passed as `--session-id` |
| `prompt` | string | the prompt, sent on stdin. `{HOME}` and `{WORKSPACE}` are replaced by the runner |
| `pr_title`, `pr_body` | string | written to `{HOME}/pr-title.txt` and `{HOME}/pr-body.md` (the prompt tells the agent to use them) |
| `pictures` | list | `{ "data_b64": ..., "mime": ... }` or `{ "url": "https://...", "mime": ... }`; written to `{HOME}/pictures/picture-<n>.<ext>`. At most 10, 10 MB each; the runner downloads a `url` on the run's own thread with a 20 s timeout |

No secrets. The runner validates every field before using it (branch names may not
start with `-` or contain `..`; the model and the session id are plain text; the
URL is GitHub) and refuses a job that fails as `startup_error`.

**A job is launched once.** The canvas writes a job only if none of
`jobs/<id>.json`, `claimed/<id>.json` or `runs/<id>/` exists, and treats any of
them as "launched". The runner discards a job whose `runs/<id>/` already exists
and never relaunches after a restart.

## Cancel

The canvas creates `cancel/<order_id>`. The runner kills **every process of the
slot user** (SIGTERM, a short grace, then SIGKILL; by `/proc` uid scan, so a
`setsid` escape does not help), checks none is left, writes `state.json`
`cancelled` and removes the cancel file. A cancel for a job that has not been
claimed records `cancelled` and removes the job. The timeout does the same with
`killed: "timeout"`.

## `state.json`, written by the runner

| Field | |
|---|---|
| `status` | `starting`, `running`, `exited`, `error`, `startup_error`, `cancelled` |
| `slot`, `uid`, `pid` | the slot user running it; `pid` is the CLI's, 0 before it starts |
| `started_at`, `finished_at` | epoch seconds; `finished_at` 0 until terminal |
| `exit_code` | the CLI's exit code, once it exited |
| `killed` | `""`, `"timeout"`, `"cancel"`, `"restart"` |
| `detail` | a reason for `error` / `startup_error` / `cancelled` |
| `kind`, `branch`, `base`, `base_sha`, `session_id` | echoed from the job |
| `head_sha` | the workspace head after checkout, before the agent ran |
| `result` | the **first** terminal `result` event of the CLI's stdout, reduced to `subtype`, `is_error`, `result` (2000 characters, control characters removed, tokens redacted), `num_turns`, `total_cost_usd`, `api_error_status`, `terminal_reason`; `null` if none was seen. It is **agent output** (the agent can write to that pipe): a label, never a verdict |
| `events_bytes`, `events_dropped`, `events_skipped` | what `events.jsonl` holds; lines dropped past the cap; lines the runner could not use (too deeply nested, not JSON) |
| `workspace_removed` | set when the workspace and home were cleaned up |

Statuses: `startup_error` means the CLI was never started (a bad job, a clone
that failed, a ref that does not exist, no token). `exited` means the CLI ran and
stopped by itself, whatever its exit code; **a pull request is not implied**, the
canvas asks GitHub. `error` is a started run that was stopped (timeout, restart)
or whose processes survived. Nothing of the slot user is alive in any terminal
state.

Which **terminal** status a run reached tells the canvas *how* it ended, not what
it produced. Before any `error` verdict the canvas looks the branch's pull request
up on GitHub and settles `finished` when one exists.

## `events.jsonl`

The CLI's `--output-format stream-json` stdout, one event per line, appended as it
arrives. **It is agent output**, not the CLI's alone: the agent shares the CLI's uid and can write
to the pipe. The runner redacts both tokens (exact, base64, URL-encoded, and credential shapes) from
every line and from `stderr.log` before writing, and readers must treat every line as untrusted:
parse defensively (a line can be nested deep enough to make a JSON parser fail), skip what does not
parse, bound what they keep, and take no decision from it. A line longer than 256 KiB is replaced by
`{"type":"samdesk_truncated","bytes":N}`. The file stops growing at 64 MiB (later
lines are counted in `events_dropped`; a `result` line counts too, and the first result is kept in
`state.json` either way).
Readers keep a byte offset and read only complete lines. `stderr.log` is capped at
256 KiB.

## `heartbeat`, `info.json`

`heartbeat`: `{"ts", "boot", "slots", "busy", "egress"}`. A reader treats a `ts`
older than 30 s as "agent-host is not running". `egress` is `filtered` once the
egress filter is installed; the runner takes no jobs while it is anything else.
`info.json`: `claude`, `git`, `gh` versions, `secrets` (`CLAUDE_CODE_OAUTH_TOKEN` and `AGENT_GH_TOKEN`
to booleans, never values), `slots`, `egress`, `boot`. `heartbeat` also carries `unhealthy`, the number
of slots taken out of service.

## Runner restart

The runner kills every process of every slot user, marks every run that is not
terminal `error` with `killed: "restart"` ("agent-host restarted"), marks every
claimed job that has no record the same way, and **relaunches nothing**. An
unclaimed job in `jobs/` was never launched and is simply taken.

## Retention

Workspaces and homes of settled runs are removed `RETAIN_HOURS` (24) after
`finished_at`. `runs/<id>/` and `claimed/<id>.json` are removed after 7 days.
