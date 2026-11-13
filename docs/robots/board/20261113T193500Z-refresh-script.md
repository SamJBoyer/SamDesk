# refresh operator script

## What changed

`tools/scripts/refresh.py` runs `down.main()` then `up.main()` so the stack can
be recycled without invoking two scripts by hand.

## Usage

From the repo: `python tools/scripts/refresh.py`
