"""Frame-rate monitor for the engine loop.

Samples the real gap between frames. Once that gap totals a second, records
the rate. A frame that runs past the refresh budget is a dropped frame and
raises one alert for that second.

The report is ``metrics/perf/fps.log`` (or ``$SAMDESK_LOGS_ROOT/perf/fps.log``).
It is not written to the session log. One file is shared by every session. A
line a second is about 3 MB a day, so once the file passes a megabyte the
oldest half is dropped.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from samdesk_contracts.paths import resolve_logs_root

FPS_TAG = "engine::fps"

TARGET_HZ = 60.0
# A frame longer than this multiple of the budget missed a refresh.
DROP_MULTIPLE = 1.5
_REPORT_S = 1.0
# Summing 1/60 sixty times lands a hair under 1. Treat that as a full second.
_REPORT_SLOP_S = 1e-4
PERF_DIRNAME = "perf"
FPS_REPORT_NAME = "fps.log"
# A line a second is about 3 MB a day. Past this size, keep the newest half so
# the next trim is not the next second.
FPS_LOG_MAX_BYTES = 1_048_576


def target_hz(pace_seconds: float) -> float:
    """Refresh rate the monitor budgets for.

    An explicit frame pace (``SAMDESK_FRAME_PACE_MS``) is the budget. Without
    one, the monitor watches for a 60 Hz refresh.
    """
    pace = float(pace_seconds)
    if pace <= 0:
        return TARGET_HZ
    return 1.0 / pace


def fps_report_path() -> Path:
    """``metrics/perf/fps.log`` under the metrics root."""
    return resolve_logs_root() / PERF_DIRNAME / FPS_REPORT_NAME


class FpsMonitor:
    """Counts frames, records once a second, and alerts when frames are dropped."""

    def __init__(
        self,
        *,
        target_hz: float = TARGET_HZ,
        report_path: Path | None = None,
    ) -> None:
        hz = float(target_hz)
        if hz <= 0:
            hz = TARGET_HZ
        self._budget = 1.0 / hz
        self._report_path = Path(report_path) if report_path is not None else None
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
                self._write(_alert_text(missed))
        if self._elapsed + _REPORT_SLOP_S < _REPORT_S:
            return
        self.fps = int(round(self._frames / self._elapsed))
        self._write(f"fps {self.fps}")
        had_drop = self._dropped > 0
        self._frames = 0
        self._dropped = 0
        self._elapsed = 0.0
        self._alerted = False
        if not had_drop:
            self.alert = False

    def _destination(self) -> Path:
        if self._report_path is not None:
            return self._report_path
        return fps_report_path()

    def _write(self, message: str) -> None:
        stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        path = self._destination()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(f"{stamp} {message}\n")
            self._trim(path)
        except OSError:
            return

    def _trim(self, path: Path) -> None:
        """Drop the oldest half once the report passes ``FPS_LOG_MAX_BYTES``."""
        size = path.stat().st_size
        if size <= FPS_LOG_MAX_BYTES:
            return
        with path.open("rb") as handle:
            handle.seek(size - (FPS_LOG_MAX_BYTES // 2))
            keep = handle.read()
        newline = keep.find(b"\n")
        if newline != -1:
            keep = keep[newline + 1 :]
        tmp = path.with_name(f"{path.name}.tmp")
        tmp.write_bytes(keep)
        tmp.replace(path)

    def _missed(self, elapsed: float) -> int:
        if elapsed <= self._budget * DROP_MULTIPLE:
            return 0
        return max(int(elapsed / self._budget) - 1, 1)


def _alert_text(missed: int) -> str:
    unit = "frame" if missed == 1 else "frames"
    return f"alert: dropped {missed} {unit}"
