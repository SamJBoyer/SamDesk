# SamDesk operator and self-heal skills; first self-heal captures

## Issue

The owner asked for (1) a skill holding the language for operating SamDesk as an orchestrator, (2) a skill for self-healing SamDesk, where an orchestrator that hits a SamDesk problem may open a fix PR, and (3) the self-heal skill applied to the #413 and #431 orchestration runs.

## Change

- `.cursor/skills/samdesk-operator/SKILL.md`: the orchestrator manual. It covers connecting over MCP, the graph loop, the standard dispatch graph (with a Pulse), planning waves, dispatch, watching, the review and merge gate (every check green AND mergeable), MergeResolver for conflicts, restarts, recording, and the known quirks.
- `.cursor/skills/samdesk-self-heal/SKILL.md`: verify it's SamDesk → capture a `samdesk-heal` issue (always) → work around and keep going → choose a route (dispatch through SamDesk / a self-heal PR / a ticket for the owner) → PR rules: a separate worktree (never the bind-mounted checkout), the smallest fix plus a regression test, `heal:` title, `Closes #N`. **The human merges; never merge your own self-heal PR.**
- `.claude/skills/{samdesk-operator,samdesk-self-heal}/SKILL.md` are pointers to the canonical `.cursor` copies.
- `AGENTS.md` `<orchestrators>` (owner-requested): points to the manual, and adds the self-heal exception to the "no direct commits" rule.
- Label `samdesk-heal`. Captured issues #458–#467, plus #428 relabelled:
  - #458 the factory follow-up dies on a graph switch, verified: `link_pr_to_issue` runs in the factory back-end; #443/#444/#447 got `Closes`, #454 didn't.
  - #459 MCP mutations have no open-graph guard.
  - #460 the `LIST_TICKETS` url is the repo, not the issue (`issue_selector_app.py:540`).
  - #461 completed orders have no PR URL.
  - #462 the Pulse 60 s clamp is silent.
  - #463 MergeResolver conflicts are listed as errors.
  - #464 the "No Git connection" idle text.
  - #465 the silent back-end launch failure (formerly a bug note only).
  - #466 no reload path short of a restart.
  - #467 a small MCP client under `tools/`.

## Notes

- None of the captures were fixed here. Each issue names the skill's recommended route. Owner decisions are needed for #458, #461, #462(b), #466 and #467.
- First candidates for a self-heal PR: #460, #463, #464 (small, well understood).
