#!/usr/bin/env python3
"""Close tickets whose work already merged, and fail leftover in-progress ones.

Issues #155, #148, #150, and #144 stayed open after their pull requests
merged into ``dev``. GitHub never saw a closing keyword on the default
branch. Every other open ``in-progress`` issue has no run left to point at,
so it goes to ``agent-failed`` and WorkDispatcher can offer it again.

    GH_TOKEN=... python scripts/backfill_issue_lifecycle.py
    GH_TOKEN=... python scripts/backfill_issue_lifecycle.py --dry-run

Re-running is safe: a closed issue stays closed, and an issue already moved
off ``in-progress`` is not touched.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "MegaDesk-Contracts"))

from megadesk_contracts.human_gate import (  # noqa: E402
    LABEL_IN_PROGRESS,
    check_repo,
    list_labeled_issues,
    reconcile_stuck_issues,
    resolve_github_token,
)

# The open in-progress tickets whose pull requests already merged.
CLOSE_COMPLETED = (155, 148, 150, 144)
DEFAULT_REPO = "SamJBoyer/MegaDesk"


def apply(
    owner: str,
    repo: str,
    *,
    api=None,
    dry_run: bool = False,
) -> tuple[int, int] | None:
    """Close ``CLOSE_COMPLETED`` and fail every other open in-progress issue.

    Returns ``None`` when GitHub cannot be listed, so the caller does not
    report a no-op as success.
    """
    ok, issues, err = list_labeled_issues(owner, repo, LABEL_IN_PROGRESS, api=api)
    if not ok:
        print(err or "Failed to list issues", file=sys.stderr)
        return None
    if dry_run:
        open_numbers = {issue.number for issue in issues}
        would_close = [number for number in CLOSE_COMPLETED if number in open_numbers]
        would_fail = sorted(open_numbers - set(CLOSE_COMPLETED))
        print(f"would close {would_close}")
        print(f"would fail {would_fail}")
        return len(would_close), len(would_fail)
    return reconcile_stuck_issues(owner, repo, CLOSE_COMPLETED, api=api)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=DEFAULT_REPO, help="owner/name")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the plan and do not change GitHub",
    )
    args = parser.parse_args(argv)
    if "/" not in args.repo:
        print("--repo must be owner/name", file=sys.stderr)
        return 1
    owner, repo = args.repo.split("/", 1)
    if not resolve_github_token():
        print("GH_TOKEN or GITHUB_TOKEN is not set", file=sys.stderr)
        return 1
    ok, err = check_repo(owner, repo)
    if not ok:
        print(err or "GitHub rejected the repo lookup", file=sys.stderr)
        return 1
    result = apply(owner, repo, dry_run=args.dry_run)
    if result is None:
        return 1
    closed, failed = result
    print(f"closed {closed}; failed {failed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
