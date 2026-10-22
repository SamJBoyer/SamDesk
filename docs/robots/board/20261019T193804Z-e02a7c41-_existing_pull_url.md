# _existing_pull_url

- module: CloudFactoryManager.manager (Nodes/CloudFactory)
- signature: CloudFactoryManager._existing_pull_url(run) -> str
- when: The pull a merge-fix was ordered against, `https://github.com/{repo}/pull/{issue}`, using the run's `repo` (or `repo_url`) and numeric `issue`. Empty when the number is missing or the repo cannot be read. Does not call GitHub.
- replaces: nothing
