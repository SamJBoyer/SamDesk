# 553: canvas image and secrets for the Claude factories (#548 wave 1)

## Change

- `source/docker/Dockerfile`: new `claude-cli` stage (node:22-bookworm-slim) installs `@anthropic-ai/claude-code@2.1.351` into `/opt/claude`; the ubuntu stage copies Node 22 and that prefix, links `/usr/local/bin/claude`, and fails the build unless `claude --version` equals `CLAUDE_CODE_VERSION`. `git` and `gh` were already installed (build now also runs `git --version`, `gh --version`). Unprivileged user `agent` (uid 1001). `ENV AGENT_WORKDIR=/agent-work`, owned by `agent`.
- `source/docker-compose.yml`: named volume `agent-work` at `/agent-work` (not the Windows bind mount). `ANTHROPIC_API_KEY` and `CLAUDE_CODE_OAUTH_TOKEN` in the canvas `secrets:` list and the top-level block.
- `tools/scripts/stack_env.py`: both names appended to `CANVAS_SECRETS` (so `COMPOSE_SECRETS`). `secrets.op.env` documents them (default item rule `op://SamDesk/<NAME>/credential`; no explicit line needed).
- `samdesk_contracts.secrets.PLATFORM_SECRETS`: both added, so `scoped_env` withholds them from every back-end that does not declare them, and logs redact them.
- `source/docker/entrypoint.py`: `lock_secrets_dir()` chmods `/run/secrets` to 0700 at start (compose writes the files 0444; the directory mode is what keeps `agent` out). Verified: `agent` gets "Permission denied" reading a file in a 0700 `/run/secrets`.
- `source/requirements.txt`: `anthropic==2.22.0` (latest on PyPI 2026-12-17; `client.beta.agents`, `.environments`, `.sessions` all present, checked in the built image).
- `tests/test_secret_policy.py`: three tests (platform secret + compose delivery, still optional, `sk-ant-` token shapes caught in graphs).

## Both secrets are optional

Compose is handed `""` for a name 1Password lacks, so the stack starts without them. Nothing is baked into the image.

## Auth order (ClaudeCodeFactory, #555, relies on this)

The Claude CLI prefers `ANTHROPIC_API_KEY` over `CLAUDE_CODE_OAUTH_TOKEN` when both are in its environment. That silently bills API tokens instead of the subscription. So the ClaudeCodeFactory runtime must build the `agent` child environment from scratch and set only `CLAUDE_CODE_OAUTH_TOKEN` and `GH_TOKEN`; never pass `ANTHROPIC_API_KEY` (or `ANTHROPIC_AUTH_TOKEN`) to the CLI. It should refuse to launch when the OAuth token is empty rather than fall through to the API key. ClaudeCloudFactory is the only consumer of `ANTHROPIC_API_KEY`. A node declaring either name in `secrets.yaml` gets it from `get_secret`; `scoped_env` strips both from nodes that do not declare them.

## Making the OAuth token

On a computer logged in to Claude with the subscription: `claude setup-token`, copy the printed token, store it in the 1Password `SamDesk` vault as an item named `CLAUDE_CODE_OAUTH_TOKEN` (field `credential`). `python tools/scripts/secret_store.py check` confirms it reads. `ANTHROPIC_API_KEY` comes from the Console, same item layout.

## Verified

Image built from this worktree (tagged and removed): `claude --version` 2.1.351, Node v22, gh, git, `agent` writes `/agent-work`, anthropic 2.22.0 has the three beta resources. `docker compose config` accepts the file. `tests/test_secret_policy.py`, `test_docker_stack.py`, `test_secrets.py`, `test_secret_store_cli.py`, `test_redaction.py` pass. `up.py` was not run (the owner's stack is live); the existing `/run/secrets`-as-files path is unchanged apart from the directory mode.

## Notes

- A container keeps the secrets it was created with; recreate the canvas (`up.py`) after adding either item.
- The `agent-work` volume takes `agent` ownership from the image on first creation; a volume created earlier by hand needs a `chown`.
