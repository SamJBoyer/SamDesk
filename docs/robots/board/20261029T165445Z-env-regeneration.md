# .env regeneration

## Issue

Deleting the worktree `.env` did not stick. The security model no longer uses a `.env` (secrets are 1Password on the host and `/run/secrets` in the container), but the file came back whenever the canvas stack started.

## Change

`source/docker-compose.yml` bind-mounted `source/docker/env.masked` onto `/workspace/.env`. The worktree is already mounted at `/workspace` (`..:/workspace`). When the host path for that inner mount is missing, Docker creates it, which is the repo-root `.env`. That mount and `source/docker/env.masked` are gone. `tests/test_docker_stack.py` rejects both the mount and the placeholder file.

## Notes for future agents

Do not put that bind back. Hiding a checkout `.env` inside the container is what recreates the file.

`docs/robots/ROBOTS.md` was not edited. It still says `/workspace/.env` is an empty mask (`source/docker/env.masked`). `docs/humans/leftovers/secrets.md` and `docs/humans/leftovers/container.md` still describe that mask, including the line that Docker creates an empty `.env` as the mount point. Those sentences are stale.
