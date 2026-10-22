# launch repo check before branch lookup

Task note, not a function card.

**Issue.** `CursorCloudFactory.launch` built cloud options before asking Cursor whether the repo was connected. An empty `ref` runs `git ls-remote --heads`. The launch tests stub the Cursor client and not that call, so they reached GitHub for `acme/widgets` and failed with `could not read Username for 'https://github.com': terminal prompts disabled`. A private repo with no token was reported as "Could not list branches" instead of "not connected to Cursor". The live log printed `Selected base branch` before `Cursor lists …`.

**Change.** `launch` calls `_confirm_repo_connected` before `cloud_launch_options`. `_async_launch` skips a second listing when `repo_checked` is already set. Tests that get past the check stub `fetch_remote_head_names` with `_remote_has`. The two refusal tests fail if a branch lookup runs at all.

- module: CloudFactoryManager.runtime (Nodes/CloudFactory)
- signature: CursorCloudFactory.launch(order) -> RunHandle
- when: Cursor's repository list is asked before an empty ref is resolved. An unconnected repo raises `AgentStartupError` from `unavailable_repo_message` and does not run `git ls-remote`.
