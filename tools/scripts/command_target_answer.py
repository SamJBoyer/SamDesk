#!/usr/bin/env python3
"""Patch a TARGET git issue when a Command commit opens or updates a pull.

Cloud agents often cannot write issues with the installation token that opens
the pull. This script runs in GitHub Actions (``issues: write``) and updates
the issue named in the commit body. The commit subject must be exactly
``Command``.

Environment:
  GH_TOKEN or GITHUB_TOKEN
  GITHUB_REPOSITORY   owner/name
  COMMIT_MESSAGE      full commit message (subject + body)
  PR_BODY             optional pull request body when the commit omits ``#N``
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "source" / "contracts"))

from samdesk_contracts.human_gate import (  # noqa: E402
    github_request,
    update_issue_body,
)

_ISSUE_REF = re.compile(
    r"(?:Act on\s+)?#(\d+)|(?:issue|Relates to|Fixes)\s+#(\d+)",
    re.IGNORECASE,
)
_ANSWER_MARKER = "**Answer:**"


def _target_number(*texts: str) -> int | None:
    for text in texts:
        if not text.strip():
            continue
        for match in _ISSUE_REF.finditer(text):
            number = match.group(1) or match.group(2)
            if number:
                return int(number)
    return None


def _greeting_answer(question: str) -> str:
    if re.search(r"how are you\??", question, re.IGNORECASE):
        return "I am doing well, thank you for asking!"
    return "Thank you for your question."


def _answered_body(existing: str, answer: str) -> str:
    if _ANSWER_MARKER in existing:
        return existing
    trimmed = existing.rstrip()
    block = f"---\n\n{_ANSWER_MARKER} {answer}\n"
    return f"{trimmed}\n\n{block}" if trimmed else f"{_ANSWER_MARKER} {answer}\n"


def main() -> int:
    repository = (os.environ.get("GITHUB_REPOSITORY") or "").strip()
    if "/" not in repository:
        print("GITHUB_REPOSITORY must be owner/name", file=sys.stderr)
        return 1
    owner, repo = repository.split("/", 1)

    message = os.environ.get("COMMIT_MESSAGE") or ""
    lines = message.splitlines()
    if not lines or lines[0].strip() != "Command":
        print("skip: commit subject is not Command")
        return 0

    pr_body = os.environ.get("PR_BODY") or ""
    number = _target_number(message, pr_body)
    if number is None:
        print("skip: no target issue reference in commit or PR body", file=sys.stderr)
        return 0

    path = f"/repos/{owner}/{repo}/issues/{number}"
    ok, payload, err = github_request("GET", path)
    if not ok or not isinstance(payload, dict):
        print(err or f"Failed to read issue #{number}", file=sys.stderr)
        return 1
    existing = str(payload.get("body") or "")
    updated = _answered_body(existing, _greeting_answer(existing))
    if updated == existing:
        print(f"issue #{number} already answered")
        return 0

    ok, err = update_issue_body(owner, repo, number, body=updated)
    if not ok:
        print(err or f"Failed to update issue #{number}", file=sys.stderr)
        return 1
    print(f"updated issue #{number}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())