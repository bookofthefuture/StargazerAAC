# Hardware notes: moving off the Pi

Working notes, January 2027. Figures marked *(estimate)* have not been measured.

## Where things stand

- Tested so far on a Pi 3 with a Pi NoIR camera (probably a v1 / OV5647 module) and IR LEDs on GPIO 17 and 27. The Pi Zero 2W was the intended target.
- Pupil radius was about 7 px at 40 cm, at 640x480.
- A Pi 3 Model B or B+ cannot act as a USB device, so USB HID and serial output need a Zero 2W.
- **Open problem:** tracking after calibration was unreliable. Two theories:
  - The detector swaps between left and right eye during calibration. To check, recalibrate and watch the pupil X position in the log for jumps between two distinct ranges.
  - Sampling started before the eye had settled on the dot. The calibration tool now waits 0.8 s and uses the median, but this has not been tested with a real eye.

## Idea: use a Windows Hello camera

A cheap USB Windows Hello camera has an IR sensor and IR LEDs in one unit. We have one to test; its model is not recorded yet.

**For**
- No wiring, and the detector only needs grayscale frames.
- A tablet or PC could read the camera directly, removing the SD image, boot time and USB gadget work.
- On Android, this means porting the detector, and controlling other apps would need an AccessibilityService.

**Risks**
1. **Resolution (main concern).** These cameras frame a whole face, often at about 640x360 with a wide lens. Expect a pupil radius of about 2 px at 50 cm *(estimate)*; `pupil_min_radius` is 4. Looking across the whole screen may move the pupil-glint vector only 2-3 px *(estimate)*.
2. **Bright pupils.** LEDs close to the lens can make pupils glow. The detector looks for dark pupils.
3. **Flashing LEDs.** Many light only alternate frames, halving the useful frame rate, often to about 15 fps.
4. **Access.** The IR feed is usually separate from the colour feed, and the LEDs may need a special command to turn on. Android support is the least certain.

## Test plan

On native Linux, such as the Pi 3 (USB cameras are awkward under WSL), with `v4l-utils` installed:

```
v4l2-ctl --list-devices
v4l2-ctl -d /dev/videoN --list-formats-ext
```

1. Find the IR feed: look for `GREY` or a similar format.
2. Capture frames at the real viewing distance.
3. Check whether the LEDs are on, whether they flash on alternate frames, and whether pupils look dark or bright.
4. Measure the pupil radius.

| Pupil radius | Decision |
|---|---|
| 6 px or more | Worth pursuing with this camera |
| 4-5 px | Marginal: try it closer, or at a higher resolution |
| 3 px or less | Wrong camera, but the plan still holds: see below |

`--webcam` always opens camera 0, which may be the colour feed. Testing the IR feed with the tracker needs a small change to pass `device` to `WebcamCapture` in `tracker/main.py`.

## Fallback camera

A USB (UVC) mono global-shutter camera, such as an OV9281 module, with a swappable narrow lens, plus the existing IR LEDs. A narrower lens puts more pixels on the eye but leaves less room for head movement.

## Still to decide

- Run on the tablet itself, or on a Windows PC?
- Which Hello camera model is it?
- Which LEDs (wavelength) and resistors are in use on the Pi rig?
