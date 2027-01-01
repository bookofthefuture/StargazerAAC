"""
main.py — EyeGaze Tracker service entry point

Wires together all components and runs the main tracking loop.
Notifies systemd watchdog to signal liveness.

Usage:
  python main.py [--config /path/to/config.json] [--webcam] [--debug]
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import time

# systemd watchdog integration (sd_notify)
try:
    import sdnotify
    _sd = sdnotify.SystemdNotifier()
except ImportError:
    _sd = None

logger = logging.getLogger(__name__)

DEBUG_TCP_PORT = 9000


def _sd_notify(msg: str) -> None:
    if _sd is not None:
        _sd.notify(msg)


def load_config(path: str) -> dict:
    with open(path) as f:
        return json.load(f)


def setup_ir_leds(pins: list[int], brightness: int) -> None:
    try:
        from gpiozero import PWMLED
        for pin in pins:
            led = PWMLED(pin)
            led.value = brightness / 100.0
            logger.info("IR LED on GPIO%d at %d%%", pin, brightness)
    except Exception as exc:
        logger.warning("IR LED setup failed: %s (non-fatal on dev hardware)", exc)


def run(config: dict, use_webcam: bool, debug: bool, tcp_port: int = 0) -> None:
    from calibration import CalibrationManager
    from camera import CameraCapture, WebcamCapture
    from detector import PCRDetector
    from dwell import DwellDetector
    from hid_output import HIDOutput
    from serial_protocol import SerialProtocol
    from smoother import EMAFilter

    cam_cfg = config["camera"]
    det_cfg = config["detection"]
    smo_cfg = config["smoothing"]
    dwl_cfg = config["dwell"]

    # --- Components ---
    calibration = CalibrationManager()
    detector = PCRDetector(
        glint_threshold_percentile=det_cfg["glint_threshold_percentile"],
        glint_max_area=det_cfg.get("glint_max_area", 200),
        glint_min_separation=det_cfg.get("glint_min_separation", 15),
        glint_max_separation=det_cfg.get("glint_max_separation", 300),
        glint_max_pupil_dist=det_cfg.get("glint_max_pupil_dist", 120),
        lock_radius=det_cfg.get("lock_radius", 80),
        lock_timeout_frames=det_cfg.get("lock_timeout_frames", 10),
        sclera_min_brightness_delta=det_cfg.get("sclera_min_brightness_delta", 30.0),
        pupil_min_radius=det_cfg["pupil_min_radius"],
        pupil_max_radius=det_cfg["pupil_max_radius"],
        pupil_circularity_min=det_cfg["pupil_circularity_min"],
        adaptive_block_size=det_cfg.get("adaptive_block_size", 31),
    )
    roi = det_cfg.get("roi")
    if roi:
        detector.roi = tuple(roi)
    smoother = EMAFilter(alpha=smo_cfg["alpha"])
    hid = HIDOutput()

    tracking_was_lost = True
    calibration_point_index: int = -1
    calibration_samples: list = []

    def on_dwell(x: float, y: float) -> None:
        hid.send_click(x, y)
        serial.send_dwell_fired(x, y)
        logger.debug("Dwell fired at (%.3f, %.3f)", x, y)

    dwell = DwellDetector(
        duration_ms=dwl_cfg["duration_ms"],
        radius_px=dwl_cfg["radius_px"],
        on_dwell=on_dwell,
    )

    def on_command(msg: dict) -> None:
        nonlocal calibration_point_index, calibration_samples

        cmd = msg.get("cmd")
        if cmd == "set_calibration":
            calibration.update(msg["matrix"])
        elif cmd == "set_dwell_ms":
            dwell.duration_ms = int(msg["value"])
        elif cmd == "set_smoothing":
            smoother.alpha = float(msg["alpha"])
        elif cmd == "start_calibration_point":
            calibration_point_index = int(msg["point_index"])
            calibration_samples = []
            logger.info("Calibration point %d started", calibration_point_index)
        else:
            logger.warning("Unknown command: %s", cmd)

    serial = SerialProtocol(
        on_command=on_command,
        tcp_port=tcp_port,
    )
    serial.start()

    # --- IR LEDs ---
    led_cfg = config["ir_leds"]
    setup_ir_leds(led_cfg["gpio_pins"], led_cfg["brightness_pwm"])

    # --- Camera ---
    if use_webcam:
        camera = WebcamCapture(cam_cfg["width"], cam_cfg["height"], cam_cfg["framerate"])
    else:
        camera = CameraCapture(cam_cfg["width"], cam_cfg["height"], cam_cfg["framerate"], cam_cfg.get("rotation", 0))

    logger.info("Tracker ready — entering main loop")

    # --- Shutdown handling ---
    shutdown = False
    ready_sent = False

    def _handle_signal(signum, frame):
        nonlocal shutdown
        shutdown = True

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    # --- Main loop ---
    fps_frames = 0
    fps_t0 = time.monotonic()
    fps = 0.0
    stats_t0 = time.monotonic()

    mjpeg_frame: list = [None]  # shared between main loop and MJPEG server

    if debug:
        import socket as _socket
        import threading
        import cv2

        _HTML = (
            b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\r\n"
            b"<html><body style='background:#000;margin:0'>"
            b"<img src='/stream' style='width:100%'>"
            b"</body></html>"
        )

        def _mjpeg_client(conn: _socket.socket) -> None:
            try:
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\n"
                    b"Content-Type: multipart/x-mixed-replace; boundary=frame\r\n"
                    b"Cache-Control: no-cache\r\n"
                    b"\r\n"
                )
                while True:
                    jpg = mjpeg_frame[0]
                    if jpg is not None:
                        conn.sendall(
                            b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
                            + jpg
                            + b"\r\n"
                        )
                    time.sleep(0.05)
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

        def _mjpeg_server() -> None:
            srv = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
            srv.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
            srv.bind(("0.0.0.0", 8080))
            srv.listen(4)
            while True:
                try:
                    conn, _ = srv.accept()
                    req = conn.recv(4096)
                    if b"/stream" in req:
                        threading.Thread(target=_mjpeg_client, args=(conn,), daemon=True).start()
                    else:
                        conn.sendall(_HTML)
                        conn.close()
                except OSError:
                    break

        threading.Thread(target=_mjpeg_server, daemon=True, name="mjpeg").start()
        logger.info("MJPEG stream: http://<pi-ip>:8080")

    for gray in camera.frames():
        if shutdown:
            break

        # Signal ready on first successful frame
        if not ready_sent:
            _sd_notify("READY=1")
            ready_sent = True

        result = detector.detect(gray)

        # FPS tracking + periodic stats log
        fps_frames += 1
        now = time.monotonic()
        if now - fps_t0 >= 1.0:
            fps = fps_frames / (now - fps_t0)
            fps_frames = 0
            fps_t0 = now
        if now - stats_t0 >= 2.0:
            logger.info("confidence=%.2f fps=%.0f glint=%s pupil=%s",
                        result.confidence, fps,
                        result.glint and f"({result.glint[0]:.0f},{result.glint[1]:.0f})",
                        result.pupil and f"({result.pupil[0]:.0f},{result.pupil[1]:.0f})")
            stats_t0 = now

        # Debug visualisation — always encode so stream shows even when not tracking
        if debug:
            bgr = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)  # type: ignore[name-defined]
            vis = detector.draw_debug(bgr, result)
            _, jpg = cv2.imencode(".jpg", vis)  # type: ignore[name-defined]
            mjpeg_frame[0] = jpg.tobytes()

        # Serial: tracking event (every frame, rate limited by camera)
        serial.send_tracking(result.glint, result.pupil, result.confidence, fps)

        if result.confidence < 0.5:
            if not tracking_was_lost:
                tracking_was_lost = True
                dwell.reset()
                smoother.reset()
                serial.send_tracking_lost()
            _sd_notify("WATCHDOG=1")
            continue

        if tracking_was_lost:
            tracking_was_lost = False
            serial.send_tracking_acquired()

        # Calibration sample collection
        if calibration_point_index >= 0 and result.raw_gaze is not None:
            calibration_samples.append(result.raw_gaze)
            serial.send_calibration_sample(calibration_point_index, result.raw_gaze)
            if len(calibration_samples) >= 30:
                calibration_point_index = -1

        # Apply calibration → screen coords
        if result.raw_gaze is not None:
            screen = calibration.apply(result.raw_gaze)
            if screen is not None:
                sx, sy = smoother.update(*screen)
                dwell.update(sx, sy, result.confidence)
                hid.send_position(sx, sy)

        # Systemd watchdog keepalive
        _sd_notify("WATCHDOG=1")


    # Cleanup
    camera.stop()
    hid.close()
    serial.stop()
    logger.info("Tracker shut down cleanly")


def main() -> None:
    parser = argparse.ArgumentParser(description="EyeGaze Tracker Service")
    parser.add_argument(
        "--config",
        default=os.path.join(os.path.dirname(__file__), "..", "config", "defaults.json"),
        help="Path to config JSON",
    )
    parser.add_argument("--webcam", action="store_true", help="Use webcam instead of Pi camera (dev mode)")
    parser.add_argument("--debug", action="store_true", help="Stream annotated frames as MJPEG on port 8080")
    parser.add_argument(
        "--tcp-port", type=int, default=None,
        help="Unauthenticated TCP command port for dev tools, 0 = off "
             f"(default: config value, or {DEBUG_TCP_PORT} with --debug)",
    )
    parser.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    args = parser.parse_args()

    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )

    config = load_config(args.config)

    # The TCP link has no authentication, so it stays off unless asked for.
    tcp_port = args.tcp_port
    if tcp_port is None:
        tcp_port = config.get("serial", {}).get("tcp_port", 0)
        if args.debug and not tcp_port:
            tcp_port = DEBUG_TCP_PORT

    run(config, use_webcam=args.webcam, debug=args.debug, tcp_port=tcp_port)


if __name__ == "__main__":
    main()
