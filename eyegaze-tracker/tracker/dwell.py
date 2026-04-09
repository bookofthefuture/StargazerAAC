"""
dwell.py — dwell detection and click emission

Fires a dwell click when the smoothed gaze position has remained within
`radius` pixels of a point for `duration_ms` milliseconds. Movement beyond
the radius resets the timer.

Confidence gating: if detection confidence is below the threshold, the dwell
timer is paused and no click is emitted. This prevents accidental firing
during blinks or tracking loss.
"""

from __future__ import annotations

import time
from typing import Callable, Optional, Tuple


class DwellDetector:
    def __init__(
        self,
        duration_ms: int = 1000,
        radius_px: float = 30.0,
        confidence_threshold: float = 0.5,
        on_dwell: Optional[Callable[[float, float], None]] = None,
    ):
        self.duration_ms = duration_ms
        self.radius_px = radius_px
        self.confidence_threshold = confidence_threshold
        self.on_dwell = on_dwell

        self._anchor: Optional[Tuple[float, float]] = None
        self._start_time: Optional[float] = None
        self._fired: bool = False

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def update(self, x: float, y: float, confidence: float) -> bool:
        """
        Feed current gaze position. Returns True if a dwell click fired
        this frame.
        """
        if confidence < self.confidence_threshold:
            self._reset_timer()
            return False

        now = time.monotonic()

        if self._anchor is None:
            self._start_dwell(x, y, now)
            return False

        ax, ay = self._anchor
        dist = ((x - ax) ** 2 + (y - ay) ** 2) ** 0.5

        if dist > self.radius_px:
            self._start_dwell(x, y, now)
            return False

        if self._fired:
            # Already fired for this dwell position; wait for movement before
            # allowing another click.
            return False

        elapsed_ms = (now - self._start_time) * 1000.0
        if elapsed_ms >= self.duration_ms:
            self._fired = True
            if self.on_dwell is not None:
                self.on_dwell(x, y)
            return True

        return False

    def reset(self) -> None:
        """Call on tracking loss."""
        self._reset_timer()

    @property
    def progress(self) -> float:
        """Dwell progress [0.0–1.0], for UI indicators."""
        if self._anchor is None or self._start_time is None:
            return 0.0
        elapsed_ms = (time.monotonic() - self._start_time) * 1000.0
        return min(elapsed_ms / self.duration_ms, 1.0)

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _start_dwell(self, x: float, y: float, now: float) -> None:
        self._anchor = (x, y)
        self._start_time = now
        self._fired = False

    def _reset_timer(self) -> None:
        self._anchor = None
        self._start_time = None
        self._fired = False
