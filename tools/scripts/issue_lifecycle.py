#!/usr/bin/env python3
"""Close the issues linked from a pull request that just merged.

GitHub only acts on ``Closes #N`` when the pull merges into the default
branch. Agent pulls merge into ``dev``, so this script is what actually
closes the issue. A pull closed without merging changes nothing. The
workflow checks out the base branch and passes the pull body in the
environment. The body is data: it is parsed, never executed. Exits non-zero
when a linked issue could not be closed, so the workflow run goes red.

Environment:
  GH_TOKEN or GITHUB_TOKEN
  GITHUB_REPOSITORY   owner/name
  PR_MERGED           true / false
  PR_BODY             pull request body
  PR_MERGE_SHA        merge commit, noted on each closed issue
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "source" / "SamDesk-Contracts"))

from samdesk_contracts.human_gate import (  # noqa: E402
    apply_pull_lifecycle,
    closing_issue_numbers,
)


def main() -> int:
    repository = (os.environ.get("GITHUB_REPOSITORY") or "").strip()
    if "/" not in repository:
        print("GITHUB_REPOSITORY must be owner/name", file=sys.stderr)
        return 1
    owner, repo = repository.split("/", 1)
    merged = (os.environ.get("PR_MERGED") or "").strip().lower() == "true"
    body = os.environ.get("PR_BODY") or ""
    commit = (os.environ.get("PR_MERGE_SHA") or "").strip()
    closed = apply_pull_lifecycle(owner, repo, body, merged=merged, commit=commit)
    linked = len(closing_issue_numbers(body)) if merged else 0
    print(f"closed {closed} of {linked} linked issue(s); merged={merged}")
    if closed < linked:
        print(f"{linked - closed} linked issue(s) could not be closed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
