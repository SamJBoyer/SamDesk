# CloudRemote session logger names

Task note, not a function card.

**Issue.** CloudRemote subclasses CloudFactory. Lines in `cloud_remote.md` were tagged `cloud_factory.runtime`, and startup was `cloud_factory.manager: CloudRemoteManager up`.

**Change.** The manager logger is `{group}.manager`. The runtime logger is `CursorCloudFactory.log_name`, which `CursorRemoteFactory` sets to `cloud_remote.runtime`. `Transcript` uses that name. An empty ref logs the chosen base branch on the same logger.

- module: CloudFactoryManager.manager, CloudFactoryManager.runtime, CloudFactoryManager.transcript, CloudRemoteManager.runtime
- signature: unchanged (`Transcript` still takes the factory; `cloud_launch_options` takes an optional `logger`)
- when: A CloudRemote process logs as `cloud_remote.manager` and `cloud_remote.runtime`. CloudFactory stays `cloud_factory.manager` and `cloud_factory.runtime`. Supervisor still files each process's stdout in that node's session log.

`docs/robots/ROBOTS.md` still says live lines are `cloud_factory.runtime` and that CloudRemote lines land in `cloud_remote.md` without naming `cloud_remote.runtime`. A synthesis issue should fold this card in.
