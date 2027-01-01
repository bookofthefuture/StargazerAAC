# EyeGaze AAC Project — Engineering Brief for Claude Code

## Project Overview

An open-source, low-cost eye gaze input system for people with Motor Neurone Disease (MND) and similar conditions. The system consists of two components:

1. **EyeGaze Tracker** — firmware for a Raspberry Pi Zero 2W + Pi NoIR camera that performs real-time eye tracking and presents as a USB input device
2. **EyeGaze AAC** — an Android app that consumes tracker input, provides AAC (Augmentative and Alternative Communication) symbol grids, and speaks selected phrases via TTS

The design philosophy is reliability above all else. This is assistive technology for someone who cannot move or speak. It must work every time, immediately, without fuss.

---

## Hardware Context

- **Pi Zero 2W** with Pi NoIR camera (CSI ribbon cable)
- **IR LEDs** (850nm recommended) wired to GPIO pins with appropriate current-limiting resistors, positioned to illuminate the user's eye
- **Android tablet** connected via USB-C OTG cable to the Pi Zero's USB port
- The Pi Zero acts as a USB peripheral; the Android tablet is the USB host

The Pi NoIR camera has the IR cut filter removed, making it sensitive to near-IR light. The IR LEDs create a corneal reflection (Purkinje image) that is the anchor point for gaze calculation.

---

## Component 1: EyeGaze Tracker (Pi Zero 2W Firmware)

### Goal

Boot fast, track reliably, output gaze position as a standard USB absolute pointing device. No screen, no GUI, no unnecessary services. This is a dedicated appliance.

### Tech Stack

- **OS:** Raspberry Pi OS Lite 64-bit (minimal image)
- **Camera:** `libcamera` (picamera2 Python bindings)
- **Vision:** OpenCV (Python) for pupil and corneal reflection detection
- **USB gadget:** Linux USB gadget framework via `configfs`, presenting a composite device:
  - **HID absolute digitizer** (for gaze position → pointer input)
  - **CDC ACM serial** (for calibration protocol and diagnostics)
- **Service management:** systemd, single service, no desktop

### Boot Optimisation Requirements

Target: under 10 seconds from power-on to tracking active.

Apply the following:

- Disable all unnecessary systemd services: bluetooth, wifi (if not needed), triggerhappy, avahi, etc.
- Set `boot_delay=0` and `disable_splash=1` in `/boot/config.txt`
- Mount root filesystem read-only (overlay filesystem) to eliminate SD card wear and filesystem check delays
- Use `systemd-analyze` to identify and eliminate remaining bottlenecks
- The tracker service should be a `Type=simple` systemd unit with `After=local-fs.target`, no network dependency
- IR LEDs should be enabled at service start via GPIO (use `RPi.GPIO` or `gpiozero`)

### Eye Tracking Algorithm — Pupil Corneal Reflection (PCR)

This is the standard technique used in all professional IR eye trackers. It is robust, fast, and does not require ML inference.

**Algorithm:**

1. Capture frame from Pi NoIR camera at minimum 30fps (aim for 60fps if Pi Zero 2W can sustain it at reduced resolution — test at 320×240 first)
2. Convert to grayscale
3. Apply Gaussian blur to reduce noise
4. **Locate corneal reflection (Purkinje image):** The IR LED creates a small, very bright specular reflection on the cornea. Threshold the image at high intensity (e.g. top 1%) to isolate this bright spot. Find its centroid. This is the glint position.
5. **Locate pupil:** The pupil appears as a dark, roughly circular region. Apply adaptive thresholding or a fixed low threshold. Use `cv2.HoughCircles` or contour detection with area and circularity filters to find the pupil. Find its centroid.
6. **Gaze vector:** The vector from glint to pupil centre encodes gaze direction. Apply a calibration affine transform (provided over serial by the Android app) to map this vector to normalised screen coordinates [0.0–1.0, 0.0–1.0].
7. **Smoothing:** Apply an exponential moving average to the output coordinates to reduce jitter without introducing lag. Tunable parameter.
8. **Dwell detection:** If the smoothed gaze position remains within a configurable radius for a configurable duration (default: 1.0 second), emit a "dwell click" (HID button press + release). Reset the dwell timer on movement.

**Reference implementations to study:**
- [GazeTracking](https://github.com/antoinelame/GazeTracking) — Python/OpenCV gaze tracking, good reference for pupil detection approach
- [Pupil Labs Core](https://github.com/pupil-labs/pupil) — open source, more complex but excellent reference for PCR and calibration math
- [OpenCV eye detection tutorials](https://docs.opencv.org/4.x/) — for Haar cascade and circle detection baselines

### USB Gadget Configuration

Use Linux `configfs` to set up the composite USB gadget at boot. This is done via a shell script run before the tracker service starts.

**Composite device presents two functions:**

#### Function 1: HID Absolute Digitizer

Do NOT use a standard relative mouse descriptor. Use an **absolute pointing device** (digitizer/tablet) descriptor. This maps directly to screen coordinates without drift.

HID report descriptor should define:
- Usage Page: Generic Desktop
- Usage: Digitizer (or Pointer with absolute axes)
- X axis: absolute, 16-bit, logical range 0–32767
- Y axis: absolute, 16-bit, logical range 0–32767
- Button 1: 1-bit (for dwell click)

The Python tracker sends HID reports by writing to `/dev/hidg0`.

Report format (6 bytes):
```
[buttons: 1 byte] [X low: 1 byte] [X high: 1 byte] [Y low: 1 byte] [Y high: 1 byte] [padding: 1 byte]
```

Reference: [Linux USB HID gadget documentation](https://www.kernel.org/doc/html/latest/usb/gadget_hid.html)

#### Function 2: CDC ACM Serial

Presents as a standard USB serial port (`/dev/ttyGS0` on Pi, appears as `/dev/ttyACM0` or similar on Android).

Used for:
- Receiving calibration data from Android app (affine transform matrix)
- Receiving configuration updates (dwell duration, smoothing factor, IR LED brightness)
- Sending diagnostics (FPS, tracking confidence, glint/pupil positions for calibration UI visualisation)

**Serial protocol:** newline-delimited JSON. Simple, human-readable, easy to debug.

Example messages (Pi ← Android):
```json
{"cmd": "set_calibration", "matrix": [[a, b, c], [d, e, f], [0, 0, 1]]}
{"cmd": "set_dwell_ms", "value": 1000}
{"cmd": "set_smoothing", "alpha": 0.3}
{"cmd": "start_calibration_point", "point_index": 0}
```

Example messages (Pi → Android):
```json
{"event": "tracking", "glint": [142, 98], "pupil": [138, 104], "confidence": 0.92, "fps": 58}
{"event": "calibration_sample", "point_index": 0, "raw": [0.34, 0.41]}
{"event": "dwell_fired", "x": 0.52, "y": 0.48}
{"event": "tracking_lost"}
{"event": "tracking_acquired"}
```

### Reliability Requirements

- If the camera feed is lost, restart libcamera capture automatically without crashing the service
- If tracking is lost (e.g. user looks away, blinks), emit `tracking_lost` event and hold last known position — do not send erratic coordinates
- If the USB connection is dropped, gracefully handle `/dev/hidg0` write errors and resume when reconnected
- Log to systemd journal only (no file I/O on read-only filesystem)
- Watchdog: enable systemd watchdog (`WatchdogSec=10`) so the service is restarted if it hangs

### Distributable SD Card Image

**The Pi tracker must be distributable as a flashable `.img` file.** Users should be able to flash it to a microSD card (e.g. via Raspberry Pi Imager or Balena Etcher) and have a fully working tracker with no further setup required.

**Build process (CI/automated):**

Use **pi-gen** (the official Raspberry Pi OS build tool) or **CustomPiOS** to produce a reproducible image:

- [pi-gen](https://github.com/RPi-Distro/pi-gen) — the official tool, used to build Raspberry Pi OS itself. Define custom stages that install dependencies, copy tracker code, configure USB gadget, and enable the systemd service.
- [CustomPiOS](https://github.com/guysoft/CustomPiOS) — a more modular alternative, easier to layer on top of an existing base image.

The image build pipeline should:
1. Start from Raspberry Pi OS Lite 64-bit (minimal base)
2. Install Python dependencies (`picamera2`, `opencv-python`, `RPi.GPIO`)
3. Run `gadget_setup.sh` configuration
4. Enable `eyegaze-tracker.service` via systemd
5. Apply all fast-boot optimisations
6. Configure read-only root filesystem
7. Write default `config/defaults.json`
8. Set up automatic IR LED GPIO pin configuration
9. Output a compressed `.img.gz` file suitable for direct flashing

The resulting image should require zero user interaction: flash → insert SD card → plug in camera ribbon → connect USB to Android tablet → done.

**First-boot configuration:** If a calibration matrix is not yet stored (first use), the tracker should boot into a "waiting for calibration" state, still emitting raw HID pointer events so the Android app can initiate the calibration flow.

**GitHub Actions** should automate the image build on each tagged release, publishing the `.img.gz` as a release asset.

### Repository Structure

```
eyegaze-tracker/
├── setup/
│   ├── gadget_setup.sh        # configfs USB gadget initialisation (run at boot)
│   ├── install.sh             # full setup script for fresh Pi OS Lite image
│   └── eyegaze-tracker.service  # systemd unit file
├── tracker/
│   ├── main.py                # entry point, arg parsing, service loop
│   ├── camera.py              # libcamera/picamera2 capture abstraction
│   ├── detector.py            # PCR pupil + glint detection (OpenCV)
│   ├── calibration.py         # affine transform application and storage
│   ├── smoother.py            # EMA smoothing
│   ├── dwell.py               # dwell detection and click emission
│   ├── hid_output.py          # HID report writer (/dev/hidg0)
│   └── serial_protocol.py     # CDC serial JSON protocol handler
├── config/
│   └── defaults.json          # default parameters
├── image/
│   ├── build.sh               # pi-gen or CustomPiOS build entry point
│   ├── stage-eyegaze/         # custom pi-gen stage
│   │   ├── 00-packages        # apt packages to install
│   │   ├── 01-run.sh          # setup commands
│   │   └── files/             # files to copy into image
│   └── .github/workflows/
│       └── build-image.yml    # GitHub Actions CI for image release
└── README.md
```

---

## Component 2: EyeGaze AAC (Android App)

### Goal

An Android application that:
1. Reads gaze input from the Pi Zero (via HID — handled automatically by Android) and serial configuration link (via CDC ACM)
2. Provides a calibration UI
3. Provides an AAC symbol grid for communication
4. Speaks selected phrases and words via TTS
5. Allows navigation of the Android system via gaze (optional, Phase 2)

### Tech Stack

- **Language:** Kotlin
- **Min SDK:** Android 8.0 (API 26) — broad compatibility
- **USB host:** Android `UsbManager` API for CDC serial; HID input handled automatically by Android's `InputManager`
- **TTS:** Android `TextToSpeech` API (built-in, no dependency)
- **UI:** Jetpack Compose
- **USB Serial library:** [usb-serial-for-android](https://github.com/mik3y/usb-serial-for-android) — mature, widely used, handles CDC ACM

### Architecture

The app has three distinct modes, selectable from a persistent bottom bar:

1. **AAC Mode** — full-screen symbol grid for communication (primary mode)
2. **Calibration Mode** — guides user through calibration points, sends matrix to Pi
3. **Settings Mode** — adjust dwell time, smoothing, grid configuration

### How Gaze Input Works on Android

When the Pi Zero USB gadget is connected via OTG:
- Android automatically recognises the HID absolute digitizer and routes it through its `InputManager` as a pointer/touch source
- A hardware cursor (pointer) will appear on screen, driven by gaze position
- The app does NOT need to read raw HID data — Android handles this entirely
- The app receives standard `MotionEvent` pointer events and click events from dwell selection
- The app should therefore be designed as a **standard touch/click UI** — gaze input is transparent at the app level

This is the key design insight: **the Pi handles all eye tracking complexity; Android sees it as a mouse**.

### CDC Serial Connection

On connection, the app should:
1. Enumerate USB devices via `UsbManager` and find the CDC ACM device (the Pi's serial port)
2. Request USB permission if not already granted
3. Open the serial port at 115200 baud, 8N1
4. Start a background coroutine reading JSON lines from the Pi
5. Send the stored calibration matrix (if one exists) immediately on connection

### Calibration UI

Calibration maps raw gaze vectors (from Pi serial stream) to screen coordinates.

**5-point calibration:** Display a target dot sequentially at 5 positions (4 corners + centre). For each point:
1. Display the target
2. Send `{"cmd": "start_calibration_point", "point_index": N}` over serial
3. Collect 30 raw gaze samples from Pi serial (`calibration_sample` events)
4. Average the samples for that point

After all 5 points: compute an affine transform (or homography for better accuracy) mapping raw gaze space to screen space. Use OpenCV's `getAffineTransform` logic — implement in Kotlin or use a small OpenCV Android dependency.

Send the resulting matrix to Pi: `{"cmd": "set_calibration", "matrix": [...]}`.

Store the matrix in Android SharedPreferences. Resend on every reconnection.

**Reference:** Study how [OptiKey](https://github.com/OptiKey/OptiKey) implements its calibration flow for UX inspiration — it is specifically designed for MND users and has been refined based on real user feedback.

### AAC Grid UI

**Layout:** Full-screen grid of symbol tiles. Default: 4×3 (landscape). Configurable.

Each tile has:
- A symbol image (use [ARASAAC](https://arasaac.org/) open-source pictogram set — free for non-commercial use, 14,000+ symbols, available as a downloadable set)
- A text label below the symbol
- A dwell progress indicator (arc or fill animation showing dwell progress, driven by Pi serial `tracking` events with position data)

**Interaction model:**
- Gaze on a tile → dwell indicator animates
- Dwell completes (Pi fires click via HID) → tile is selected → TTS speaks the label
- Alternatively: category tiles navigate to sub-grids (e.g. "Feelings" → grid of feeling words)

**Grid content:** Ship with a sensible default grid covering basic needs (yes/no, greetings, needs, feelings, common phrases). Make the grid fully editable via a companion configuration UI. Store grid definitions as JSON.

**Reference:** Study [CommunicoTot](https://github.com/) and the [ACAT project](https://github.com/intel/acat) (Intel, open source) for AAC grid interaction patterns. OptiKey's keyboard layout is also highly relevant for understanding dwell-optimised UI design.

### TTS Implementation

```kotlin
val tts = TextToSpeech(context) { status ->
    if (status == TextToSpeech.SUCCESS) {
        tts.language = Locale.UK  // or user preference
        tts.setSpeechRate(0.85f)  // slightly slower for clarity
    }
}

// On tile selection:
tts.speak(tile.label, TextToSpeech.QUEUE_FLUSH, null, tile.id)
```

Allow the user to select from installed TTS voices in Settings. Consider [RHVoice](https://github.com/RHVoice/RHVoice) as an open-source offline TTS option if the user wants a voice that sounds more natural than the Android default.

### Gaze Cursor Overlay (Important UX Detail)

Android will show a standard system mouse cursor when the HID device is connected. This is fine as a starting point but consider implementing an `AccessibilityService` overlay that:
- Draws a custom gaze cursor (larger, more visible than default)
- Shows a dwell countdown ring around the cursor
- This requires the user to enable the Accessibility Service in Android settings — add a setup prompt in the app

The `tracking` events from Pi serial (which include current gaze position) can drive this overlay independently of the HID cursor, allowing the dwell ring to be shown without needing to intercept HID events.

### Settings Screen

- Dwell duration (slider, 500ms–3000ms)
- Dwell radius (how much movement resets dwell timer)
- Smoothing factor
- Grid columns / rows
- TTS voice selection
- TTS speech rate
- Re-run calibration button
- Connection status indicator

### USB Permissions and Connection Lifecycle

Android requires explicit user permission to access USB devices. On first connection:
1. Register a `BroadcastReceiver` for `USB_DEVICE_ATTACHED`
2. Request permission via `UsbManager.requestPermission()`
3. On permission granted, open the serial connection
4. Show a persistent connection status indicator (connected/disconnected/calibration needed)

Use `ACTION_USB_DEVICE_ATTACHED` intent filter in the manifest so the app launches automatically when the Pi is plugged in.

### Repository Structure

```
eyegaze-aac/
├── app/src/main/
│   ├── kotlin/com/eyegaze/aac/
│   │   ├── MainActivity.kt
│   │   ├── ui/
│   │   │   ├── AACGridScreen.kt       # main AAC grid
│   │   │   ├── CalibrationScreen.kt   # calibration flow
│   │   │   ├── SettingsScreen.kt
│   │   │   └── components/
│   │   │       ├── TileView.kt        # single AAC tile with dwell indicator
│   │   │       └── DwellCursor.kt     # custom cursor overlay
│   │   ├── service/
│   │   │   ├── TrackerConnection.kt   # USB serial + HID connection management
│   │   │   ├── CalibrationManager.kt  # calibration logic and persistence
│   │   │   └── GazeCursorService.kt   # AccessibilityService for cursor overlay
│   │   ├── tts/
│   │   │   └── SpeechManager.kt       # TTS abstraction
│   │   ├── data/
│   │   │   ├── GridRepository.kt      # AAC grid content (JSON-backed)
│   │   │   └── SettingsRepository.kt  # SharedPreferences wrapper
│   │   └── model/
│   │       ├── GridTile.kt
│   │       └── TrackerEvent.kt
│   ├── assets/
│   │   ├── grids/default.json         # default AAC grid definition
│   │   └── symbols/                   # ARASAAC pictograms (subset)
│   └── res/
└── README.md
```

---

## Interface Specification Summary

| Channel | Direction | Purpose |
|---|---|---|
| USB HID Absolute Digitizer | Pi → Android | Gaze position (pointer) + dwell clicks |
| USB CDC ACM Serial (JSON) | Android → Pi | Calibration matrix, config parameters |
| USB CDC ACM Serial (JSON) | Pi → Android | Tracking data, calibration samples, status |

**The HID channel is the primary gaze input. Android treats it identically to a USB mouse/tablet — no special code required in the app to read it.**

---

## Open Source Dependencies Summary

### Pi Zero (Python)
- `picamera2` — libcamera Python bindings
- `opencv-python` — pupil/glint detection
- `RPi.GPIO` or `gpiozero` — IR LED control
- Standard Linux `configfs` for USB gadget (no extra packages)

### Android (Kotlin)
- [usb-serial-for-android](https://github.com/mik3y/usb-serial-for-android) — CDC serial
- Android Jetpack (Compose, Lifecycle, ViewModel)
- Android `TextToSpeech` (built-in)
- [RHVoice](https://github.com/RHVoice/RHVoice) (optional, better offline TTS)
- [ARASAAC pictogram set](https://arasaac.org/) — AAC symbols

### Key Reference Projects (study, don't copy blindly)
- [OptiKey](https://github.com/OptiKey/OptiKey) — gold standard for MND-specific AAC UX, calibration flow, dwell interaction design
- [GazeTracking](https://github.com/antoinelame/GazeTracking) — clean Python PCR implementation
- [Pupil Labs Core](https://github.com/pupil-labs/pupil) — rigorous open source eye tracking, especially calibration math
- [ACAT (Intel)](https://github.com/intel/acat) — open source AAC, Windows but good reference for grid/phrase architecture

---

## Development Order Recommendation

1. Get PCR detection working on Pi with a test script (visualise with OpenCV `imshow` over SSH X11 initially)
2. Implement USB HID gadget — verify Android sees a pointer moving with gaze
3. Add CDC serial and implement calibration protocol
4. Build Android calibration screen and verify end-to-end
5. Build AAC grid with dwell selection and TTS
6. Implement fast boot and reliability hardening
7. Add gaze cursor overlay via AccessibilityService
8. Polish, edge cases, settings persistence

---

## Important UX Notes (from OptiKey's experience with MND users)

- Dwell time must be user-configurable — fatigue and condition progression change what's usable
- Avoid hover states that activate unintentionally; require deliberate, sustained gaze
- Tiles must be large — gaze accuracy degrades with fatigue; tiny targets are unusable
- Provide a "sleep" mode the user can trigger by looking at a persistent corner zone, to avoid accidental activation when they're not intending to communicate
- Consider a "back" tile always present for navigating out of sub-grids
- Tracking loss should never fire a click — the Pi must be conservative about emitting dwell events when confidence is low
