# No TARGET leaves the work ref empty

## Issue

Follow-up to #419 / PR #423 (cable multiplexer, #413). In WORK_ORDER mode with no TARGET cable, TicketDispatcher wrote the repository's GitHub default branch (`check_repo`'s `default_branch`) into the work order's `ref`. Before #423 that field was empty, and CursorCloudFactory chose the base branch itself: the first remote head among `dev`, `agents`, `master`, and `main` (`choose_base_branch` in `source/nodes/CursorCloudFactory/CloudFactoryManager/runtime.py`). This repo's default branch is `main` while work lands on `dev`, so an un-cabled dispatcher sent agents to the wrong branch. A non-empty `ref` also changes how the factory treats the order (an explicit ref is used as given and is not probed; a ref outside those four names is a fix on an existing branch).

## Change

- No TARGET cable, or a blank one, leaves `ref` off the WORK hash, the same as before #423. A cabled, non-blank TARGET is still `ref`.
- `GitHubResult.default_branch` and the copy in `check_repo` are gone. Nothing else read them. `FakeGh.default_branch` stays on the fake repo object so a test can set GitHub's default to `trunk` or `main` and assert the order does not copy it.
- The resting status line in WORK_ORDER mode without a TARGET is `WORK_ORDER mode · factory picks the branch`. It does not name a branch the order will not use. A cabled branch still reads `WORK_ORDER mode · <branch>`.
- `API.md` (`SEND_TICKET`), `README.md`, and the TARGET sink description say a missing TARGET leaves the ref empty and the factory chooses the base branch.

## Notes

`docs/robots/ROBOTS.md` was not edited. It still describes TicketDispatcher as publishing WHATWHY and does not mention this ref rule.

A full `pytest` run passed 1401 tests and skipped 1. The same two supervisor timing tests that time out inside a long run (`test_canvas_log_stays_when_running_process_exits`, `test_send_starts_the_supervisor_on_a_worker`) failed there and passed on their own. They do not touch this node.
