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
import select
import socket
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
        tcp_port: int = 0,
    ):
        self.device_path = device_path
        self.baud_rate = baud_rate
        self.on_command = on_command
        self._tcp_port = tcp_port

        self._file = None
        self._reader_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._logged_unavailable = False
        self._tcp_sockets: list = []
        self._tcp_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Connection management
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Open the serial port and start the reader thread."""
        self._stop_event.clear()
        self._open()
        self._reader_thread = threading.Thread(target=self._read_loop, daemon=True, name="serial-reader")
        self._reader_thread.start()
        if self._tcp_port:
            threading.Thread(target=self._tcp_server_loop, daemon=True, name="tcp-server").start()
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
        """Serialise and send an event dict to serial and all TCP clients."""
        line = json.dumps(event, separators=(",", ":")) + "\n"
        if self._file is not None:
            try:
                self._file.write(line)
            except OSError as exc:
                logger.debug("Serial write error (suppressed): %s", exc)
        encoded = line.encode()
        with self._tcp_lock:
            for sock in list(self._tcp_sockets):
                # Sockets are non-blocking: this runs in the tracking loop, so
                # a client that can't keep up is dropped rather than waited on.
                try:
                    ok = sock.send(encoded) == len(encoded)
                except OSError:
                    ok = False
                if not ok:
                    logger.warning("Dropping stalled or disconnected TCP client")
                    self._tcp_sockets.remove(sock)
                    try:
                        # Wakes the reader thread, which closes the socket.
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

    # ------------------------------------------------------------------
    # TCP server
    # ------------------------------------------------------------------

    def _tcp_server_loop(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            srv.bind(("0.0.0.0", self._tcp_port))
            srv.listen(4)
        except OSError as exc:
            logger.error("TCP command server unavailable on port %d: %s", self._tcp_port, exc)
            srv.close()
            return
        srv.settimeout(1.0)
        logger.info("TCP command server on port %d", self._tcp_port)
        while not self._stop_event.is_set():
            try:
                conn, addr = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            conn.setblocking(False)
            logger.info("TCP client connected: %s", addr)
            with self._tcp_lock:
                self._tcp_sockets.append(conn)
            threading.Thread(
                target=self._tcp_reader, args=(conn,), daemon=True, name="tcp-reader"
            ).start()
        srv.close()

    def _tcp_reader(self, conn) -> None:
        buf = ""
        try:
            while not self._stop_event.is_set():
                readable, _, _ = select.select([conn], [], [], 1.0)
                if not readable:
                    continue
                data = conn.recv(4096)
                if not data:
                    break
                buf += data.decode("utf-8", errors="replace")
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if self.on_command is not None:
                        try:
                            self.on_command(msg)
                        except Exception as exc:
                            logger.error("TCP command error: %s", exc)
        except OSError:
            pass
        finally:
            with self._tcp_lock:
                try:
                    self._tcp_sockets.remove(conn)
                except ValueError:
                    pass
            try:
                conn.close()
            except OSError:
                pass
            logger.info("TCP client disconnected")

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
