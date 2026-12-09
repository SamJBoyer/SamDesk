# A viewer's design command and the action after it can reach the runner out of order

Found 2026-12-07 while moving the canvas tests onto runners (#507).

`samdesk_ui.runner_view.RunnerLink` sends requests on two serial workers: one
for design commands (`RUNNER:DESIGN`), one for actions (`RUNNER:ACTION`). Each
queue keeps its own order, but nothing orders one queue against the other.

What goes wrong: the human draws a cable and at once presses a button that
uses it. For example, GhAccessNode → IssueSelector's REPO, then POLL_REMOTE or a
WHEN pulse. The poll can reach the runner before the `connect` has been applied,
so the board polls with no repo and says so. A second press works.

How the tests avoid it: `tests/conftest.py::wire_pins` calls `harness.settle()`
after each cable, and the board tests wait until the runner's model has the
repo before polling. A person clicking at human speed rarely hits it.

Possible fixes:

- one worker for both families, so requests go out in the order they were made;
- or have an action carry the design `rev` it was made against, and let the
  runner hold it until that rev is applied (the protocol already has
  `expected_rev` for design commands).

Related: the MCP follow-up (#492, out of scope) needs synchronous replies
anyway, and should send through the same ordered path.
