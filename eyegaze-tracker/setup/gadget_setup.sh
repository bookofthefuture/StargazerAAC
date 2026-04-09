#!/bin/bash
# gadget_setup.sh — Configure USB composite gadget via configfs
#
# Creates two USB functions:
#   1. HID absolute digitizer (gaze position → pointer input)
#   2. CDC ACM serial port (calibration and diagnostics)
#
# Must run as root before the tracker service starts.
# On failure, exits non-zero so systemd can handle the dependency.

set -euo pipefail

GADGET_DIR="/sys/kernel/config/usb_gadget/eyegaze"

# ------------------------------------------------------------------
# Load required kernel modules
# ------------------------------------------------------------------
modprobe libcomposite
modprobe usb_f_hid
modprobe usb_f_acm

# ------------------------------------------------------------------
# Create gadget
# ------------------------------------------------------------------
mkdir -p "${GADGET_DIR}"
cd "${GADGET_DIR}"

echo 0x1d6b > idVendor   # Linux Foundation
echo 0x0104 > idProduct  # Multifunction Composite Gadget
echo 0x0100 > bcdDevice
echo 0x0200 > bcdUSB

# ------------------------------------------------------------------
# Strings
# ------------------------------------------------------------------
mkdir -p strings/0x409
echo "StargazerAAC"      > strings/0x409/manufacturer
echo "EyeGaze Tracker"   > strings/0x409/product
echo "$(cat /proc/cpuinfo | grep Serial | awk '{print $3}')" > strings/0x409/serialnumber 2>/dev/null || echo "0000000000000001" > strings/0x409/serialnumber

# ------------------------------------------------------------------
# Configuration
# ------------------------------------------------------------------
mkdir -p configs/c.1/strings/0x409
echo "EyeGaze Composite" > configs/c.1/strings/0x409/configuration
echo 250 > configs/c.1/MaxPower

# ------------------------------------------------------------------
# Function 1: HID absolute digitizer
# ------------------------------------------------------------------
mkdir -p functions/hid.usb0
echo 0 > functions/hid.usb0/protocol       # None (not keyboard/mouse)
echo 0 > functions/hid.usb0/subclass       # None
echo 6 > functions/hid.usb0/report_length  # 6-byte report

# HID report descriptor: absolute digitizer
# Usage Page (Generic Desktop), Usage (Digitizer),
# X axis absolute 16-bit 0-32767, Y axis absolute 16-bit 0-32767,
# Button 1 (dwell click)
cat > functions/hid.usb0/report_desc << 'EOF'
\x05\x01  # Usage Page (Generic Desktop)
\x09\x02  # Usage (Mouse)
\xa1\x01  # Collection (Application)
\x09\x01  #   Usage (Pointer)
\xa1\x00  #   Collection (Physical)
\x05\x09  #     Usage Page (Buttons)
\x19\x01  #     Usage Minimum (1)
\x29\x01  #     Usage Maximum (1)
\x15\x00  #     Logical Minimum (0)
\x25\x01  #     Logical Maximum (1)
\x75\x01  #     Report Size (1)
\x95\x01  #     Report Count (1)
\x81\x02  #     Input (Data, Variable, Absolute)
\x75\x07  #     Report Size (7) - padding
\x95\x01  #     Report Count (1)
\x81\x03  #     Input (Constant)
\x05\x01  #     Usage Page (Generic Desktop)
\x09\x30  #     Usage (X)
\x09\x31  #     Usage (Y)
\x16\x00\x00  #  Logical Minimum (0)
\x26\xff\x7f  #  Logical Maximum (32767)
\x75\x10  #     Report Size (16)
\x95\x02  #     Report Count (2)
\x81\x02  #     Input (Data, Variable, Absolute)
\x75\x08  #     Report Size (8) - padding byte
\x95\x01  #     Report Count (1)
\x81\x03  #     Input (Constant)
\xc0      #   End Collection
\xc0      # End Collection
EOF

# Write the descriptor as raw bytes using Python (handles hex escapes correctly)
python3 -c "
import sys
desc = bytes([
    0x05, 0x01,        # Usage Page (Generic Desktop)
    0x09, 0x02,        # Usage (Mouse)
    0xa1, 0x01,        # Collection (Application)
    0x09, 0x01,        #   Usage (Pointer)
    0xa1, 0x00,        #   Collection (Physical)
    0x05, 0x09,        #     Usage Page (Buttons)
    0x19, 0x01,        #     Usage Minimum (1)
    0x29, 0x01,        #     Usage Maximum (1)
    0x15, 0x00,        #     Logical Minimum (0)
    0x25, 0x01,        #     Logical Maximum (1)
    0x75, 0x01,        #     Report Size (1)
    0x95, 0x01,        #     Report Count (1)
    0x81, 0x02,        #     Input (Data, Variable, Absolute)
    0x75, 0x07,        #     Report Size (7 - padding)
    0x95, 0x01,        #     Report Count (1)
    0x81, 0x03,        #     Input (Constant)
    0x05, 0x01,        #     Usage Page (Generic Desktop)
    0x09, 0x30,        #     Usage (X)
    0x09, 0x31,        #     Usage (Y)
    0x16, 0x00, 0x00,  #     Logical Minimum (0)
    0x26, 0xff, 0x7f,  #     Logical Maximum (32767)
    0x75, 0x10,        #     Report Size (16)
    0x95, 0x02,        #     Report Count (2)
    0x81, 0x02,        #     Input (Data, Variable, Absolute)
    0x75, 0x08,        #     Report Size (8 - padding)
    0x95, 0x01,        #     Report Count (1)
    0x81, 0x03,        #     Input (Constant)
    0xc0,              #   End Collection
    0xc0,              # End Collection
])
sys.stdout.buffer.write(desc)
" > functions/hid.usb0/report_desc

ln -sf functions/hid.usb0 configs/c.1/

# ------------------------------------------------------------------
# Function 2: CDC ACM serial
# ------------------------------------------------------------------
mkdir -p functions/acm.usb0
ln -sf functions/acm.usb0 configs/c.1/

# ------------------------------------------------------------------
# Bind to UDC (USB Device Controller)
# ------------------------------------------------------------------
UDC=$(ls /sys/class/udc | head -1)
if [ -z "${UDC}" ]; then
    echo "ERROR: No UDC found — is the Pi Zero USB gadget mode enabled?" >&2
    exit 1
fi
echo "${UDC}" > UDC

echo "USB gadget configured: HID digitizer + CDC ACM serial on ${UDC}"
