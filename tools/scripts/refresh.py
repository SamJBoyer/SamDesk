#!/usr/bin/env python3
"""Stop the operator stack, then build and start it again.

    python scripts/refresh.py

Same as ``scripts/down.py`` followed by ``scripts/up.py``. Use this when
secrets, folder grants, or image layers need to match what ``stack_env.py``
would apply on a clean start.
"""

from __future__ import annotations

import down
import up


def main() -> int:
    code = down.main()
    if code != 0:
        return code
    return up.main()


if __name__ == "__main__":
    raise SystemExit(main())
