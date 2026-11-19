# Cursor Skill node (#431 wave 1)

## Issue

Part of #431, wave 1, alongside the Freehand Command node and TaskStage. Add a front-end node that picks a Cursor skill from a repository at a target branch and broadcasts it as a COMMAND.

## Change

- New package `source/nodes/CursorSkill` (catalog name `CursorSkill`, title `CURSOR SKILL`, caption `17   skill`, blue with the other GitHub nodes). FE only. Pins: TARGET in, REPO in (required), COMMAND out. The body is a skill dropdown and a connection lamp; the status word (`idle`, `listing`, `connected`, `rate limited`, `error`) sits on the COMMAND row.
- Skills are directories under `.cursor/skills` that contain `SKILL.md`, including nested ones (`pack/visual-qa`). Names are the directory path relative to `.cursor/skills`. Dot directories and `__pycache__` are skipped, same rule as TestDispatcher's local walker.
- The list is `GET /repos/{owner}/{repo}/contents/.cursor/skills` through `samdesk_contracts.human_gate.github_request`, with `ref` set to the TARGET branch. No TARGET cable omits `ref`, so GitHub uses the default branch. A missing skills directory on a repo GitHub can see is an empty list. Any other failure, including `FakeGh.repo_error`, is the red error lamp. ETag (`If-None-Match`) and rate-limit fields come from the existing client; the poll wait follows the same shape as GhAccessNode (`3s` when a conditional read is possible, `60s` after a failure or a low remaining budget, until reset when rate-limited).
- `SELECT_SKILL` broadcasts the file. The command is one line, `skill {name} · .cursor/skills/{name}/SKILL.md`, then the file text. The choice is the `SKILL` graph parameter. Changing REPO or TARGET re-lists; a skill that is still present is fetched again and rebroadcast, and one that is gone is cleared.
- Public calls are only `LIST_SKILLS` and `SELECT_SKILL`. `secrets.yaml` declares `GH_TOKEN`. TestDispatcher was not changed.
- `FakeGh.add_file(path, text, ref="")` answers the contents API. An empty ref is the default branch. A missing path is `HTTP 404`, which is not the same string as `repo_error`.
- Catalog lists that name every node (`tests/test_action_parity.py`, `tests/test_mcp_server.py`) include `CursorSkill`. `tests/conftest.py` and `tests/node_harness.py` put the package on `sys.path`.

## Notes

`docs/robots/ROBOTS.md` was not edited. A full `pytest` run had 1426 passed and the two known supervisor timing flakes (`test_canvas_log_stays_when_running_process_exits`, `test_send_starts_the_supervisor_on_a_worker`); both passed when run alone. String cables strip when a sink reads them (`connected_command`), so a trailing newline on `SKILL.md` is on the source pin and not on the sink read.
