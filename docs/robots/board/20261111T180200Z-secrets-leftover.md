# Secrets leftover merged into ROBOTS.md

## Issue

`docs/humans/leftovers/secrets.md` still described host secrets and folder grants. Most of that text was already in `docs/robots/ROBOTS.md`. A few facts were only in the leftover, and a few of its claims no longer match the code.

## Change

Checked the leftover against `samdesk_contracts.secrets`, `folders`, `secret_store`, `onepassword`, `tools/scripts/stack_env.py`, `source/docker-compose.yml`, and `tests/test_secret_policy.py`. Merged the still-true unique points into the Host secrets section of `docs/robots/ROBOTS.md`, then deleted the leftover.

Lifted into ROBOTS.md: the trust rule for graphs and untrusted text, `BeSpec(secrets=load_secret_names(...))`, the `PLATFORM_SECRETS` list and credential-name segments, alias values rewritten onto the declared name, `REDIS_URL` passing through `scoped_env`, the 8-character and transformed-value redaction limits, `source/secrets.op.env` (the old "worktree root" path was wrong), the 15-second `op read` timeout, `keyring` staying off the canvas image, config-folder paths, the grant name pattern and `SAMDESK_FOLDERS` shape, `FolderGrant.within` errors, desktop read-only versus the container mount, no catalog FOLDER sink yet, and `SCOPE_ROOT` / `PR_SCOPE_ROOT` not being grants.

Left out: the masked `/workspace/.env` (`docker/env.masked` is gone; compose does not mount a `.env`), "compose reads `.env.example`" (there is no `env_file` and no `.env.example`), and "the node UI shows only whether a secret is set" (no face does that).

Docstrings that named `docs/humans/secrets.md` now point at `docs/robots/ROBOTS.md` (Host secrets). `docs/humans/design.md` has the same pointer change.

## Notes

`up.py` does not force a new container when only a secret value changed. Compose recreates a service when its config changed. `launch.py` leaves an already-running canvas in place.
