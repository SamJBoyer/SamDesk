# Check tunnel secrets with secret_store

## Issue

`python tools/scripts/secret_store.py` with no arguments, and `check` with no names, only used `desktop_secret_names()`: names nodes declare, plus `DESKTOP_SECRETS` (`CURSOR_API_KEY`, `GH_TOKEN`). The `server` container also needs `GITHUB_WEBHOOK_SECRET` and `NGROK_AUTHTOKEN`. Launchers already resolve that pair (`SERVER_SECRETS` in `tools/scripts/stack_env.py`, folded into `COMPOSE_SECRETS`). A bare check could print ok while those two were never read. `up.py` still starts the canvas when the tunnel secret is missing. `check NGROK_AUTHTOKEN` already read a name passed on the command line.

## Change

`tools/scripts/secret_store.py` `default_secret_names()` is `desktop_secret_names()` plus `SERVER_SECRETS`. The status list and a bare `check` use that list. An explicit `check NAME` still reads only the names given. Values are still never printed. `desktop_secret_names()` is unchanged, so the desktop canvas still does not resolve the tunnel pair.

## Notes

`tests/test_secret_store_cli.py` locks the default list to the desktop names union `SERVER_SECRETS`, and checks that a bare `check` reports `GITHUB_WEBHOOK_SECRET` and `NGROK_AUTHTOKEN` the same way as `CURSOR_API_KEY` without printing values.
