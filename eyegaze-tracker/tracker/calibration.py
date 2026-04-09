"""
calibration.py — affine transform application and persistence

Stores the calibration matrix received from the Android app and applies it
to raw gaze vectors to produce normalised screen coordinates [0.0–1.0].

The matrix is a 2×3 affine transform in the form:
    [[a, b, c],
     [d, e, f]]

Applied as: [screen_x, screen_y] = M * [raw_x, raw_y, 1]^T

Stored as JSON at the path defined in defaults.json. On a read-only
filesystem the calibration path should point to a writable tmpfs mount
(e.g. /run/eyegaze/calibration.json).
"""

from __future__ import annotations

import json
import logging
import os
from typing import Optional, Tuple

import numpy as np

logger = logging.getLogger(__name__)

CALIBRATION_PATH = "/run/eyegaze/calibration.json"


class CalibrationManager:
    def __init__(self, path: str = CALIBRATION_PATH):
        self.path = path
        self._matrix: Optional[np.ndarray] = None  # shape (2, 3)
        self._load()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def is_calibrated(self) -> bool:
        return self._matrix is not None

    def apply(self, raw_gaze: Tuple[float, float]) -> Optional[Tuple[float, float]]:
        """
        Map a raw gaze vector to normalised screen coordinates [0.0–1.0].
        Returns None if not calibrated.
        """
        if self._matrix is None:
            return None

        vec = np.array([raw_gaze[0], raw_gaze[1], 1.0], dtype=np.float64)
        result = self._matrix @ vec
        # Clamp to [0, 1]
        x = float(np.clip(result[0], 0.0, 1.0))
        y = float(np.clip(result[1], 0.0, 1.0))
        return x, y

    def update(self, matrix: list) -> None:
        """
        Receive a new calibration matrix from the Android app.
        matrix: 2×3 or 3×3 list-of-lists (3×3 is trimmed to 2×3).
        """
        arr = np.array(matrix, dtype=np.float64)
        if arr.shape == (3, 3):
            arr = arr[:2, :]
        if arr.shape != (2, 3):
            raise ValueError(f"Expected 2×3 or 3×3 matrix, got {arr.shape}")
        self._matrix = arr
        self._save()
        logger.info("Calibration matrix updated and saved")

    def clear(self) -> None:
        self._matrix = None
        try:
            os.remove(self.path)
        except FileNotFoundError:
            pass
        logger.info("Calibration cleared")

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _save(self) -> None:
        if self._matrix is None:
            return
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w") as f:
            json.dump({"matrix": self._matrix.tolist()}, f)

    def _load(self) -> None:
        try:
            with open(self.path) as f:
                data = json.load(f)
            self._matrix = np.array(data["matrix"], dtype=np.float64)
            logger.info("Loaded calibration from %s", self.path)
        except FileNotFoundError:
            logger.info("No calibration file at %s — waiting for calibration", self.path)
        except Exception as exc:
            logger.warning("Failed to load calibration: %s", exc)
