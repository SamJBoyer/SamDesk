Status (2026-11-13): fixed in tree. Verified by reading `source/docker/Dockerfile`: Selkies is pinned by `SELKIES_REF` (line 24), the `fb6c91f` pixelflux wheel is installed with a build-time assert for `SOFTWARE_ENCODERS` and `StripeFrame.capture_ns` (lines 155-168), and the compat module and `.pth` are copied into the venv (185-186). `tests/test_selkies_pixelflux_compat.py` covers the alias. Not verified by rebuilding the image or opening a stream.

# Selkies stream stays black: pixelflux missing SOFTWARE_ENCODERS

Found 2026-09-17. Canvas process and Xvfb were healthy; the browser at
http://127.0.0.1:8082 stayed true-black.

## Symptoms

- Compose `canvas` is healthy (`main.py` + Selkies HTTP both up).
- X11 has `SAMDESK  ·  infinite canvas` at the display size.
- `/tmp/selkies.log` on connect:

  `AttributeError: module 'pixelflux' has no attribute 'SOFTWARE_ENCODERS'`

  Hint: `Did you mean: 'SOFTWARE_H264_ENCODER'?`

- ICE and the peer connection succeed. Capture never starts, so the
  client keeps the Xvfb root (true black).

## Cause

`docker/Dockerfile` clones Selkies at HEAD and pins pixelflux
`a3290fd` / 2.1.0. Current Selkies calls `pixelflux.SOFTWARE_ENCODERS`
(a codec→library dict) in `settings.software_encoders()` before
`apply_common_capture_settings` finishes. That wheel only exports
`SOFTWARE_H264_ENCODER` (`"x264"`). Both WebRTC and the websocket
fallback hit this because `SELKIES_USE_CPU=true`.

After that alias, capture still failed:

  `'builtins.StripeFrame' object has no attribute 'capture_ns'`

The same old wheel's StripeFrame is missing fields current Selkies reads.

## Fix in tree

- Pin Selkies to `SELKIES_REF` and pixelflux to the `fb6c91f` wheel
  (has `SOFTWARE_ENCODERS` and `StripeFrame.capture_ns`).
- `docker/selkies_pixelflux_compat.py` plus a `.pth` hook still aliases
  `SOFTWARE_ENCODERS` if a wheel only has `SOFTWARE_H264_ENCODER`.
  A venv `sitecustomize.py` does not run — Ubuntu already ships one
  at `/usr/lib/python3.12/sitecustomize.py`.
