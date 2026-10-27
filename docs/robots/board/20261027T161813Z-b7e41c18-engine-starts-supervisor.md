# engine starts the supervisor process

Task note, not a function card. Do not merge it into `ROBOTS.md`.

**Issue.** The SamDesk Engine paragraph in `docs/humans/HUMANS.md` said the engine starts the Supervisor, which could be read as the Supervisor panel.

**Change.** The sentence now says launch starts the Supervisor process before any panel is built, and that the Supervisor panel is the view of that process. `main()` calls `engine.start_services()` with `start_supervisor=True` before `boot()` builds panels. `SupervisorPanel.build` only draws and polls. Its "start be" button can call `ensure_supervisor_running()` later if the process is down.
