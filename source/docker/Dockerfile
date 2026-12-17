# SamDesk operator desktop: the canvas (its Engine runs the Supervisor) on Xvfb, published with Selkies.
#
# The image holds the shared runtime (Python 3.13 venv). Contracts, Canvas, and
# Nodes come from the compose bind-mount of the worktree — discovery reads
# nodes/**/pyproject.toml, so a new node does not rebuild this image.
# Selkies (WebRTC) stays on its own CPython 3.12 venv (pixelflux wheels).
# MachineFactory's sandbox Dockerfile is a different image (agent isolation).
#
# Layer order is the build-time contract: apt and the Selkies venv come before
# COPY requirements.txt. Editing that file reruns only the SamDesk pip install.
# Apt and pip cache mounts live outside the image, so an invalidated RUN reuses
# downloaded debs and wheels instead of fetching them again.

FROM node:22-bookworm-slim AS selkies-web

RUN --mount=type=cache,id=selkies-web-apt,target=/var/cache/apt,sharing=locked \
        --mount=type=cache,id=selkies-web-apt-lists,target=/var/lib/apt/lists,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        git

ARG SELKIES_REF=f71afc5d062cb6d8c7f84b9423aa0b0fb9afcc68
# Drop .git and node_modules before this stage's snapshot. The Ubuntu stage
# copies /src only to pip-install Selkies; a fat COPY layer is what makes
# "exporting layers" sit there for minutes.
RUN --mount=type=cache,id=selkies-web-npm,target=/root/.npm \
    git init /src \
    && git -C /src remote add origin https://github.com/selkies-project/selkies.git \
    && git -C /src fetch --depth 1 origin "${SELKIES_REF}" \
    && git -C /src checkout --detach FETCH_HEAD \
    && cd /src/addons/selkies-web-core \
    && npm install --no-audit --no-fund \
    && npm run build \
    && test -f dist/index.html \
    && mkdir -p /opt/selkies_web \
    && cp -a dist/. /opt/selkies_web/ \
    && rm -rf /src/.git /src/addons/selkies-web-core/node_modules

# Claude Code CLI for ClaudeCodeFactory. Installed here (Node 22 is already in
# this stage), then Node and the install prefix are copied into the Ubuntu
# stage. Bump the pin on purpose; the final stage prints `claude --version`
# and fails the build when it differs.
FROM node:22-bookworm-slim AS claude-cli

ARG CLAUDE_CODE_VERSION=2.1.351
RUN --mount=type=cache,id=claude-cli-npm,target=/root/.npm \
    npm install -g --prefix /opt/claude --no-audit --no-fund \
        "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}"

FROM ubuntu:24.04

ARG CLAUDE_CODE_VERSION=2.1.351

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    DISPLAY=:99 \
    LIBGL_ALWAYS_SOFTWARE=1 \
    GALLIUM_DRIVER=llvmpipe \
    MESA_GL_VERSION_OVERRIDE=3.3 \
    REDIS_URL=redis://127.0.0.1:6379/0 \
    SAMDESK_SCREEN=1920x1080x24 \
    SAMDESK_FILL_DISPLAY=1 \
    SAMDESK_VIEWPORT_DECORATED=0 \
    XDG_RUNTIME_DIR=/tmp \
    PULSE_RUNTIME_PATH=/tmp/pulse \
    PULSE_SERVER=unix:/tmp/pulse/native \
    SELKIES_PORT=8080 \
    SELKIES_MODE=webrtc \
    SELKIES_ENABLE_HTTPS=false \
    SELKIES_ENABLE_BASIC_AUTH=false \
    SELKIES_ENABLE_DUAL_MODE=true \
    SELKIES_USE_CPU=true \
    SELKIES_ENCODER=h264enc \
    SELKIES_ENABLE_RESIZE=true \
    SELKIES_AUDIO_ENABLED=false \
    SELKIES_SECOND_SCREEN=false \
    SELKIES_GAMEPAD_ENABLED=false \
    SELKIES_WEBRTC_UDP_MUX_PORT=15900 \
    SELKIES_WEBRTC_TCP_MUX_PORT=15900 \
    SELKIES_WEBRTC_ICE_LITE=true \
    SELKIES_WEBRTC_PUBLIC_IP=127.0.0.1 \
    SELKIES_WEB_ROOT=/opt/selkies_web \
    SELKIES_BIN=/opt/selkies-venv/bin/selkies

ARG TARGETARCH
RUN case "${TARGETARCH}" in \
      amd64|"") ;; \
      arm64) echo "selkies pixelflux wheels are amd64-only" >&2; exit 1 ;; \
      *) echo "unsupported TARGETARCH=${TARGETARCH}" >&2; exit 1 ;; \
    esac

# One apt transaction. Split updates re-download the Ubuntu indexes (~30MB
# each) because each RUN used to delete the lists. Wheels cover every Python
# dependency, so the image does not install a compiler toolchain.
# Ubuntu's docker image does not enable universe, so skip add-apt-repository.
# deadsnakes publishes CPython 3.13 for noble; Selkies stays on the distro 3.12.
RUN --mount=type=cache,id=samdesk-apt,target=/var/cache/apt,sharing=locked \
        --mount=type=cache,id=samdesk-apt-lists,target=/var/lib/apt/lists,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean \
    && echo 'Binary::apt::APT::Keep-Downloaded-Packages "true";' > /etc/apt/apt.conf.d/keep-cache \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        git \
        sudo \
        procps \
        tini \
        xvfb \
        x11-utils \
        x11-xserver-utils \
        python3 \
        python3-venv \
        pulseaudio \
        redis-server \
        libgl1 \
        libgl1-mesa-dri \
        libglib2.0-0 \
        libx11-6 \
        libx11-xcb1 \
        libxcb-dri3-0 \
        libxext6 \
        libxrender1 \
        libxi6 \
        libxrandr2 \
        libxinerama1 \
        libxcursor1 \
        libxxf86vm1 \
        libxkbcommon0 \
        libxkbcommon-x11-0 \
        libglu1-mesa \
        libxfixes3 \
        libxdamage1 \
        libxtst6 \
        libglx-mesa0 \
        libegl1 \
        libgbm1 \
        libglfw3 \
        libdrm2 \
        libva2 \
        libwayland-server0 \
        libpixman-1-0 \
        libpulse0 \
        libopus0 \
        mesa-utils \
        libx264-164 \
        fonts-dejavu-core \
        fonts-dejavu-extra \
        gnupg \
        openssh-client \
    && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
        | dd of=/usr/share/keyrings/githubcli-archive-keyring.gpg \
    && chmod go+r /usr/share/keyrings/githubcli-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
        > /etc/apt/sources.list.d/github-cli.list \
    && curl -fsSL "https://keyserver.ubuntu.com/pks/lookup?op=get&search=0xF23C5A6CF475977595C89F51BA6932366A755776" \
        | gpg --dearmor -o /usr/share/keyrings/deadsnakes.gpg \
    && echo "deb [signed-by=/usr/share/keyrings/deadsnakes.gpg] https://ppa.launchpadcontent.net/deadsnakes/ppa/ubuntu noble main" \
        > /etc/apt/sources.list.d/deadsnakes.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends gh python3.13 python3.13-venv

COPY --from=selkies-web /src /tmp/selkies
COPY --from=selkies-web /opt/selkies_web /opt/selkies_web
# pixelflux/pcmflux 2.1.0 are not on PyPI. Pin a wheel that exports
# SOFTWARE_ENCODERS and StripeFrame.capture_ns (a3290fd does not).
# selkies_pixelflux_compat.pth covers older wheels if this pin slips.
RUN --mount=type=cache,id=selkies-pip,target=/root/.cache/pip \
    python3 -m venv /opt/selkies-venv \
    && /opt/selkies-venv/bin/pip install --upgrade pip \
    && /opt/selkies-venv/bin/pip install \
        https://github.com/selkies-project/pixelflux/releases/download/fb6c91f/pixelflux-2.1.0-cp312-cp312-manylinux_2_28_x86_64.whl \
        https://github.com/selkies-project/pcmflux/releases/download/a489f79/pcmflux-2.1.0-cp312-cp312-manylinux_2_28_x86_64.whl \
    && python3 -c "from pathlib import Path; p=Path('/tmp/selkies/pyproject.toml'); t=p.read_text(); t=t.replace('cryptography>=50.0.0','cryptography>=44.0.0'); p.write_text(t)" \
    && /opt/selkies-venv/bin/pip install /tmp/selkies \
    && rm -rf /tmp/selkies \
    && test -f /opt/selkies_web/index.html \
    && /opt/selkies-venv/bin/python -c "import pixelflux; assert hasattr(pixelflux, 'SOFTWARE_ENCODERS'); assert hasattr(pixelflux.StripeFrame, 'capture_ns')" \
    && /opt/selkies-venv/bin/selkies --help >/dev/null

# Node.js 22 (runtime for the Claude Code CLI) and the pinned CLI. The CLI runs
# as the non-root `agent` user, never as root and never with /run/secrets.
COPY --from=claude-cli /usr/local/bin/node /usr/local/bin/node
COPY --from=claude-cli /opt/claude /opt/claude
RUN ln -s /opt/claude/bin/claude /usr/local/bin/claude \
    && node --version | grep -q '^v22[.]' \
    && test "$(claude --version | awk '{print $1}')" = "${CLAUDE_CODE_VERSION}" \
    && git --version \
    && gh --version

# `agent` has a home but no sudo and no group that can read /run/secrets (the
# entrypoint also makes that directory root-only). AGENT_WORKDIR is the mount
# point of the agent-work named volume; Docker copies this ownership into the
# volume on first use.
ENV AGENT_WORKDIR=/agent-work
RUN useradd --create-home --uid 1001 --shell /bin/bash agent \
    && mkdir -p "${AGENT_WORKDIR}" \
    && chown agent:agent "${AGENT_WORKDIR}" \
    && chmod 750 "${AGENT_WORKDIR}"

COPY requirements.txt /tmp/samdesk-requirements.txt
RUN --mount=type=cache,id=samdesk-pip,target=/root/.cache/pip \
    python3.13 -m venv /opt/samdesk \
    && /opt/samdesk/bin/pip install --upgrade pip \
    && /opt/samdesk/bin/pip install -r /tmp/samdesk-requirements.txt

ENV PATH="/opt/samdesk/bin:${PATH}" \
    SAMDESK_WORKSPACE=/workspace \
    SAMDESK_SOURCE_ROOT=/workspace/source \
    SAMDESK_PYTHON=/opt/samdesk/bin/python

WORKDIR /workspace

COPY docker/entrypoint.py /usr/local/bin/samdesk-entrypoint.py
COPY docker/splash.py /usr/local/bin/samdesk_splash.py
COPY docker/selkies_pixelflux_compat.py /opt/selkies-venv/lib/python3.12/site-packages/selkies_pixelflux_compat.py
COPY docker/selkies_pixelflux_compat.pth /opt/selkies-venv/lib/python3.12/site-packages/selkies_pixelflux_compat.pth

# Selkies titles the tab "Selkies" and ships no favicon. Stamp samdesk and
# the desktop mark onto the served page after the web root exists.
COPY docker/brand_tab.py docker/samdesk.ico /tmp/samdesk-tab/
RUN python3 /tmp/samdesk-tab/brand_tab.py /opt/selkies_web \
    && rm -rf /tmp/samdesk-tab

EXPOSE 8080 15900 8765

ENTRYPOINT ["tini", "--", "/opt/samdesk/bin/python", "/usr/local/bin/samdesk-entrypoint.py"]
