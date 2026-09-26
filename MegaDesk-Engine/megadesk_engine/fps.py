"""Frame-rate monitor for the engine loop.

Samples the real gap between frames. Once that gap totals a second, logs the
rate. A frame that runs past the refresh budget is a dropped frame and raises
one alert for that second.
"""

from __future__ import annotations

import logging

log = logging.getLogger("megadesk.engine")

FPS_TAG = "engine::fps"

TARGET_HZ = 60.0
# A frame longer than this multiple of the budget missed a refresh.
DROP_MULTIPLE = 1.5
_REPORT_S = 1.0
# Summing 1/60 sixty times lands a hair under 1. Treat that as a full second.
_REPORT_SLOP_S = 1e-4


def target_hz(pace_seconds: float) -> float:
    """Refresh rate the monitor budgets for.

    An explicit frame pace (``MEGADESK_FRAME_PACE_MS``) is the budget. Without
    one, the monitor watches for a 60 Hz refresh.
    """
    pace = float(pace_seconds)
    if pace <= 0:
        return TARGET_HZ
    return 1.0 / pace


class FpsMonitor:
    """Counts frames, logs once a second, and alerts when frames are dropped."""

    def __init__(
        self,
        *,
        target_hz: float = TARGET_HZ,
        logger: logging.Logger | None = None,
    ) -> None:
        hz = float(target_hz)
        if hz <= 0:
            hz = TARGET_HZ
        self._budget = 1.0 / hz
        self._log = logger if logger is not None else log
        self.fps = 0
        self.alert = False
        self._frames = 0
        self._elapsed = 0.0
        self._dropped = 0
        self._alerted = False

    def reset(self) -> None:
        self.fps = 0
        self.alert = False
        self._frames = 0
        self._elapsed = 0.0
        self._dropped = 0
        self._alerted = False

    def sample(self, elapsed: float) -> None:
        """Record one frame that took ``elapsed`` seconds."""
        elapsed = max(0.0, float(elapsed))
        self._frames += 1
        self._elapsed += elapsed
        missed = self._missed(elapsed)
        if missed:
            self._dropped += missed
            self.alert = True
            if not self._alerted:
                self._alerted = True
                self._log.warning("%s", _alert_text(missed))
        if self._elapsed + _REPORT_SLOP_S < _REPORT_S:
            return
        self.fps = int(round(self._frames / self._elapsed))
        self._log.info("fps %d", self.fps)
        had_drop = self._dropped > 0
        self._frames = 0
        self._dropped = 0
        self._elapsed = 0.0
        self._alerted = False
        if not had_drop:
            self.alert = False

    def _missed(self, elapsed: float) -> int:
        if elapsed <= self._budget * DROP_MULTIPLE:
            return 0
        return max(int(elapsed / self._budget) - 1, 1)


def _alert_text(missed: int) -> str:
    unit = "frame" if missed == 1 else "frames"
    return f"alert: dropped {missed} {unit}"
