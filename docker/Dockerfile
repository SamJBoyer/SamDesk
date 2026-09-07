# MegaDesk operator desktop: Canvas + Supervisor on Xvfb, published with noVNC.
#
# X11 / conda MEGADESK layer stays aligned with .cursor/Dockerfile (Cloud Agent
# host). This image COPYs the worktree and editable-installs packages; the
# Cloud Agent image does not — Cursor clones into /workspace later.
#
# MachineFactory's sandbox Dockerfile is a different image (agent isolation).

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
    REDIS_URL=redis://redis:6379/0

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
        x11vnc \
        x11-xserver-utils \
        novnc \
        websockify \
        openbox \
        libgl1 \
        libgl1-mesa-dri \
        libglib2.0-0 \
        libx11-6 \
        libx11-xcb1 \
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
        fonts-dejavu-core \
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
      arm64) MF_ARCH=aarch64 ;; \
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

ENV PATH="/opt/conda/envs/MEGADESK/bin:/opt/conda/bin:${PATH}" \
    CONDA_PREFIX=/opt/conda/envs/MEGADESK \
    CONDA_DEFAULT_ENV=MEGADESK \
    MEGADESK_WORKSPACE=/workspace \
    MEGADESK_CANVAS_ROOT=/workspace/MegaDesk-Canvas

WORKDIR /workspace

COPY MegaDesk-Contracts /workspace/MegaDesk-Contracts
COPY MegaDesk-Canvas /workspace/MegaDesk-Canvas
COPY Nodes /workspace/Nodes
COPY scripts /workspace/scripts
COPY Graphs/default.json /workspace/Graphs/default.json
COPY docker/entrypoint.sh /usr/local/bin/megadesk-entrypoint
COPY docker/novnc-index.html /usr/share/novnc/index.html
COPY docker/novnc-index.html /usr/share/novnc/vnc.html

RUN sed -i 's/\r$//' /usr/local/bin/megadesk-entrypoint \
    && chmod 0755 /usr/local/bin/megadesk-entrypoint \
    && python /workspace/scripts/refresh_contracts.py \
    && python /workspace/scripts/refresh_nodes.py \
    && mkdir -p /workspace/Graphs /workspace/Logs

EXPOSE 6080

ENTRYPOINT ["tini", "--", "/usr/local/bin/megadesk-entrypoint"]
