#!/bin/bash
# install.sh — Full setup script for a fresh Raspberry Pi OS Lite image
#
# Run as root on the Pi after first boot, or called from the pi-gen stage.
# Idempotent — safe to run multiple times.
#
# Usage:
#   sudo bash install.sh             # development mode (default)
#   sudo bash install.sh --production  # locks down for deployment

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(dirname "${SCRIPT_DIR}")"
INSTALL_DIR="/opt/eyegaze-tracker"
SERVICE_USER="eyegaze"
PRODUCTION=false

for arg in "$@"; do
    [[ "${arg}" == "--production" ]] && PRODUCTION=true
done

if ${PRODUCTION}; then
    echo "=== EyeGaze Tracker Install (PRODUCTION) ==="
else
    echo "=== EyeGaze Tracker Install (development) ==="
fi

# ------------------------------------------------------------------
# System packages
# ------------------------------------------------------------------
apt-get update -qq
apt-get install -y --no-install-recommends \
    python3-pip \
    python3-venv \
    python3-libcamera \
    python3-picamera2 \
    python3-opencv \
    python3-gpiozero \
    python3-rpi.gpio \
    python3-sdnotify \
    libopenblas-dev \
    libopencv-dev

# ------------------------------------------------------------------
# Create service user
# ------------------------------------------------------------------
if ! id "${SERVICE_USER}" &>/dev/null; then
    useradd --system --no-create-home --shell /usr/sbin/nologin "${SERVICE_USER}"
fi

# Add to required groups for hardware access
usermod -aG video,gpio,dialout "${SERVICE_USER}"

# ------------------------------------------------------------------
# Install tracker code
# ------------------------------------------------------------------
mkdir -p "${INSTALL_DIR}"
cp -r "${REPO_DIR}/tracker" "${REPO_DIR}/config" "${INSTALL_DIR}/"
cp -r "${REPO_DIR}/setup" "${INSTALL_DIR}/"
chmod +x "${INSTALL_DIR}/setup/gadget_setup.sh"

# ------------------------------------------------------------------
# Python virtual environment
# ------------------------------------------------------------------
python3 -m venv --system-site-packages "${INSTALL_DIR}/venv"
"${INSTALL_DIR}/venv/bin/pip" install --quiet sdnotify

# ------------------------------------------------------------------
# Writable runtime directory (tmpfs on read-only rootfs)
# ------------------------------------------------------------------
mkdir -p /run/eyegaze
chown "${SERVICE_USER}:${SERVICE_USER}" /run/eyegaze

if ! grep -q "eyegaze" /etc/fstab; then
    echo "tmpfs /run/eyegaze tmpfs defaults,noatime,size=4m 0 0" >> /etc/fstab
fi

# ------------------------------------------------------------------
# Enable USB gadget mode in config.txt
# ------------------------------------------------------------------
CONFIG_TXT="/boot/firmware/config.txt"
if [ ! -f "${CONFIG_TXT}" ]; then
    CONFIG_TXT="/boot/config.txt"
fi

if ! grep -q "^dtoverlay=dwc2$" "${CONFIG_TXT}"; then
    echo "dtoverlay=dwc2" >> "${CONFIG_TXT}"
fi
if ! grep -q "^dwc2" /etc/modules 2>/dev/null; then
    echo "dwc2" >> /etc/modules
fi

# ------------------------------------------------------------------
# Systemd units
# ------------------------------------------------------------------
cp "${INSTALL_DIR}/setup/eyegaze-gadget.service" /etc/systemd/system/
cp "${INSTALL_DIR}/setup/eyegaze-tracker.service" /etc/systemd/system/

systemctl daemon-reload
systemctl enable eyegaze-gadget.service
systemctl enable eyegaze-tracker.service

# ------------------------------------------------------------------
# Disable unnecessary services (always safe to remove)
# ------------------------------------------------------------------
DISABLE_ALWAYS=(
    bluetooth
    hciuart
    triggerhappy
    ModemManager
    apt-daily
    apt-daily-upgrade
    man-db
    e2scrub_all
)

for svc in "${DISABLE_ALWAYS[@]}"; do
    systemctl disable "${svc}" 2>/dev/null || true
    systemctl mask "${svc}" 2>/dev/null || true
done

# ------------------------------------------------------------------
# Production-only hardening
# ------------------------------------------------------------------
if ${PRODUCTION}; then
    # Fast boot
    if ! grep -q "boot_delay=0" "${CONFIG_TXT}"; then
        echo "boot_delay=0" >> "${CONFIG_TXT}"
        echo "disable_splash=1" >> "${CONFIG_TXT}"
    fi

    # Read-only root filesystem via overlayfs
    if ! grep -q "overlayroot" /etc/overlayroot.conf 2>/dev/null; then
        apt-get install -y --no-install-recommends overlayroot
        echo 'overlayroot="tmpfs"' >> /etc/overlayroot.conf
    fi

    # Disable WiFi and mDNS (device communicates via USB gadget only)
    for svc in wpa_supplicant avahi-daemon; do
        systemctl disable "${svc}" 2>/dev/null || true
        systemctl mask "${svc}" 2>/dev/null || true
    done

    echo "=== Install complete (production). Reboot to activate. ==="
else
    echo ""
    echo "  Development mode: WiFi and avahi-daemon left enabled."
    echo "  Run with --production when ready to deploy."
    echo ""
    echo "=== Install complete. Reboot to activate. ==="
fi
