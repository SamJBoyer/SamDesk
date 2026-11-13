# Node module filenames match package folders

## Issue

After PascalCase renames (`MergeResolver`, `TicketDispatcher`, `GhAccessNode`, …), setuptools modules still used legacy stems (`merge_manager_*`, `work_dispatcher_*`, `git_*`, …). That made paths like `MergeResolver/merge_manager.py` look abandoned.

## Change

Renamed entry modules and test files to snake_case forms of the folder names:

| Package | Modules |
| --- | --- |
| MergeResolver | `merge_resolver_{app,node}.py` |
| TicketDispatcher | `ticket_dispatcher_{app,node}.py` |
| GhAccessNode | `gh_access_{app,node}.py` |
| IssueBuilder | `issue_builder_{app,node}.py` |
| Webhook | `webhook_{app,node}.py` |
| PRNumber | `pr_number_{app,node}.py` (helper `pull_number()` unchanged) |

Updated `pyproject.toml` `py-modules`, entry targets, and pip `name` fields. Tests and `icons.py` drawer names (`_merge_resolver`, `_ticket_dispatcher`, `_gh_access`, `_issue_builder`) follow. Golden path in `docs/policies/node-style.md` points at `gh_access_app.py`.

Catalog ids in `chrome._NODE_ALIASES` (`merge_manager`, `work_dispatcher`, `git`, …) are unchanged so old graphs and `drop("git")` keep working.

## Notes

`CursorCloudFactory` / `CursorRemoteFactory` still use `cloud_factory_*`, `cloud_remote_*`, and `CloudFactoryManager` / `CloudRemoteManager` packages — not touched here.

`docs/robots/ROBOTS.md` and root `README.md` were not edited. `pytest tests/test_wire_contract.py tests/test_gate_public_api.py tests/test_parameters.py tests/test_cloud_base_branch.py` passed on the host.
