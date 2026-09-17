# MegaDesk operator desktop: Canvas + Supervisor on Xvfb, published with Selkies.
#
# This image COPYs the worktree and editable-installs packages.
# Selkies (WebRTC) needs CPython 3.12 wheels; MegaDesk stays on conda 3.13.
# MachineFactory's sandbox Dockerfile is a different image (agent isolation).

FROM node:22-bookworm-slim AS selkies-web

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        git \
    && rm -rf /var/lib/apt/lists/*

ARG SELKIES_REF=f71afc5d062cb6d8c7f84b9423aa0b0fb9afcc68
RUN git init /src \
    && git -C /src remote add origin https://github.com/selkies-project/selkies.git \
    && git -C /src fetch --depth 1 origin "${SELKIES_REF}" \
    && git -C /src checkout --detach FETCH_HEAD \
    && cd /src/addons/selkies-web-core \
    && npm install \
    && npm run build \
    && test -f dist/index.html \
    && mkdir -p /opt/selkies_web \
    && cp -a dist/. /opt/selkies_web/

FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    CONDA_DIR=/opt/conda \
    ENV_NAME=MEGADESK \
    DISPLAY=:99 \
    LIBGL_ALWAYS_SOFTWARE=1 \
    GALLIUM_DRIVER=llvmpipe \
    MESA_GL_VERSION_OVERRIDE=3.3 \
    REDIS_URL=redis://redis:6379/0 \
    MEGADESK_SCREEN=1920x1080x24 \
    MEGADESK_FILL_DISPLAY=1 \
    MEGADESK_VIEWPORT_DECORATED=0 \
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
    SELKIES_WEBRTC_UDP_MUX_PORT=59000 \
    SELKIES_WEBRTC_TCP_MUX_PORT=59000 \
    SELKIES_WEBRTC_ICE_LITE=true \
    SELKIES_WEBRTC_PUBLIC_IP=127.0.0.1 \
    SELKIES_WEB_ROOT=/opt/selkies_web \
    SELKIES_BIN=/opt/selkies-venv/bin/selkies

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        git \
        sudo \
        build-essential \
        procps \
        tini \
        xvfb \
        x11-utils \
        x11-xserver-utils \
        python3 \
        python3-venv \
        python3-pip \
        pulseaudio \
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
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
        | dd of=/usr/share/keyrings/githubcli-archive-keyring.gpg \
    && chmod go+r /usr/share/keyrings/githubcli-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
        > /etc/apt/sources.list.d/github-cli.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends gh \
    && rm -rf /var/lib/apt/lists/*

ARG TARGETARCH
RUN case "${TARGETARCH}" in \
      amd64|"") MF_ARCH=x86_64 ;; \
      arm64) echo "selkies pixelflux wheels are amd64-only" >&2; exit 1 ;; \
      *) echo "unsupported TARGETARCH=${TARGETARCH}" >&2; exit 1 ;; \
    esac \
    && curl -fsSL -o /tmp/miniforge.sh \
        "https://github.com/conda-forge/miniforge/releases/latest/download/Miniforge3-Linux-${MF_ARCH}.sh" \
    && bash /tmp/miniforge.sh -b -p "${CONDA_DIR}" \
    && rm -f /tmp/miniforge.sh \
    && "${CONDA_DIR}/bin/conda" config --system --set auto_activate false \
    && "${CONDA_DIR}/bin/conda" create -y -n "${ENV_NAME}" python=3.13 \
    && "${CONDA_DIR}/bin/conda" clean -afy \
    && chmod -R a+rX "${CONDA_DIR}"

RUN "${CONDA_DIR}/envs/${ENV_NAME}/bin/python" -m pip install --no-cache-dir \
        --upgrade pip setuptools wheel \
    && "${CONDA_DIR}/envs/${ENV_NAME}/bin/python" -m pip install --no-cache-dir \
        "dearpygui>=2.0" \
        "redis>=5.0.0" \
        "cursor-sdk>=0.1.0"

COPY --from=selkies-web /src /tmp/selkies
COPY --from=selkies-web /opt/selkies_web /opt/selkies_web
# pixelflux/pcmflux 2.1.0 are not on PyPI. Pin a wheel that exports
# SOFTWARE_ENCODERS and StripeFrame.capture_ns (a3290fd does not).
# selkies_pixelflux_compat.pth covers older wheels if this pin slips.
RUN python3 -m venv /opt/selkies-venv \
    && /opt/selkies-venv/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/selkies-venv/bin/pip install --no-cache-dir \
        https://github.com/selkies-project/pixelflux/releases/download/fb6c91f/pixelflux-2.1.0-cp312-cp312-manylinux_2_28_x86_64.whl \
        https://github.com/selkies-project/pcmflux/releases/download/a489f79/pcmflux-2.1.0-cp312-cp312-manylinux_2_28_x86_64.whl \
    && python3 -c "from pathlib import Path; p=Path('/tmp/selkies/pyproject.toml'); t=p.read_text(); t=t.replace('cryptography>=50.0.0','cryptography>=44.0.0'); p.write_text(t)" \
    && /opt/selkies-venv/bin/pip install --no-cache-dir /tmp/selkies \
    && rm -rf /tmp/selkies \
    && test -f /opt/selkies_web/index.html \
    && /opt/selkies-venv/bin/python -c "import pixelflux; assert hasattr(pixelflux, 'SOFTWARE_ENCODERS'); assert hasattr(pixelflux.StripeFrame, 'capture_ns')" \
    && /opt/selkies-venv/bin/selkies --help >/dev/null

ENV PATH="/opt/conda/envs/MEGADESK/bin:/opt/conda/bin:${PATH}" \
    CONDA_PREFIX=/opt/conda/envs/MEGADESK \
    CONDA_DEFAULT_ENV=MEGADESK \
    MEGADESK_WORKSPACE=/workspace \
    MEGADESK_CANVAS_ROOT=/workspace/MegaDesk-Canvas \
    MEGADESK_PYTHON=/opt/conda/envs/MEGADESK/bin/python

WORKDIR /workspace

COPY MegaDesk-Contracts /workspace/MegaDesk-Contracts
COPY MegaDesk-Canvas /workspace/MegaDesk-Canvas
COPY Nodes /workspace/Nodes
COPY scripts /workspace/scripts
COPY Graphs/default.json /workspace/Graphs/default.json
COPY docker/entrypoint.py /usr/local/bin/megadesk-entrypoint.py
COPY docker/selkies_pixelflux_compat.py /opt/selkies-venv/lib/python3.12/site-packages/selkies_pixelflux_compat.py
COPY docker/selkies_pixelflux_compat.pth /opt/selkies-venv/lib/python3.12/site-packages/selkies_pixelflux_compat.pth

RUN python -m pip install -e /workspace/MegaDesk-Contracts \
    && python -m pip install -e /workspace/MegaDesk-Canvas \
    && python -m pip install -e /workspace/Nodes/HumanGates/WorkDispatcher \
    && python -m pip install -e /workspace/Nodes/HumanGates/AutoIntegrate \
    && python -m pip install -e /workspace/Nodes/PRManager \
    && python -m pip install -e "/workspace/Nodes/Factory/CloudFactory[canvas]" \
    && python -m pip install -e /workspace/Nodes/Demo \
    && python -m pip install -e /workspace/Nodes/Git \
    && python -m pip install -e /workspace/Nodes/Pulse \
    && python -m pip install -e /workspace/Nodes/Agent \
    && mkdir -p /workspace/Graphs /workspace/Logs \
    && /opt/selkies-venv/bin/python -c "import pixelflux; assert hasattr(pixelflux, 'SOFTWARE_ENCODERS'); assert hasattr(pixelflux.StripeFrame, 'capture_ns')"

EXPOSE 8080 59000

ENTRYPOINT ["tini", "--", "/opt/conda/envs/MEGADESK/bin/python", "/usr/local/bin/megadesk-entrypoint.py"]
