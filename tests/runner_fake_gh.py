"""A graph runner whose GitHub is ``FakeGh``: ``python runner_fake_gh.py --graph <name>``.

The Supervisor starts a runner as a child process, so a test cannot reach into
it with ``monkeypatch``. This wrapper installs the canned GitHub
(``samdesk_canvas.testing.FakeGh``) in the runner's own process and then runs
the real runner module unchanged. Tests point the Supervisor's runner command
at it (``runner_stack.supervisor.runners.command``).

The canned issues come from the environment the Supervisor passes on,
``SAMDESK_TEST_GH_ISSUES``: a JSON list of ``{"number", "title", "body"}``.
"""

from __future__ import annotations

import json
import os
import runpy

import samdesk_contracts.human_gate as human_gate
from samdesk_canvas.testing import FakeGh

ENV_ISSUES = "SAMDESK_TEST_GH_ISSUES"


def main() -> None:
    gh = FakeGh()
    for issue in json.loads(os.environ.get(ENV_ISSUES) or "[]"):
        gh.add_issue(int(issue["number"]), str(issue["title"]), str(issue.get("body") or ""))
    human_gate.github_request = gh
    runpy.run_module("samdesk_runtime.runner", run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
