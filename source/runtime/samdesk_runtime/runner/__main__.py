"""``python -m samdesk_runtime.runner --graph <name>``."""

import sys

from samdesk_runtime.runner.process import main

if __name__ == "__main__":
    sys.exit(main())
