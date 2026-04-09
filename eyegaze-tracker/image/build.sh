#!/bin/bash
# build.sh — Build a flashable EyeGaze Tracker SD card image using pi-gen
#
# Prerequisites:
#   - Docker (recommended) or a Debian/Ubuntu host
#   - pi-gen cloned alongside this repo, or PIGEN_DIR set
#
# Usage:
#   ./build.sh [--version v1.2.3]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
PIGEN_DIR="${PIGEN_DIR:-${SCRIPT_DIR}/pi-gen}"
VERSION="${1:-dev}"

# ------------------------------------------------------------------
# Clone pi-gen if not present
# ------------------------------------------------------------------
if [ ! -d "${PIGEN_DIR}" ]; then
    echo "Cloning pi-gen..."
    git clone --depth=1 https://github.com/RPi-Distro/pi-gen.git "${PIGEN_DIR}"
fi

# ------------------------------------------------------------------
# Copy tracker files into stage
# ------------------------------------------------------------------
STAGE_FILES="${SCRIPT_DIR}/stage-eyegaze/files"
mkdir -p "${STAGE_FILES}"
cp -r "${REPO_ROOT}/tracker" "${STAGE_FILES}/"
cp -r "${REPO_ROOT}/config"  "${STAGE_FILES}/"
cp -r "${REPO_ROOT}/setup"   "${STAGE_FILES}/"

# ------------------------------------------------------------------
# Configure pi-gen
# ------------------------------------------------------------------
cat > "${PIGEN_DIR}/config" << EOF
IMG_NAME="eyegaze-tracker-${VERSION}"
RELEASE=bookworm
DEPLOY_COMPRESSION=gz
LOCALE_DEFAULT=en_GB.UTF-8
TARGET_HOSTNAME=eyegaze
KEYBOARD_KEYMAP=gb
KEYBOARD_LAYOUT="English (UK)"
TIMEZONE_DEFAULT=Europe/London
FIRST_USER_NAME=eyegaze
FIRST_USER_PASS=eyegaze
ENABLE_SSH=0
EOF

# ------------------------------------------------------------------
# Skip stages we don't need (use Lite as base: stages 0, 1, 2)
# ------------------------------------------------------------------
touch "${PIGEN_DIR}/stage3/SKIP"
touch "${PIGEN_DIR}/stage4/SKIP"
touch "${PIGEN_DIR}/stage5/SKIP"

# Copy our custom stage
cp -r "${SCRIPT_DIR}/stage-eyegaze" "${PIGEN_DIR}/stage-eyegaze"

# ------------------------------------------------------------------
# Build
# ------------------------------------------------------------------
cd "${PIGEN_DIR}"
if command -v docker &>/dev/null; then
    echo "Building with Docker..."
    bash build-docker.sh
else
    echo "Building natively (must run as root)..."
    bash build.sh
fi

# ------------------------------------------------------------------
# Collect output
# ------------------------------------------------------------------
OUTPUT="${REPO_ROOT}/dist"
mkdir -p "${OUTPUT}"
find "${PIGEN_DIR}/deploy" -name "*.img.gz" -exec cp {} "${OUTPUT}/" \;
echo "Image written to ${OUTPUT}/"
ls -lh "${OUTPUT}/"
