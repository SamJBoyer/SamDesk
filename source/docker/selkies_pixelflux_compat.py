"""Bridge Selkies HEAD onto pixelflux 2.1 wheels.

Selkies reads ``pixelflux.SOFTWARE_ENCODERS`` (codec → library) before it
starts capture. The a3290fd 2.1.0 wheel only exports
``SOFTWARE_H264_ENCODER`` (a string). Without this alias the WebRTC and
websocket pipelines crash and the browser stays on a black Xvfb root.

Loaded from a ``.pth`` hook. Ubuntu ships ``/usr/lib/python3.12/sitecustomize.py``,
so a venv ``sitecustomize.py`` never runs.
"""

from __future__ import annotations


def _patch_pixelflux() -> None:
    try:
        import pixelflux
    except Exception:
        return
    if hasattr(pixelflux, "SOFTWARE_ENCODERS"):
        return
    encoder = str(getattr(pixelflux, "SOFTWARE_H264_ENCODER", "x264") or "x264")
    pixelflux.SOFTWARE_ENCODERS = {"h264": encoder}


_patch_pixelflux()
