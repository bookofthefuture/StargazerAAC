"""
camera.py — libcamera/picamera2 capture abstraction

Wraps Picamera2 to provide a simple iterator of frames. Handles camera
restarts on failure without crashing the service.
"""

import logging
import os
import time
from typing import Generator

import numpy as np

try:
    import sdnotify
    _sd = sdnotify.SystemdNotifier()
except ImportError:
    _sd = None


def _watchdog_keepalive():
    if _sd is not None:
        _sd.notify("WATCHDOG=1")

logger = logging.getLogger(__name__)


class CameraCapture:
    """Captures frames from the Pi NoIR camera via picamera2."""

    def __init__(self, width: int, height: int, framerate: int, rotation: int = 0):
        self.width = width
        self.height = height
        self.framerate = framerate
        self.rotation = rotation
        self._camera = None

    def _init_camera(self):
        # Import here so the module can be imported on non-Pi hardware
        # (e.g. for unit testing detector.py with a webcam).
        from libcamera import Transform
        from picamera2 import Picamera2

        if not Picamera2.global_camera_info():
            raise RuntimeError("No camera detected — check CSI cable and connector")

        hflip = self.rotation in (180, 270)
        vflip = self.rotation in (180, 90)
        cam = Picamera2()
        config = cam.create_video_configuration(
            main={"size": (self.width, self.height), "format": "YUV420"},
            controls={"FrameRate": float(self.framerate)},
            transform=Transform(hflip=hflip, vflip=vflip),
        )
        cam.configure(config)
        cam.start()
        # Allow auto-exposure to settle
        time.sleep(0.5)
        logger.info("Camera started: %dx%d @ %dfps", self.width, self.height, self.framerate)
        return cam

    def frames(self) -> Generator[np.ndarray, None, None]:
        """Yield grayscale frames as numpy arrays. Restarts camera on error."""
        while True:
            try:
                if self._camera is None:
                    self._camera = self._init_camera()

                frame = self._camera.capture_array("main")
                # YUV420: Y plane is the first width*height bytes — that is greyscale.
                gray = frame[: self.height, : self.width]
                yield gray

            except Exception as exc:
                logger.warning("Camera error, restarting: %s", exc)
                self._stop()
                _watchdog_keepalive()
                time.sleep(1.0)

    def _stop(self):
        if self._camera is not None:
            try:
                self._camera.stop()
            except Exception:
                pass
            self._camera = None

    def stop(self):
        self._stop()
        logger.info("Camera stopped")


class WebcamCapture:
    """OpenCV webcam capture for development/testing on non-Pi hardware."""

    def __init__(self, width: int, height: int, framerate: int, device: int = 0):
        self.width = width
        self.height = height
        self.framerate = framerate
        self.device = device
        self._cap = None

    def _init_cap(self):
        import cv2

        cap = cv2.VideoCapture(self.device)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
        cap.set(cv2.CAP_PROP_FPS, self.framerate)
        if not cap.isOpened():
            raise RuntimeError(f"Cannot open webcam device {self.device}")
        logger.info("Webcam opened: device=%d", self.device)
        return cap

    def frames(self) -> Generator[np.ndarray, None, None]:
        import cv2

        while True:
            try:
                if self._cap is None:
                    self._cap = self._init_cap()

                ok, frame = self._cap.read()
                if not ok:
                    raise RuntimeError("Frame read failed")
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                yield gray

            except Exception as exc:
                logger.warning("Webcam error, restarting: %s", exc)
                self._stop()
                time.sleep(1.0)

    def _stop(self):
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
            self._cap = None

    def stop(self):
        self._stop()
        logger.info("Webcam stopped")
