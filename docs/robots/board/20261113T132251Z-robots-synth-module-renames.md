# ROBOTS.md synthesized after node renames

## Issue

`docs/robots/ROBOTS.md` still documented pre-rename package folders (`WorkDispatcher`, `Git`, `CloudFactory`, …), module stems (`git_app`, `work_dispatcher_app`, `merge_manager_app`), and costume prose keyed to those names. Board cards `20261113T174700Z-node-names-match-display.md` and `20261113T182100Z-node-module-filenames.md` recorded the code changes but ROBOTS was intentionally left stale until a consolidation pass.

## Change

Updated ROBOTS node catalog bullets, canvas costume/class-hue paragraph, golden node path (`gh_access_app.py`), public API module names (`ticket_dispatcher_app`, `merge_resolver_app`, …), factory folder paths (`CursorCloudFactory` / `CursorRemoteFactory`), and Redis prose (TicketDispatcher, MergeResolver, CursorCloudFactory). Legacy catalog ids remain listed with a note that `canonical_node_name` maps each to PascalCase manifest keys.

## Notes

Root `README.md` was not edited in this pass. Factory internals still use `cloud_factory_*` modules and `CloudFactoryManager` / `CloudRemoteManager` — unchanged in ROBOTS body text where those are implementation names.
