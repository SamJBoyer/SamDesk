#!/usr/bin/env python3
"""Close or fail issues linked from a pull request that just closed.

GitHub only acts on ``Closes #N`` when the pull merges into the default
branch. Agent pulls merge into ``dev``, so this script is what actually
closes the issue. The workflow checks out the base branch and passes the
pull body in the environment. The body is data: it is parsed, never executed.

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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "MegaDesk-Contracts"))

from megadesk_contracts.human_gate import apply_pull_lifecycle  # noqa: E402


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
    print(f"closed {closed} issue(s); merged={merged}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
