#!/bin/bash
# pi-gen stage: install EyeGaze Tracker
# Runs inside the chroot of the image being built.

set -euo pipefail

INSTALL_DIR="/opt/eyegaze-tracker"
SERVICE_USER="eyegaze"

# ------------------------------------------------------------------
# Create service user
# ------------------------------------------------------------------
useradd --system --no-create-home --shell /usr/sbin/nologin "${SERVICE_USER}" || true
usermod -aG video,gpio,dialout "${SERVICE_USER}"

# ------------------------------------------------------------------
# Copy tracker files (placed into stage files/ by build.sh)
# ------------------------------------------------------------------
mkdir -p "${INSTALL_DIR}"
cp -r /files/tracker "${INSTALL_DIR}/"
cp -r /files/config "${INSTALL_DIR}/"
cp -r /files/setup "${INSTALL_DIR}/"
chmod +x "${INSTALL_DIR}/setup/gadget_setup.sh"
chmod +x "${INSTALL_DIR}/setup/install.sh"

# ------------------------------------------------------------------
# Python venv
# ------------------------------------------------------------------
python3 -m venv --system-site-packages "${INSTALL_DIR}/venv"
"${INSTALL_DIR}/venv/bin/pip" install --quiet sdnotify

# ------------------------------------------------------------------
# Runtime tmpfs
# ------------------------------------------------------------------
echo "tmpfs /run/eyegaze tmpfs defaults,noatime,size=4m 0 0" >> /etc/fstab

# ------------------------------------------------------------------
# USB gadget mode
# ------------------------------------------------------------------
CONFIG_TXT="/boot/firmware/config.txt"
[ -f "${CONFIG_TXT}" ] || CONFIG_TXT="/boot/config.txt"

echo "dtoverlay=dwc2"    >> "${CONFIG_TXT}"
echo "boot_delay=0"      >> "${CONFIG_TXT}"
echo "disable_splash=1"  >> "${CONFIG_TXT}"
echo "dwc2"              >> /etc/modules

# ------------------------------------------------------------------
# Read-only overlayfs
# ------------------------------------------------------------------
echo 'overlayroot="tmpfs"' >> /etc/overlayroot.conf

# ------------------------------------------------------------------
# Systemd units
# ------------------------------------------------------------------
cp "${INSTALL_DIR}/setup/eyegaze-gadget.service"  /etc/systemd/system/
cp "${INSTALL_DIR}/setup/eyegaze-tracker.service" /etc/systemd/system/
systemctl enable eyegaze-gadget.service
systemctl enable eyegaze-tracker.service

# ------------------------------------------------------------------
# Disable unnecessary services
# ------------------------------------------------------------------
for svc in bluetooth hciuart avahi-daemon triggerhappy wpa_supplicant \
           ModemManager apt-daily apt-daily-upgrade man-db e2scrub_all; do
    systemctl disable "${svc}" 2>/dev/null || true
    systemctl mask    "${svc}" 2>/dev/null || true
done
