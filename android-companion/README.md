# peuplc-companion — auto-launch Larix at boot

A ~30-line Android app whose single job is to **forward to Larix Broadcaster**
on every boot and every Home button press. Setting it as the device's default
launcher (`pm set-home-activity`) turns the phone into a single-purpose
broadcaster that recovers automatically from reboots, power cuts and Larix
crashes (the operator just taps Home).

## Why HOME launcher instead of `BOOT_COMPLETED`?

* Android 10+ heavily restricts starting activities from a background
  broadcast receiver. Larix would fail to launch silently on many devices.
* The HOME intent is system-fired at every boot and at every Home press,
  and the chosen launcher is exempt from background-start rules.
* No foreground service to maintain, no persistent notification.
* Bonus side effect: kiosk-like behaviour, since pressing Home goes back to
  Larix automatically.

## Build

You don't need to install the Android SDK locally — the build runs inside a
Docker image (`mingc/android-build-box`, pinned in `build.sh`).

```bash
cd android-companion
./build.sh                     # release APK, debug-signed
./build.sh debug               # alternative: debug APK
```

Output: `app/build/outputs/apk/release/app-release.apk` (~200 KB).

CI builds and attaches the APK to every push automatically — see
[`.github/workflows/android-companion.yml`](../.github/workflows/android-companion.yml).

## Install + set as launcher

The `peuplc phones provision` command does this in one shot when you
pass `--companion-apk`:

```bash
uv run peuplc phones provision \
    --all \
    --companion-apk android-companion/app/build/outputs/apk/release/app-release.apk
```

Equivalent manual ADB sequence (for one phone):

```bash
adb -s 192.168.1.101:5555 install -r -g app-release.apk
adb -s 192.168.1.101:5555 shell pm set-home-activity \
    com.peuplc.companion/com.peuplc.companion.MainActivity
# Sanity check: pressing Home should now bounce straight back to Larix.
adb -s 192.168.1.101:5555 shell input keyevent KEYCODE_HOME
```

## Uninstall / restore the original launcher

If you ever need to give the phone back as a regular Android device:

```bash
adb shell cmd package set-home-activity null
# or just uninstall:
adb shell pm uninstall com.peuplc.companion
```

## File layout

```
android-companion/
├── settings.gradle.kts
├── build.gradle.kts
├── gradle.properties
├── build.sh                       # Docker-based reproducible build
├── app/
│   ├── build.gradle.kts
│   └── src/main/
│       ├── AndroidManifest.xml    # declares HOME activity + Larix queries
│       ├── kotlin/com/peuplc/companion/MainActivity.kt
│       └── res/values/strings.xml
```
