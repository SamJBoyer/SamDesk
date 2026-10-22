# stale-model-pr-tests

Task note, not a function card.

**Issue.** On a clean `dev` checkout, `tests/test_nodeflow.py` and `tests/test_work_dispatcher_sequence.py` failed with no node change. WorkDispatcher `MODEL_LEVEL_IDS` sends bare wire ids (`grok-4.7`, `claude-opus-5-5`). The tests still expected effort suffixes (`grok-4.7-xhigh`, `claude-opus-5-5-high`), including a passthrough of the old medium id. PRManager row titles are button labels; `NodeDriver.get` reads `dpg.get_value`, which is `None` on a button, so `"title" in label` raised `TypeError: argument of type 'NoneType' is not iterable`. The pull URL is on the name tooltip. `close_pr` already calls `github_request`; `test_close_pr_closes_the_github_pr` and `test_close_pr_reports_a_missing_pr` pass.

**Change.** Tests only. Model assertions match `resolve_model`. Row checks use `label` for the title and `name::<id>::tip_text` for the pull URL. Removed `docs/bugs/stale_model_and_pr_manager_tests.md`.
