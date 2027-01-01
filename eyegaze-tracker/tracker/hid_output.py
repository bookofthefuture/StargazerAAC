"""
hid_output.py — HID report writer for /dev/hidg0

Writes 6-byte absolute digitizer reports to the USB HID gadget device.

Report format (matches the HID descriptor in gadget_setup.sh):
  Byte 0: buttons (bit 0 = left button / dwell click)
  Byte 1: X low byte
  Byte 2: X high byte
  Byte 3: Y low byte
  Byte 4: Y high byte
  Byte 5: padding (0x00)

X and Y are in logical range 0–32767, mapped from normalised [0.0–1.0].
"""

from __future__ import annotations

import logging
import os
import struct
import time
from typing import Optional

logger = logging.getLogger(__name__)

HID_DEVICE = "/dev/hidg0"
LOGICAL_MAX = 32767


class HIDOutput:
    def __init__(self, device_path: str = HID_DEVICE):
        self.device_path = device_path
        self._fd: Optional[int] = None
        self._logged_unavailable = False

    def _open(self) -> bool:
        try:
            self._fd = os.open(self.device_path, os.O_WRONLY)
            self._logged_unavailable = False
            logger.info("Opened HID device %s", self.device_path)
            return True
        except OSError as exc:
            if not self._logged_unavailable:
                logger.warning("Cannot open HID device %s: %s", self.device_path, exc)
                self._logged_unavailable = True
            return False

    def _close(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None

    def send_position(self, norm_x: float, norm_y: float, button: bool = False) -> bool:
        """
        Send an absolute position report.
        norm_x, norm_y: normalised screen coordinates [0.0–1.0].
        Returns True on success.
        """
        return self._write_report(norm_x, norm_y, button_down=button)

    def send_click(self, norm_x: float, norm_y: float) -> bool:
        """Send a button-down then button-up at the given position."""
        ok = self._write_report(norm_x, norm_y, button_down=True)
        if ok:
            ok = self._write_report(norm_x, norm_y, button_down=False)
        return ok

    def _write_report(self, norm_x: float, norm_y: float, button_down: bool) -> bool:
        if self._fd is None:
            if not self._open():
                return False

        x = int(max(0.0, min(1.0, norm_x)) * LOGICAL_MAX)
        y = int(max(0.0, min(1.0, norm_y)) * LOGICAL_MAX)
        buttons = 0x01 if button_down else 0x00

        report = struct.pack("<BBBBBB", buttons, x & 0xFF, (x >> 8) & 0xFF, y & 0xFF, (y >> 8) & 0xFF, 0x00)

        try:
            os.write(self._fd, report)
            return True
        except OSError as exc:
            logger.warning("HID write error: %s — will retry on next frame", exc)
            self._close()
            return False

    def close(self) -> None:
        self._close()
