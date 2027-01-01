#!/usr/bin/env python3
"""
calibration_tool.py — Laptop-side calibration and gaze tracking test

Connects to the Pi tracker over TCP, runs a 9-point calibration sequence,
computes the affine gaze-to-screen transform, sends it to the Pi, then
displays a live gaze cursor.

The tracker must be running with --debug (or --tcp-port) to accept connections.

Requirements: Python 3, numpy, tkinter (stdlib)

Usage:
    python tools/calibration_tool.py [--host HOST] [--port PORT]
"""
from __future__ import annotations

import argparse
import json
import socket
import threading
import time
import tkinter as tk
from typing import Optional

import numpy as np

CALIB_POINTS_NORM = [
    (0.1, 0.1), (0.5, 0.1), (0.9, 0.1),
    (0.1, 0.5), (0.5, 0.5), (0.9, 0.5),
    (0.1, 0.9), (0.5, 0.9), (0.9, 0.9),
]
SAMPLES_PER_POINT = 30
SETTLE_S = 0.8  # time for the eye to reach a new dot before sampling starts
DOT_R = 18
CURSOR_R = 12


class CalibrationTool:
    def __init__(self, host: str, port: int):
        self._host = host
        self._port = port
        self._sock: Optional[socket.socket] = None
        self._lock = threading.Lock()

        # State machine
        self._state = "connecting"   # connecting | waiting | calibrating | tracking
        self._point_index = 0
        self._samples: dict[int, list] = {}
        self._matrix: Optional[np.ndarray] = None
        self._gaze_pos: Optional[tuple] = None
        self._conf = 0.0
        self._status_msg = ""
        # Work queued for the Tk thread. The network thread must never call Tk:
        # doing so while holding _lock deadlocks against _redraw.
        self._point_due: Optional[float] = None
        self._matrix_to_send: Optional[list] = None

        self._root = tk.Tk()
        self._root.title("EyeGaze Calibration")
        self._root.configure(bg="black")
        self._root.attributes("-fullscreen", True)
        self._canvas = tk.Canvas(self._root, bg="black", highlightthickness=0)
        self._canvas.pack(fill=tk.BOTH, expand=True)
        self._root.bind("<Escape>", lambda _: self._quit())
        self._root.bind("<space>", self._on_space)
        self._root.bind("r", self._on_recalibrate)

    def run(self) -> None:
        threading.Thread(target=self._network_loop, daemon=True).start()
        self._root.after(50, self._redraw)
        self._root.mainloop()

    # ------------------------------------------------------------------
    # Network
    # ------------------------------------------------------------------

    def _network_loop(self) -> None:
        while True:
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(5.0)
                sock.connect((self._host, self._port))
                sock.settimeout(None)
                with self._lock:
                    self._sock = sock
                    self._state = "waiting"
                    self._status_msg = ""
                self._read_loop(sock)
                sock.close()
                error = "Connection lost"
            except OSError as exc:
                error = str(exc)
            with self._lock:
                self._sock = None
                self._state = "connecting"
                self._status_msg = error
                self._point_due = None
                self._matrix_to_send = None
            time.sleep(2.0)

    def _read_loop(self, sock: socket.socket) -> None:
        buf = ""
        try:
            sock.settimeout(1.0)
            while True:
                try:
                    data = sock.recv(4096)
                except socket.timeout:
                    continue
                if not data:
                    break
                buf += data.decode("utf-8", errors="replace")
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    line = line.strip()
                    if line:
                        self._handle_event(line)
        except OSError:
            pass

    def _handle_event(self, line: str) -> None:
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            return
        event = msg.get("event")

        if event == "calibration_sample":
            idx = int(msg["point_index"])
            raw = tuple(msg["raw"])
            with self._lock:
                # Ignore samples for other points or from before the eye settled
                if (self._state != "calibrating" or self._point_index != idx
                        or self._point_due is not None):
                    return
                self._samples.setdefault(idx, []).append(raw)
                if len(self._samples[idx]) >= SAMPLES_PER_POINT:
                    self._advance()

        elif event == "tracking":
            with self._lock:
                self._conf = float(msg.get("confidence", 0))
                if self._state == "tracking" and self._matrix is not None:
                    glint = msg.get("glint")
                    pupil = msg.get("pupil")
                    if glint and pupil:
                        raw = (pupil[0] - glint[0], pupil[1] - glint[1])
                        vec = np.array([raw[0], raw[1], 1.0])
                        screen = self._matrix @ vec
                        x = float(np.clip(screen[0], 0.0, 1.0))
                        y = float(np.clip(screen[1], 0.0, 1.0))
                        self._gaze_pos = (x, y)
                    elif self._conf < 0.5:
                        self._gaze_pos = None

    def _send(self, msg: dict) -> None:
        sock = self._sock
        if sock is None:
            return
        try:
            sock.sendall((json.dumps(msg) + "\n").encode())
        except OSError:
            pass

    # ------------------------------------------------------------------
    # Calibration state machine
    # ------------------------------------------------------------------

    def _on_space(self, _event=None) -> None:
        with self._lock:
            if self._state == "waiting":
                self._state = "calibrating"
                self._point_index = 0
                self._samples = {}
                self._status_msg = ""
                self._point_due = time.monotonic() + SETTLE_S

    def _on_recalibrate(self, _event=None) -> None:
        with self._lock:
            if self._state == "tracking":
                self._state = "waiting"
                self._matrix = None
                self._gaze_pos = None

    def _advance(self) -> None:
        # Called under self._lock
        self._point_index += 1
        if self._point_index >= len(CALIB_POINTS_NORM):
            self._compute_matrix()
        else:
            self._point_due = time.monotonic() + SETTLE_S

    def _flush_outgoing(self) -> None:
        """Send any due commands. Called from the Tk thread."""
        msgs = []
        with self._lock:
            if self._point_due is not None and time.monotonic() >= self._point_due:
                self._point_due = None
                msgs.append({"cmd": "start_calibration_point", "point_index": self._point_index})
            if self._matrix_to_send is not None:
                msgs.append({"cmd": "set_calibration", "matrix": self._matrix_to_send})
                self._matrix_to_send = None
        for msg in msgs:
            self._send(msg)

    def _compute_matrix(self) -> None:
        # Called under self._lock
        raw_centres = []
        screen_pts = []
        for i, pos in enumerate(CALIB_POINTS_NORM):
            pts = self._samples.get(i, [])
            if pts:
                # Median, so a few stray detections do not skew the point
                raw_centres.append(np.median(pts, axis=0))
                screen_pts.append(pos)

        if len(raw_centres) < 4:
            self._state = "waiting"
            self._status_msg = "Too few calibration points — try again"
            return

        A = np.column_stack([raw_centres, np.ones(len(raw_centres))])
        S = np.array(screen_pts)
        Mx, *_ = np.linalg.lstsq(A, S[:, 0], rcond=None)
        My, *_ = np.linalg.lstsq(A, S[:, 1], rcond=None)
        self._matrix = np.array([Mx, My])
        self._state = "tracking"
        self._gaze_pos = (0.5, 0.5)
        self._matrix_to_send = self._matrix.tolist()

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------

    def _redraw(self) -> None:
        self._flush_outgoing()
        c = self._canvas
        c.delete("all")
        W = c.winfo_width() or self._root.winfo_width()
        H = c.winfo_height() or self._root.winfo_height()

        with self._lock:
            state = self._state
            idx = self._point_index
            gaze = self._gaze_pos
            conf = self._conf
            status = self._status_msg
            samples = {k: len(v) for k, v in self._samples.items()}

        if state == "connecting":
            c.create_text(W // 2, H // 2, text="Connecting to tracker…",
                          fill="white", font=("Arial", 28))
            if status:
                c.create_text(W // 2, H // 2 + 50, text=status,
                              fill="#666", font=("Arial", 14))

        elif state == "waiting":
            c.create_text(W // 2, H // 2 - 30, text="Tracker connected",
                          fill="white", font=("Arial", 28))
            c.create_text(W // 2, H // 2 + 30,
                          text="Press SPACE to start 9-point calibration",
                          fill="#aaa", font=("Arial", 18))
            if status:
                c.create_text(W // 2, H // 2 + 80, text=status,
                              fill="#f66", font=("Arial", 14))

        elif state == "calibrating":
            c.create_text(W // 2, 28,
                          text=f"Look at the dot and hold still   ({idx + 1} / {len(CALIB_POINTS_NORM)})",
                          fill="#aaa", font=("Arial", 16))
            for i, (nx, ny) in enumerate(CALIB_POINTS_NORM):
                x, y = int(nx * W), int(ny * H)
                n = samples.get(i, 0)
                if i < idx:
                    self._dot(c, x, y, "#333", "", 0)
                elif i == idx:
                    frac = n / SAMPLES_PER_POINT
                    col = "#00dd00" if n > 0 else "#ff3333"
                    if frac > 0:
                        c.create_arc(x - DOT_R * 2, y - DOT_R * 2,
                                     x + DOT_R * 2, y + DOT_R * 2,
                                     start=90, extent=-int(360 * frac),
                                     fill=col, outline="", tags="arc")
                    self._dot(c, x, y, col, "white", 2)
                    c.create_text(x, y + DOT_R + 14, text=f"{n}/{SAMPLES_PER_POINT}",
                                  fill="#aaa", font=("Arial", 11))
                else:
                    self._dot(c, x, y, "#666", "", 0)

        elif state == "tracking":
            c.create_text(W // 2, 20,
                          text=f"Tracking  conf={conf:.2f}   R=recalibrate   ESC=quit",
                          fill="#555", font=("Arial", 13))
            if gaze and conf >= 0.5:
                gx, gy = int(gaze[0] * W), int(gaze[1] * H)
                r = CURSOR_R
                c.create_line(gx - r * 3, gy, gx + r * 3, gy, fill="#00ff00", width=1)
                c.create_line(gx, gy - r * 3, gx, gy + r * 3, fill="#00ff00", width=1)
                c.create_oval(gx - r, gy - r, gx + r, gy + r,
                              fill="", outline="#00ff00", width=2)
            elif gaze:
                gx, gy = int(gaze[0] * W), int(gaze[1] * H)
                r = CURSOR_R
                c.create_oval(gx - r, gy - r, gx + r, gy + r,
                              fill="", outline="#883333", width=2)

        self._root.after(50, self._redraw)

    @staticmethod
    def _dot(c, x, y, fill, outline, width):
        c.create_oval(x - DOT_R, y - DOT_R, x + DOT_R, y + DOT_R,
                      fill=fill, outline=outline, width=width)

    def _quit(self) -> None:
        try:
            if self._sock:
                self._sock.close()
        except OSError:
            pass
        self._root.destroy()


def main() -> None:
    parser = argparse.ArgumentParser(description="EyeGaze calibration tool")
    parser.add_argument("--host", default="192.168.57.138")
    parser.add_argument("--port", type=int, default=9000)
    args = parser.parse_args()
    CalibrationTool(args.host, args.port).run()


if __name__ == "__main__":
    main()
