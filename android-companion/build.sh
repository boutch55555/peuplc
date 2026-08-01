#!/usr/bin/env bash
# Build the peuplc-companion APK inside a Docker container that has the
# Android SDK + Gradle pre-installed. This avoids polluting the developer's
# machine with a 3 GB Android SDK install for a 200 KB APK.
#
# Output:  app/build/outputs/apk/release/app-release.apk
# Signed:  with the Android debug key (good for sideloading via ADB).
#
# Usage:
#     ./build.sh                      # release APK (debug-signed)
#     ./build.sh --debug              # debug APK
#     CI=1 ./build.sh                 # quieter output

set -euo pipefail

cd "$(dirname "$0")"

VARIANT="${1:-release}"
case "$VARIANT" in
    release) TASK="assembleRelease"; OUT="app/build/outputs/apk/release/app-release.apk" ;;
    --debug|debug) TASK="assembleDebug"; OUT="app/build/outputs/apk/debug/app-debug.apk" ;;
    *) echo "usage: $0 [release|debug]" >&2; exit 2 ;;
esac

# We use a community Docker image that bundles AGP-compatible Android SDK,
# Gradle, JDK 17 and Kotlin. Pin a recent stable tag for reproducibility.
IMAGE="mingc/android-build-box:1.34.0"

echo ">> pulling $IMAGE (one-shot, cached afterwards)"
docker pull --quiet "$IMAGE" >/dev/null

echo ">> running gradle $TASK"
docker run --rm \
    --user "$(id -u):$(id -g)" \
    -e GRADLE_USER_HOME=/workspace/.gradle \
    -v "$PWD:/workspace" \
    -w /workspace \
    "$IMAGE" \
    bash -c "gradle --no-daemon $TASK"

if [[ -f "$OUT" ]]; then
    SIZE=$(du -h "$OUT" | cut -f1)
    echo ">> built $OUT ($SIZE)"
else
    echo "ERROR: expected $OUT but it was not produced" >&2
    exit 1
fi
