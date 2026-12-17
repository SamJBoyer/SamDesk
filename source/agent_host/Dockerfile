# SamDesk agent-host: runs the Claude Code CLI for ClaudeCodeFactory.
#
# A container of its own so that an agent with a full shell has no path to the
# canvas: no Redis, no MCP server, none of SamDesk's code or secrets. It holds
# Node 22, the pinned CLI, git, gh and a stdlib-only Python runner
# (agent_host/). Nothing from SamDesk is installed here.
#
# Bump the CLI pin on purpose; the build prints `claude --version` and fails
# when it differs. Slot users agent1..agent4 (uids 1101..1104) own the
# workspaces; the runner (root) is the only thing that ever acts as them.

FROM node:22-bookworm-slim AS claude-cli

ARG CLAUDE_CODE_VERSION=2.1.351
RUN --mount=type=cache,id=claude-cli-npm,target=/root/.npm \
    npm install -g --prefix /opt/claude --no-audit --no-fund \
        "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}"

FROM ubuntu:24.04

ARG CLAUDE_CODE_VERSION=2.1.351

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN --mount=type=cache,id=agent-host-apt,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,id=agent-host-apt-lists,target=/var/lib/apt/lists,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl git gnupg iptables openssh-client procps python3 \
    && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
        | dd of=/usr/share/keyrings/githubcli-archive-keyring.gpg \
    && chmod go+r /usr/share/keyrings/githubcli-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
        > /etc/apt/sources.list.d/github-cli.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends gh

COPY --from=claude-cli /usr/local/bin/node /usr/local/bin/node
COPY --from=claude-cli /opt/claude /opt/claude
RUN ln -s /opt/claude/bin/claude /usr/local/bin/claude \
    && node --version | grep -q '^v22[.]' \
    && test "$(claude --version | awk '{print $1}')" = "${CLAUDE_CODE_VERSION}" \
    && git --version \
    && gh --version

# One unprivileged user per concurrent run. No home directory: each run gets a
# fresh HOME under /agent-work/.home/<order_id>.
RUN for n in 1 2 3 4; do \
        useradd --no-create-home --uid "110${n}" --shell /bin/bash "agent${n}"; \
    done

COPY agent_host /opt/agent-host/agent_host
ENV PYTHONPATH=/opt/agent-host \
    AGENT_WORK=/agent-work \
    AGENT_CONTROL=/agent-control \
    AGENT_SECRETS=/run/secrets

WORKDIR /opt/agent-host
ENTRYPOINT ["python3", "-m", "agent_host"]
