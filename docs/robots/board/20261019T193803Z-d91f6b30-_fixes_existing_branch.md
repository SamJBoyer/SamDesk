# _fixes_existing_branch

- module: CloudFactoryManager.manager (Nodes/CloudFactory)
- signature: CloudFactoryManager._fixes_existing_branch(run) -> bool
- when: True when the run's `ref` is non-empty and not one of `runtime.BASE_BRANCH_CANDIDATES` (`dev`, `agents`, `master`, `main`). Those bases, and an empty ref, still open a new pull request.
- replaces: nothing
