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
    glint: Optional[Tuple[float, float]]        # midpoint of two glints, or single glint
    glints: list                                 # individual glint positions [(x,y), ...]
    pupil: Optional[Tuple[float, float]]        # (x, y) in pixel space, or None
    confidence: float                            # 0.0–1.0
    raw_gaze: Optional[Tuple[float, float]]     # glint→pupil vector, or None


class PCRDetector:
    """
    Detects pupil and corneal reflection in a grayscale IR eye image.

    Parameters come from config/defaults.json and can be updated at runtime
    via the serial protocol (set_config command).
    """

    def __init__(
        self,
        glint_threshold_percentile: float = 99.0,
        glint_max_area: int = 200,
        glint_min_separation: int = 15,
        glint_max_separation: int = 300,
        glint_max_pupil_dist: int = 120,
        pupil_min_radius: int = 8,
        pupil_max_radius: int = 40,
        pupil_circularity_min: float = 0.6,
        adaptive_block_size: int = 31,
        lock_radius: int = 80,
        lock_timeout_frames: int = 10,
        sclera_min_brightness_delta: float = 30.0,
    ):
        self.glint_threshold_percentile = glint_threshold_percentile
        self.glint_max_area = glint_max_area
        self.glint_min_separation = glint_min_separation
        self.glint_max_separation = glint_max_separation
        self.glint_max_pupil_dist = glint_max_pupil_dist
        self.pupil_min_radius = pupil_min_radius
        self.pupil_max_radius = pupil_max_radius
        self.pupil_circularity_min = pupil_circularity_min
        self.adaptive_block_size = adaptive_block_size
        self.lock_radius = lock_radius
        self.lock_timeout_frames = lock_timeout_frames
        self.sclera_min_brightness_delta = sclera_min_brightness_delta
        self.roi: Optional[Tuple[float, float, float, float]] = None  # (x, y, w, h) as fractions
        # Lock-on state
        self._locked_pos: Optional[Tuple[float, float]] = None
        self._frames_without_lock: int = 0

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def detect(self, gray: np.ndarray) -> DetectionResult:
        """Run detection on a single grayscale frame.

        Pupil-first with lock-on: search near the last known pupil position
        to prevent jumping between eyes or latching onto other objects.
        Falls back to global search after lock_timeout_frames misses.
        If roi is set, detection is restricted to that region of the frame.
        """
        h, w = gray.shape
        if self.roi is not None:
            rx, ry, rw, rh = self.roi
            x0 = int(rx * w); y0 = int(ry * h)
            x1 = int((rx + rw) * w); y1 = int((ry + rh) * h)
            work = gray[y0:y1, x0:x1]
            anchor = None
            if self._locked_pos is not None:
                anchor = (self._locked_pos[0] - x0, self._locked_pos[1] - y0)
        else:
            work = gray
            anchor = self._locked_pos
            x0, y0 = 0, 0

        pupil_rel = self._find_pupil(work, anchor=anchor)
        pupil = (pupil_rel[0] + x0, pupil_rel[1] + y0) if pupil_rel is not None else None

        glint_rel, glints_rel = self._find_glint(work, pupil_rel)
        glint = (glint_rel[0] + x0, glint_rel[1] + y0) if glint_rel is not None else None
        glints = [(gx + x0, gy + y0) for gx, gy in glints_rel]

        # Only reinforce lock when we have a full detection (glint + pupil).
        # A dark circle with no nearby glint (nostril, eyelet) cannot hold the lock.
        if glint is not None and pupil is not None:
            self._locked_pos = pupil
            self._frames_without_lock = 0
        else:
            self._frames_without_lock += 1
            if self._frames_without_lock >= self.lock_timeout_frames:
                # Lock lost — do a global search next frame but keep last
                # known position so we can re-lock quickly if eye returns
                self._frames_without_lock = 0
                self._locked_pos = None

        if glint is None or pupil is None:
            confidence = 0.3 if (glint is not None or pupil is not None) else 0.0
            return DetectionResult(glint=glint, glints=glints, pupil=pupil, confidence=confidence, raw_gaze=None)

        raw_gaze = (pupil[0] - glint[0], pupil[1] - glint[1])
        return DetectionResult(glint=glint, glints=glints, pupil=pupil, confidence=1.0, raw_gaze=raw_gaze)

    # ------------------------------------------------------------------
    # Glint detection
    # ------------------------------------------------------------------

    def _find_glint(
        self, gray: np.ndarray, pupil: Optional[Tuple[float, float]]
    ) -> tuple:
        """
        Find up to two small bright corneal glints (one per IR LED).
        If pupil position is known, only consider blobs within
        glint_max_pupil_dist pixels — this rejects glasses and stray
        reflections that are far from the eye.
        Returns (midpoint_or_None, [individual_glint_positions]).
        """
        threshold = float(np.percentile(gray, self.glint_threshold_percentile))
        if threshold >= 254:
            return None, []

        _, bright_mask = cv2.threshold(gray, threshold, 255, cv2.THRESH_BINARY)
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        bright_mask = cv2.morphologyEx(bright_mask, cv2.MORPH_CLOSE, kernel)

        num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(
            bright_mask, connectivity=8
        )
        if num_labels <= 1:
            return None, []

        candidates = []
        for label in range(1, num_labels):
            area = int(stats[label, cv2.CC_STAT_AREA])
            if area > self.glint_max_area:
                continue
            cx, cy = float(centroids[label][0]), float(centroids[label][1])
            if pupil is not None:
                dist = float(np.hypot(cx - pupil[0], cy - pupil[1]))
                if dist > self.glint_max_pupil_dist:
                    continue
            mask = labels == label
            mean_val = float(np.mean(gray[mask]))
            candidates.append((mean_val, cx, cy))

        if not candidates:
            return None, []

        candidates.sort(reverse=True)

        if len(candidates) == 1:
            pt = (candidates[0][1], candidates[0][2])
            return pt, [pt]

        _, x1, y1 = candidates[0]
        _, x2, y2 = candidates[1]
        separation = float(np.hypot(x2 - x1, y2 - y1))
        pt1, pt2 = (x1, y1), (x2, y2)

        if not (self.glint_min_separation <= separation <= self.glint_max_separation):
            return pt1, [pt1]

        midpoint = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        return midpoint, [pt1, pt2]

    # ------------------------------------------------------------------
    # Pupil detection
    # ------------------------------------------------------------------

    def _find_pupil(
        self, gray: np.ndarray, anchor: Optional[Tuple[float, float]] = None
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
        img_h, img_w = gray.shape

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

            # Sclera check: real pupils are surrounded by bright white sclera.
            # Eyelets / rings are surrounded by dark fabric — reject those.
            if self.sclera_min_brightness_delta > 0:
                r_est = np.sqrt(area / np.pi)
                ring_r = r_est * 1.5
                angles = np.linspace(0, 2 * np.pi, 16, endpoint=False)
                rx = np.clip(np.round(cx + ring_r * np.cos(angles)).astype(int), 0, img_w - 1)
                ry = np.clip(np.round(cy + ring_r * np.sin(angles)).astype(int), 0, img_h - 1)
                ring_brightness = float(np.mean(gray[ry, rx]))
                cmask = np.zeros((img_h, img_w), dtype=np.uint8)
                cv2.drawContours(cmask, [contour], -1, 255, -1)
                pupil_brightness = float(np.mean(gray[cmask > 0]))
                if ring_brightness - pupil_brightness < self.sclera_min_brightness_delta:
                    continue

            score = circularity * area
            candidates.append((score, cx, cy))

        if not candidates:
            return None

        candidates.sort(reverse=True)

        # If locked on, prefer the candidate closest to the last known position
        if anchor is not None:
            near = [(s, x, y) for s, x, y in candidates
                    if np.hypot(x - anchor[0], y - anchor[1]) <= self.lock_radius]
            if near:
                near.sort(reverse=True)
                _, cx, cy = near[0]
                return float(cx), float(cy)
            # Nothing in lock radius — return None so lock can time out
            return None

        _, cx, cy = candidates[0]
        return float(cx), float(cy)

    # ------------------------------------------------------------------
    # Debug visualisation (used in test harness, not in production)
    # ------------------------------------------------------------------

    def draw_debug(self, frame_bgr: np.ndarray, result: DetectionResult) -> np.ndarray:
        """Annotate a BGR frame with detection results for visualisation."""
        out = frame_bgr.copy()

        for gpt in result.glints:
            cv2.circle(out, (int(gpt[0]), int(gpt[1])), 4, (0, 255, 255), -1)   # yellow filled
        if result.glint is not None:
            gx, gy = int(result.glint[0]), int(result.glint[1])
            cv2.circle(out, (gx, gy), 10, (0, 255, 255), 1)   # yellow ring around midpoint

        if result.pupil is not None:
            px, py = int(result.pupil[0]), int(result.pupil[1])
            cv2.circle(out, (px, py), 3, (0, 0, 255), -1)     # red filled
            cv2.circle(out, (px, py), self.pupil_min_radius, (0, 0, 255), 1)

        if result.glint is not None and result.pupil is not None:
            gx, gy = int(result.glint[0]), int(result.glint[1])
            px, py = int(result.pupil[0]), int(result.pupil[1])
            cv2.arrowedLine(out, (gx, gy), (px, py), (0, 255, 0), 2)

        if self.roi is not None:
            h, w = out.shape[:2]
            rx, ry, rw, rh = self.roi
            cv2.rectangle(out,
                          (int(rx * w), int(ry * h)),
                          (int((rx + rw) * w), int((ry + rh) * h)),
                          (0, 128, 255), 1)

        conf_text = f"conf={result.confidence:.2f}"
        cv2.putText(out, conf_text, (10, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)

        return out
