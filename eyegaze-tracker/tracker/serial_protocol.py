"""
serial_protocol.py — CDC ACM serial JSON protocol handler

Manages bidirectional newline-delimited JSON over /dev/ttyGS0.

Inbound commands (Android → Pi):
  set_calibration, set_dwell_ms, set_smoothing, start_calibration_point

Outbound events (Pi → Android):
  tracking, calibration_sample, dwell_fired, tracking_lost, tracking_acquired
"""

from __future__ import annotations

import json
import logging
import os
import threading
from typing import Callable, Optional

logger = logging.getLogger(__name__)

SERIAL_DEVICE = "/dev/ttyGS0"


class SerialProtocol:
    def __init__(
        self,
        device_path: str = SERIAL_DEVICE,
        baud_rate: int = 115200,
        on_command: Optional[Callable[[dict], None]] = None,
    ):
        self.device_path = device_path
        self.baud_rate = baud_rate
        self.on_command = on_command

        self._file = None
        self._reader_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._logged_unavailable = False

    # ------------------------------------------------------------------
    # Connection management
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Open the serial port and start the reader thread."""
        self._stop_event.clear()
        self._open()
        self._reader_thread = threading.Thread(target=self._read_loop, daemon=True, name="serial-reader")
        self._reader_thread.start()
        logger.info("Serial protocol started on %s", self.device_path)

    def stop(self) -> None:
        self._stop_event.set()
        self._close()
        if self._reader_thread is not None:
            self._reader_thread.join(timeout=2.0)

    def _open(self) -> None:
        try:
            # Open in raw text mode; the OS handles CDC ACM framing.
            self._file = open(self.device_path, "r+", buffering=1)
            self._logged_unavailable = False
            logger.info("Serial device opened: %s", self.device_path)
        except OSError as exc:
            if not self._logged_unavailable:
                logger.warning("Serial device unavailable (%s) — will retry silently", exc)
                self._logged_unavailable = True

    def _close(self) -> None:
        if self._file is not None:
            try:
                self._file.close()
            except OSError:
                pass
            self._file = None

    # ------------------------------------------------------------------
    # Reader thread
    # ------------------------------------------------------------------

    def _read_loop(self) -> None:
        import time

        while not self._stop_event.is_set():
            if self._file is None:
                time.sleep(1.0)
                self._open()
                continue
            try:
                line = self._file.readline()
                if not line:
                    # EOF / disconnected
                    logger.info("Serial EOF — waiting for reconnect")
                    self._close()
                    time.sleep(1.0)
                    continue
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError as exc:
                    logger.warning("Invalid JSON from serial: %s — %s", line[:80], exc)
                    continue
                if self.on_command is not None:
                    try:
                        self.on_command(msg)
                    except Exception as exc:
                        logger.error("Command handler error: %s", exc)
            except OSError as exc:
                logger.warning("Serial read error: %s", exc)
                self._close()
                time.sleep(1.0)

    # ------------------------------------------------------------------
    # Outbound events
    # ------------------------------------------------------------------

    def send(self, event: dict) -> None:
        """Serialise and send an event dict. Non-blocking best-effort."""
        if self._file is None:
            return
        try:
            line = json.dumps(event, separators=(",", ":")) + "\n"
            self._file.write(line)
        except OSError as exc:
            logger.debug("Serial write error (suppressed): %s", exc)

    def send_tracking(
        self,
        glint: Optional[tuple],
        pupil: Optional[tuple],
        confidence: float,
        fps: float,
    ) -> None:
        self.send({
            "event": "tracking",
            "glint": list(glint) if glint else None,
            "pupil": list(pupil) if pupil else None,
            "confidence": round(confidence, 3),
            "fps": round(fps, 1),
        })

    def send_calibration_sample(self, point_index: int, raw: tuple) -> None:
        self.send({
            "event": "calibration_sample",
            "point_index": point_index,
            "raw": [round(raw[0], 4), round(raw[1], 4)],
        })

    def send_dwell_fired(self, x: float, y: float) -> None:
        self.send({"event": "dwell_fired", "x": round(x, 4), "y": round(y, 4)})

    def send_tracking_lost(self) -> None:
        self.send({"event": "tracking_lost"})

    def send_tracking_acquired(self) -> None:
        self.send({"event": "tracking_acquired"})
