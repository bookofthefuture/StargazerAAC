"""
smoother.py — exponential moving average for gaze coordinates

Reduces jitter without introducing significant lag. Alpha controls the
trade-off: lower alpha = smoother but laggier; higher = more responsive.

Alpha is tunable at runtime via serial set_smoothing command.
"""

from __future__ import annotations

from typing import Optional, Tuple


class EMAFilter:
    """Single exponential moving average filter for (x, y) pairs."""

    def __init__(self, alpha: float = 0.3):
        if not 0.0 < alpha <= 1.0:
            raise ValueError(f"alpha must be in (0, 1], got {alpha}")
        self.alpha = alpha
        self._x: Optional[float] = None
        self._y: Optional[float] = None

    def update(self, x: float, y: float) -> Tuple[float, float]:
        """Feed a new sample and return the smoothed value."""
        if self._x is None:
            self._x, self._y = x, y
        else:
            self._x = self.alpha * x + (1.0 - self.alpha) * self._x
            self._y = self.alpha * y + (1.0 - self.alpha) * self._y
        return self._x, self._y

    def reset(self) -> None:
        """Reset state (call on tracking loss so stale values don't persist)."""
        self._x = None
        self._y = None

    @property
    def current(self) -> Optional[Tuple[float, float]]:
        if self._x is None:
            return None
        return self._x, self._y
