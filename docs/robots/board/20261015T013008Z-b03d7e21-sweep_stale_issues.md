# sweep_stale_issues

- module: Nodes/CloudFactory/CloudFactoryManager/manager.py (CloudFactoryManager)
- signature: removed (was CloudFactoryManager.sweep_stale_issues(*, force=False) -> int)
- when: Never. It guessed which `dispatched`/`in-progress` issues had lost their run; with no labels written there is nothing to reset. `poll_once` is now `poll_orders() + poll_runs()`.
- replaces: sweep_stale_issues
