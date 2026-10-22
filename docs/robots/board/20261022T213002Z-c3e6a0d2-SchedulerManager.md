# SchedulerManager

- module: SchedulerManager.manager
- signature: SchedulerManager.poll_once() -> int
- when: Ingest WORK addressed to this member, hold it, and release ready jobs onto cabled factory sinks. Serial keeps one released job in flight. Parallel forwards every unblocked job. `after` (issue or order id) blocks until that predecessor has a factory outcome. `SCHEDULEQUEUE` / `SCHEDULEJOB` survive a restart.
- replaces: none
