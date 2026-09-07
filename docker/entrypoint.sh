#!/usr/bin/env bash
# Start the virtual display, VNC, noVNC, then MegaDesk-Canvas.
# tini (PID 1) forwards SIGTERM here; we tear down children on exit.
set -euo pipefail

DISPLAY="${DISPLAY:-:99}"
export DISPLAY
export LIBGL_ALWAYS_SOFTWARE="${LIBGL_ALWAYS_SOFTWARE:-1}"
export GALLIUM_DRIVER="${GALLIUM_DRIVER:-llvmpipe}"
export MESA_GL_VERSION_OVERRIDE="${MESA_GL_VERSION_OVERRIDE:-3.3}"

SCREEN_WIDTH="${SCREEN_WIDTH:-1920}"
SCREEN_HEIGHT="${SCREEN_HEIGHT:-1080}"
export MEGADESK_VIEWPORT_WIDTH="${MEGADESK_VIEWPORT_WIDTH:-${SCREEN_WIDTH}}"
export MEGADESK_VIEWPORT_HEIGHT="${MEGADESK_VIEWPORT_HEIGHT:-${SCREEN_HEIGHT}}"
export MEGADESK_VIEWPORT_DECORATED="${MEGADESK_VIEWPORT_DECORATED:-0}"
export MEGADESK_FRAME_PACE_MS="${MEGADESK_FRAME_PACE_MS:-33}"

NOVNC_PORT="${NOVNC_PORT:-6080}"
VNC_PORT="${VNC_PORT:-5900}"
REDIS_URL="${REDIS_URL:-redis://redis:6379/0}"
export REDIS_URL

WORKSPACE="${MEGADESK_WORKSPACE:-/workspace}"
CANVAS_DIR="${MEGADESK_CANVAS_ROOT:-${WORKSPACE}/MegaDesk-Canvas}"
PYTHON="${MEGADESK_PYTHON:-/opt/conda/envs/MEGADESK/bin/python}"

mkdir -p "${WORKSPACE}/Graphs" "${WORKSPACE}/Logs"

child_pids=()

cleanup() {
  local pid
  for pid in "${child_pids[@]:-}"; do
    kill -TERM "${pid}" 2>/dev/null || true
  done
  wait 2>/dev/null || true
}
trap cleanup EXIT INT TERM

wait_for_x() {
  local i
  for i in $(seq 1 50); do
    if xdpyinfo -display "${DISPLAY}" >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.1
  done
  echo "error: Xvfb did not become ready on ${DISPLAY}" >&2
  return 1
}

wait_for_redis() {
  "${PYTHON}" - "${REDIS_URL}" <<'PY'
import sys, time
import redis

url = sys.argv[1]
deadline = time.time() + 30
last = None
while time.time() < deadline:
    try:
        if redis.Redis.from_url(url, socket_connect_timeout=1).ping():
            raise SystemExit(0)
    except Exception as exc:  # noqa: BLE001 — wait loop
        last = exc
        time.sleep(0.2)
print(f"error: Redis not reachable at {url}: {last}", file=sys.stderr)
raise SystemExit(1)
PY
}

echo "==> Xvfb ${DISPLAY} ${SCREEN_WIDTH}x${SCREEN_HEIGHT}x24"
Xvfb "${DISPLAY}" -screen 0 "${SCREEN_WIDTH}x${SCREEN_HEIGHT}x24" \
  -ac +extension GLX +render -noreset \
  >/tmp/xvfb.log 2>&1 &
child_pids+=("$!")
wait_for_x
echo "==> Xvfb ready"

if command -v openbox >/dev/null 2>&1; then
  openbox >/tmp/openbox.log 2>&1 &
  child_pids+=("$!")
fi

x11vnc_auth=(-nopw)
if [[ -n "${VNC_PASSWORD:-}" ]]; then
  mkdir -p /tmp/x11vnc
  x11vnc -storepasswd "${VNC_PASSWORD}" /tmp/x11vnc/passwd >/dev/null
  x11vnc_auth=(-rfbauth /tmp/x11vnc/passwd)
fi

echo "==> x11vnc :${VNC_PORT}"
x11vnc -display "${DISPLAY}" -forever -shared -listen 127.0.0.1 \
  -rfbport "${VNC_PORT}" -noxdamage -xkb -repeat \
  -cursor most -pointer_mode 1 -wait 8 -defer 8 \
  "${x11vnc_auth[@]}" \
  >/tmp/x11vnc.log 2>&1 &
child_pids+=("$!")

echo "==> noVNC websocket :${NOVNC_PORT}"
websockify --web=/usr/share/novnc "${NOVNC_PORT}" "127.0.0.1:${VNC_PORT}" \
  >/tmp/novnc.log 2>&1 &
child_pids+=("$!")

echo "==> waiting for Redis ${REDIS_URL}"
wait_for_redis
echo "==> Redis ready"

if [[ ! -x "${PYTHON}" ]]; then
  echo "error: MEGADESK python not found at ${PYTHON}" >&2
  exit 1
fi
if [[ ! -f "${CANVAS_DIR}/main.py" ]]; then
  echo "error: canvas main.py not found at ${CANVAS_DIR}/main.py" >&2
  exit 1
fi

echo "==> MegaDesk-Canvas"
cd "${CANVAS_DIR}"
"${PYTHON}" main.py &
canvas_pid="$!"
child_pids+=("${canvas_pid}")

set +e
wait "${canvas_pid}"
canvas_status=$?
set -e
trap - EXIT INT TERM
cleanup
exit "${canvas_status}"
