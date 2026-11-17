# `preview.py` cannot capture the stream from the host without Playwright

Found 2026-11-17 while checking the MCP demo on the live canvas.

`tools/scripts/preview.py --source auto` from the repo root on Windows falls back to `_x11_png_docker()` when Playwright is not installed. That fallback runs `docker compose exec -T canvas python /workspace/scripts/preview.py ...`, and it fails twice:

- `docker compose` is run from the repo root with no `-f source/docker-compose.yml`, so it answers `no configuration file provided: not found`.
- The script path is stale. Scripts moved to `tools/scripts/`, so the right path is `/workspace/tools/scripts/preview.py`. The image's interpreter is `/opt/samdesk/bin/python`.

Workaround that works today:

```
docker exec samdesk-canvas /opt/samdesk/bin/python /workspace/tools/scripts/preview.py --source x11 --out /tmp/live.png
docker cp samdesk-canvas:/tmp/live.png output/live.png
```

Fix: pass the compose file (or use `docker exec samdesk-canvas`), and point at `/workspace/tools/scripts/preview.py` with `/opt/samdesk/bin/python`.
