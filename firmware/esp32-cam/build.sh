#!/usr/bin/env bash
# Build the peuplc ESP32-CAM firmware inside a Docker container that has
# PlatformIO + the espressif32 toolchain pre-installed. Avoids requiring
# pio / python3 / xtensa-toolchain on the host.
#
# Output:
#   * .pio/build/esp32cam/{firmware,bootloader,partitions}.bin
#   * After every successful `build`, the four flashable artefacts are
#     ALSO copied to ./build/ (alongside boot_app0.bin) so the dashboard
#     can serve them via /api/esp/firmware/* for in-browser flashing.
#
# Flashing options:
#   * Dashboard: open the dashboard, "Manage ESP devices" → "Flash".
#                Uses Web Serial in Chrome/Edge.
#   * PlatformIO native (USB-TTL with IO0->GND): `./build.sh upload`
#   * ArduinoOTA once already on Wi-Fi: `./build.sh ota <host>`
#
# Usage:
#     ./build.sh              # build only
#     ./build.sh upload       # build + flash to default serial port
#     ./build.sh ota <host>   # build + push via ArduinoOTA
#     CI=1 ./build.sh         # quieter output

set -euo pipefail

cd "$(dirname "$0")"

CMD="${1:-build}"

# Build inside a generic Python image and install PlatformIO on the fly.
# Avoids depending on a third-party "platformio" image (the popular ones
# have all been deprecated or removed from Docker Hub at various points).
# The xtensa toolchain that PlatformIO downloads on first run is cached
# in the bind-mounted .pio-core/ directory, so subsequent invocations
# only pay the (~15 s) pip install cost.
IMAGE="python:3.11-slim"
PIO_VERSION="6.1.13"

run_in_docker() {
    docker run --rm \
        --user "$(id -u):$(id -g)" \
        -e PLATFORMIO_CORE_DIR=/workspace/.pio-core \
        -e HOME=/workspace/.docker-home \
        -e PEUPLC_EXTRA_BUILD_FLAGS="${PEUPLC_EXTRA_BUILD_FLAGS:-}" \
        -v "$PWD:/workspace" \
        -w /workspace \
        "$IMAGE" \
        bash -lc "pip install --quiet --no-warn-script-location --disable-pip-version-check 'platformio==${PIO_VERSION}' && exec $*"
}

# Token handling: the firmware ships SECRET-FREE by design. The real ingest
# token is auto-generated server-side on first boot (config/ingest_token,
# rotated only on request) and pushed into each cam's NVS by the dashboard's
# "Provision" step — it is NOT baked into the binary. That also keeps the
# dashboard-served firmware free of any secret.
#
# Power-user opt-in: set INGEST_TOKEN=<value> in the environment to bake a
# token anyway (e.g. for the USB-only `build.sh upload` path with no dashboard
# provisioning). Left unset, include/config.h's "changeme-cam-token" sentinel
# is kept and loadConfig() defers to the NVS value written during provisioning.
INGEST_TOKEN="${INGEST_TOKEN:-}"
if [[ -n "$INGEST_TOKEN" ]]; then
    echo ">> baking ingest token from \$INGEST_TOKEN (len=${#INGEST_TOKEN}) [opt-in]"
    # Escape: the macro expands inside C string literal context; the token is
    # base64url-safe so no shell-special chars expected, but we still belt+brace.
    export PEUPLC_EXTRA_BUILD_FLAGS="${PEUPLC_EXTRA_BUILD_FLAGS:-} -UDEFAULT_INGEST_TOKEN -DDEFAULT_INGEST_TOKEN=\\\"${INGEST_TOKEN}\\\""
else
    echo ">> ingest token NOT baked (secret-free firmware; provision via dashboard)"
fi

case "$CMD" in
    build)
        echo ">> running pio run"
        run_in_docker pio run
        ;;
    upload)
        echo ">> flashing via USB serial"
        # Forward /dev/ttyUSB0 (most common ESP32 dev board) so pio can write
        # to it. Override with PORT=/dev/ttyACMx if needed.
        PORT="${PORT:-/dev/ttyUSB0}"
        if [[ ! -e "$PORT" ]]; then
            echo "ERROR: $PORT not found. Plug in the USB-TTL adapter or pass PORT=..." >&2
            exit 1
        fi
        docker run --rm \
            --user "$(id -u):$(id -g)" \
            --device "$PORT" \
            -e PLATFORMIO_CORE_DIR=/workspace/.pio-core \
            -e HOME=/workspace/.docker-home \
            -e PEUPLC_EXTRA_BUILD_FLAGS="${PEUPLC_EXTRA_BUILD_FLAGS:-}" \
            -v "$PWD:/workspace" \
            -w /workspace \
            "$IMAGE" \
            bash -lc "pip install --quiet --no-warn-script-location --disable-pip-version-check 'platformio==${PIO_VERSION}' && pio run -t upload --upload-port '$PORT'"
        ;;
    ota)
        HOST="${2:?usage: ./build.sh ota <hostname-or-ip>}"
        echo ">> pushing OTA to $HOST"
        run_in_docker pio run -t upload --upload-port "$HOST"
        ;;
    monitor)
        PORT="${PORT:-/dev/ttyUSB0}"
        docker run --rm -it \
            --user "$(id -u):$(id -g)" \
            --device "$PORT" \
            -e PLATFORMIO_CORE_DIR=/workspace/.pio-core \
            -e HOME=/workspace/.docker-home \
            -v "$PWD:/workspace" \
            -w /workspace \
            "$IMAGE" \
            bash -lc "pip install --quiet --no-warn-script-location --disable-pip-version-check 'platformio==${PIO_VERSION}' && pio device monitor --port '$PORT'"
        ;;
    clean)
        rm -rf .pio
        ;;
    *)
        echo "usage: $0 {build|upload|ota <host>|monitor|clean}" >&2
        exit 2
        ;;
esac

if [[ -f .pio/build/esp32cam/firmware.bin ]]; then
    SIZE=$(du -h .pio/build/esp32cam/firmware.bin | cut -f1)
    echo ">> firmware.bin built ($SIZE)"

    # Stage the flashable artefacts in ./build/ for the dashboard. The mount
    # point ./firmware/esp32-cam/build → /firmware:ro in docker-compose.yml
    # is read-only, so we publish here and the dashboard picks them up
    # automatically on the next request.
    mkdir -p build
    cp -f .pio/build/esp32cam/bootloader.bin   build/
    cp -f .pio/build/esp32cam/partitions.bin   build/
    cp -f .pio/build/esp32cam/firmware.bin     build/

    # boot_app0.bin is shared across all Arduino-ESP32 projects (it just
    # tells the bootloader which OTA slot to boot). Pull the canonical
    # copy out of the PlatformIO package cache; fall back to a search
    # if the path moves between framework versions.
    BOOT_APP0_SRC=""
    for candidate in \
        .pio-core/packages/framework-arduinoespressif32/tools/partitions/boot_app0.bin \
        .pio-core/packages/framework-arduinoespressif32*/tools/partitions/boot_app0.bin
    do
        for resolved in $candidate; do
            if [[ -f "$resolved" ]]; then
                BOOT_APP0_SRC="$resolved"
                break 2
            fi
        done
    done
    if [[ -z "$BOOT_APP0_SRC" ]]; then
        BOOT_APP0_SRC=$(find .pio-core -name boot_app0.bin 2>/dev/null | head -n1 || true)
    fi
    if [[ -n "$BOOT_APP0_SRC" && -f "$BOOT_APP0_SRC" ]]; then
        cp -f "$BOOT_APP0_SRC" build/boot_app0.bin
    else
        echo "!! boot_app0.bin not found in PIO cache; in-browser flashing won't work until you copy it manually." >&2
    fi

    # Stamp a version string so the dashboard's manifest can advertise it.
    # FW_VERSION is set as a compile-time -D flag in platformio.ini that looks
    # like `-DFW_VERSION=\"0.1.0\"`. We extract the bare semver without the
    # escaped quotes / surrounding backslashes.
    VERSION=$(grep -E 'FW_VERSION' platformio.ini 2>/dev/null \
        | head -n1 \
        | sed -E 's/.*FW_VERSION=\\"([0-9][^"\\]*)\\".*/\1/' \
        || true)
    echo "${VERSION:-dev}" > build/VERSION

    echo ">> staged for dashboard: $(ls -1 build | xargs)"
fi
