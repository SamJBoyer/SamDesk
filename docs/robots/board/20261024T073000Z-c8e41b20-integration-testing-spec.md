# integration-testing-spec

Task note, not a function card.

**Issue.** `docs/humans/specs/integration_testing.md` still described the pre-house-cleaning pipeline (WorkDispatcher → CloudFactory → PRManager), AutoIntegrate, root-level requirements files, and `../tests/` / `../SamDesk-Contracts/` links that do not resolve from `docs/humans/specs/`. After PR #323 and the work-stage change, those claims are false on `dev`.

**Change.** Markdown only. The spec now matches the tests and source on `dev`:

- Install paths are `source/requirements.txt` and `source/requirements-dev.txt`. Pytest config is `tests/pytest.ini`. Harness and Redis README live under `source/SamDesk-Contracts/`.
- Pipeline is WorkDispatcher or MergeManager → WorkStage → CloudFactory. Catalog id `merge_manager`, folder `source/nodes/MergeManager`. FakeGh feeds MergeManager conflicting PRs, not PRManager mergeable ones.
- Scenario tables drop the removed PRManager rows (T4–T9 except T7c, G1's PRManager sink, open-PR / vscode / cursor / Scope checkout). AutoIntegrate rows are MergeManager. G1 sinks are WorkDispatcher and MergeManager (`tests/test_git_node.py`).
- Numbered scenarios that exist in the tests but were missing from the table are listed: T1d, T1u, H1b, H2c, plus MergeManager idle-until-poll (`test_merge_manager_stays_idle_until_the_poll_input`).

`AGENTS.md`, `README.md`, `docs/humans/HUMANS.md`, `docs/humans/ABSTRACTIONS.md`, `docs/robots/ROBOTS.md`, and `docs/ontology/` were not edited.
