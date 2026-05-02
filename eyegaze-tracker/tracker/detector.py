"""
detector.py — PCR (Pupil Corneal Reflection) eye tracking

Implements the standard Purkinje-image technique:
  1. Locate the corneal glint (bright specular IR reflection)
  2. Locate the pupil (dark circular region)
  3. Return the glint→pupil vector as the raw gaze signal

Confidence is 1.0 when both are found cleanly, 0.0 when either is missing.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional, Tuple

import cv2
import numpy as np

logger = logging.getLogger(__name__)


@dataclass
class DetectionResult:
    glint: Optional[Tuple[float, float]]    # (x, y) in pixel space, or None
    pupil: Optional[Tuple[float, float]]    # (x, y) in pixel space, or None
    confidence: float                        # 0.0–1.0
    raw_gaze: Optional[Tuple[float, float]] # glint→pupil vector, or None


class PCRDetector:
    """
    Detects pupil and corneal reflection in a grayscale IR eye image.

    Parameters come from config/defaults.json and can be updated at runtime
    via the serial protocol (set_config command).
    """

    def __init__(
        self,
        glint_threshold_percentile: float = 99.0,
        pupil_min_radius: int = 8,
        pupil_max_radius: int = 40,
        pupil_circularity_min: float = 0.6,
        adaptive_block_size: int = 31,
    ):
        self.glint_threshold_percentile = glint_threshold_percentile
        self.pupil_min_radius = pupil_min_radius
        self.pupil_max_radius = pupil_max_radius
        self.pupil_circularity_min = pupil_circularity_min
        self.adaptive_block_size = adaptive_block_size

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def detect(self, gray: np.ndarray) -> DetectionResult:
        """Run detection on a single grayscale frame."""
        glint = self._find_glint(gray)
        pupil = self._find_pupil(gray, glint)

        if glint is None or pupil is None:
            confidence = 0.3 if (glint is not None or pupil is not None) else 0.0
            return DetectionResult(glint=glint, pupil=pupil, confidence=confidence, raw_gaze=None)

        raw_gaze = (pupil[0] - glint[0], pupil[1] - glint[1])
        return DetectionResult(glint=glint, pupil=pupil, confidence=1.0, raw_gaze=raw_gaze)

    # ------------------------------------------------------------------
    # Glint detection
    # ------------------------------------------------------------------

    def _find_glint(self, gray: np.ndarray) -> Optional[Tuple[float, float]]:
        """
        The corneal reflection from an IR LED appears as a very small, very
        bright spot. Threshold at the top percentile and find the centroid of
        the largest connected component.
        """
        threshold = float(np.percentile(gray, self.glint_threshold_percentile))
        # Guard: if the image is nearly uniform (e.g. underexposed), bail.
        if threshold >= 254:
            return None

        _, bright_mask = cv2.threshold(gray, threshold, 255, cv2.THRESH_BINARY)

        # Morphological closing to merge any fragmented glint pixels
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        bright_mask = cv2.morphologyEx(bright_mask, cv2.MORPH_CLOSE, kernel)

        num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(
            bright_mask, connectivity=8
        )

        if num_labels <= 1:
            return None

        # Skip label 0 (background). Pick the component with the highest
        # mean intensity — that is the brightest blob, i.e. the glint.
        best_label = 1
        best_mean = 0.0
        for label in range(1, num_labels):
            mask = labels == label
            mean_val = float(np.mean(gray[mask]))
            if mean_val > best_mean:
                best_mean = mean_val
                best_label = label

        cx, cy = centroids[best_label]
        return float(cx), float(cy)

    # ------------------------------------------------------------------
    # Pupil detection
    # ------------------------------------------------------------------

    def _find_pupil(
        self, gray: np.ndarray, glint: Optional[Tuple[float, float]]
    ) -> Optional[Tuple[float, float]]:
        """
        The pupil is a dark, roughly circular region. We use adaptive
        thresholding to handle varying illumination, then filter contours by
        area, circularity, and proximity to the glint (if known).
        """
        blurred = cv2.GaussianBlur(gray, (7, 7), 0)

        # Adaptive threshold to isolate dark regions
        dark_mask = cv2.adaptiveThreshold(
            blurred,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY_INV,
            blockSize=self.adaptive_block_size,
            C=10,
        )

        # Clean up noise
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        dark_mask = cv2.morphologyEx(dark_mask, cv2.MORPH_OPEN, kernel)
        dark_mask = cv2.morphologyEx(dark_mask, cv2.MORPH_CLOSE, kernel)

        contours, _ = cv2.findContours(dark_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        min_area = np.pi * self.pupil_min_radius ** 2
        max_area = np.pi * self.pupil_max_radius ** 2

        candidates = []
        for contour in contours:
            area = cv2.contourArea(contour)
            if not (min_area <= area <= max_area):
                continue

            perimeter = cv2.arcLength(contour, True)
            if perimeter == 0:
                continue
            circularity = 4 * np.pi * area / (perimeter ** 2)
            if circularity < self.pupil_circularity_min:
                continue

            M = cv2.moments(contour)
            if M["m00"] == 0:
                continue
            cx = M["m10"] / M["m00"]
            cy = M["m01"] / M["m00"]

            # Score: prefer circular, large, and close to glint
            score = circularity * area
            if glint is not None:
                dist = np.hypot(cx - glint[0], cy - glint[1])
                # Penalise candidates far from the glint
                score /= (1.0 + dist * 0.01)

            candidates.append((score, cx, cy))

        if not candidates:
            return None

        candidates.sort(reverse=True)
        _, cx, cy = candidates[0]
        return float(cx), float(cy)

    # ------------------------------------------------------------------
    # Debug visualisation (used in test harness, not in production)
    # ------------------------------------------------------------------

    def draw_debug(self, frame_bgr: np.ndarray, result: DetectionResult) -> np.ndarray:
        """Annotate a BGR frame with detection results for visualisation."""
        out = frame_bgr.copy()

        if result.glint is not None:
            gx, gy = int(result.glint[0]), int(result.glint[1])
            cv2.circle(out, (gx, gy), 5, (0, 255, 255), -1)   # yellow filled
            cv2.circle(out, (gx, gy), 10, (0, 255, 255), 1)   # yellow ring

        if result.pupil is not None:
            px, py = int(result.pupil[0]), int(result.pupil[1])
            cv2.circle(out, (px, py), 3, (0, 0, 255), -1)     # red filled
            cv2.circle(out, (px, py), self.pupil_min_radius, (0, 0, 255), 1)

        if result.glint is not None and result.pupil is not None:
            gx, gy = int(result.glint[0]), int(result.glint[1])
            px, py = int(result.pupil[0]), int(result.pupil[1])
            cv2.arrowedLine(out, (gx, gy), (px, py), (0, 255, 0), 2)

        conf_text = f"conf={result.confidence:.2f}"
        cv2.putText(out, conf_text, (10, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)

        return out
