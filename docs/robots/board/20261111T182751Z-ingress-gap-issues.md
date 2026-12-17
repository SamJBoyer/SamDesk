# Three ingress gaps filed as GitHub issues

## Issue

The cursor-ingress review listed eight unfinished items, high first and low last. Three of them were specific enough to file. The other five stay unfiled: `/mcp` has no credential design, the launcher-to-canvas path has not been run, the printed URL is only the tunnel origin, nothing reads `events.jsonl`, and the ontology has no name for `server`.

The list has eight items, not nine. Filed from that list: item 3, and the last two low items (7 and 8).

## Change

Opened three issues on `SamJBoyer/SamDesk`, labeled `robot-authored` only. `agent-ready` was left off so WorkDispatcher does not pick them up until a person adds it.

- https://github.com/SamJBoyer/SamDesk/issues/379 — bare `secret_store` check omits `GITHUB_WEBHOOK_SECRET` and `NGROK_AUTHTOKEN`.
- https://github.com/SamJBoyer/SamDesk/issues/380 — `README.md`, `down.py`, and `output/README.md` still describe the pre-`server` stack. `README.md` is a human edit.
- https://github.com/SamJBoyer/SamDesk/issues/381 — `test_recorded_sample_faces_as_an_opened_pull` reads `metrics/ingress/pull-requests.jsonl`, which is not in the tree.

## Notes

`desktop_secret_names()` is still the desktop pair plus node-declared names. Launchers already pass the tunnel names through `SERVER_SECRETS`. The face test's sample has no git history; the assertions want an opened pull `356` whose title contains `JSON cable`.
