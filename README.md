# StargazerAAC

Open-source, low-cost eye gaze input and AAC (Augmentative and Alternative Communication) system for people with Motor Neurone Disease and similar conditions.

## Components

| Component | Description |
|---|---|
| [`eyegaze-tracker/`](eyegaze-tracker/) | Pi Zero 2W firmware — eye tracking, USB HID output |
| `eyegaze-aac/` | Android app — AAC symbol grid, calibration, TTS *(coming soon)* |

## How it works

A Raspberry Pi Zero 2W with a Pi NoIR camera and IR LEDs tracks the user's eye using the Pupil Corneal Reflection (PCR) technique. The Pi presents itself as a USB absolute pointing device — Android sees it as a mouse, no special drivers needed. A dwell selection mechanism (hold gaze steady for ~1 second) replaces clicking.

The Android app provides an AAC symbol grid. The user gazes at symbols to communicate; the app speaks selections via TTS.

## EyeGaze Tracker

### Quick start (development)

```bash
cd eyegaze-tracker
pip install opencv-python numpy
python tracker/main.py --webcam --debug
```

This runs the detector with your laptop webcam and displays a debug window showing detected glint (yellow) and pupil (red) with the gaze vector.

### Pi Zero deployment

Flash the latest `.img.gz` release to a microSD card. No further setup required.

Or, on a fresh Pi OS Lite install:

```bash
sudo bash eyegaze-tracker/setup/install.sh
sudo reboot
```

### Repository structure

```
eyegaze-tracker/
├── setup/
│   ├── gadget_setup.sh          # USB gadget configfs setup (runs at boot)
│   ├── eyegaze-gadget.service   # systemd unit for gadget setup
│   ├── eyegaze-tracker.service  # systemd unit for tracker
│   └── install.sh               # Full setup script for fresh Pi OS Lite
├── tracker/
│   ├── main.py                  # Entry point and service loop
│   ├── camera.py                # picamera2 / webcam capture abstraction
│   ├── detector.py              # PCR pupil + glint detection (OpenCV)
│   ├── calibration.py           # Affine transform application and storage
│   ├── smoother.py              # Exponential moving average filter
│   ├── dwell.py                 # Dwell detection and click emission
│   ├── hid_output.py            # HID report writer (/dev/hidg0)
│   └── serial_protocol.py       # CDC serial JSON protocol handler
├── config/
│   └── defaults.json            # Default parameters
└── image/
    ├── build.sh                 # pi-gen image build entry point
    └── stage-eyegaze/           # Custom pi-gen stage
```

### Serial protocol

Newline-delimited JSON over USB CDC ACM (`/dev/ttyGS0` on Pi, `/dev/ttyACM0` on Android).

**Android → Pi:**
```json
{"cmd": "set_calibration", "matrix": [[a,b,c],[d,e,f]]}
{"cmd": "set_dwell_ms", "value": 1000}
{"cmd": "set_smoothing", "alpha": 0.3}
{"cmd": "start_calibration_point", "point_index": 0}
```

**Pi → Android:**
```json
{"event": "tracking", "glint": [142, 98], "pupil": [138, 104], "confidence": 0.92, "fps": 58}
{"event": "calibration_sample", "point_index": 0, "raw": [0.34, 0.41]}
{"event": "dwell_fired", "x": 0.52, "y": 0.48}
{"event": "tracking_lost"}
{"event": "tracking_acquired"}
```

## Licence

MIT. ARASAAC pictograms are © Sergio Palao / ARASAAC, licensed for non-commercial use.

## Design philosophy

Reliability above all else. This is assistive technology for someone who cannot move or speak. It must work every time, immediately, without fuss.
