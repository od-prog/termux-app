# G5.1 and G5.2: terminal and keyboard validation

## Status

Planning and automated-test preparation only. No Android device test, APK installation,
application-data mutation, or performance measurement has been performed by this change.

G5 acceptance remains blocked on G2, G3, and G4. This document defines the non-destructive
validation required before G5 can be accepted.

## Protected invariants

Every validation run must preserve:

- Android application ID: `com.termux.dev`.
- Private prefix: `/data/data/com.termux.dev/files/usr`.
- Existing signing identity and signing-key material.
- Existing installed APK, bootstrap, package database, home directory, and user files.
- The separate official `com.termux` package and its private data.

The test harness must not call `adb uninstall`, `pm uninstall`, `pm clear`, reinstall over
the active app, reset app data, replace signing keys, run package transactions, or write to
either application's private data. A test that cannot meet these constraints must use a
disposable emulator/profile and must never target the user's active phone.

## G5.1 terminal responsiveness and usability

Validate on a documented device/emulator profile with the same APK build and settings:

1. Cold launch and return-from-background latency.
2. Terminal input-to-visible-echo latency using a deterministic local echo workload.
3. Scroll responsiveness with short and long scrollback buffers.
4. Resize/orientation and soft-keyboard open/close behaviour.
5. Session switching with 1, 4, and the supported maximum number of sessions.
6. Text selection, copy, paste, and transcript sharing.
7. Font scaling and toolbar visibility at narrow and short display sizes.

Record device model, Android build/API, ABI, display size/density, APK commit, build variant,
thermal/battery state, test command, sample count, median, p95, and maximum. Compare repeated
runs under equivalent conditions; do not infer responsiveness from a single run.

Suggested initial performance guardrails (to be calibrated against a baseline, not treated
as already achieved):

- Terminal local echo p95: <= 100 ms under an idle device.
- Main-thread frame jank: <= 5% during scripted scroll and session-switch scenarios.
- No ANR, crash, dropped terminal input, or lost session output.
- No material regression greater than 10% against the same-device baseline.

## G5.2 keyboard compatibility

Automated tests must cover terminal key translation for:

- Ctrl, Alt, Shift, and supported modifier combinations.
- Esc, Tab, Enter, Backspace, Space, arrows, Home/End, Page Up/Down.
- F1-F12 and supported navigation/numpad keys.
- Unicode text input and composed/IME text.
- Extra-key rows, aliases, macros, popup keys, and malformed configuration rejection.

Device/emulator validation must separately cover:

- Android soft keyboards, including IME composition and suggestion-row behaviour.
- Physical USB/Bluetooth keyboards, including modifier press/release and key repeat.
- At least one non-US keyboard layout where available.
- Keyboard show/hide, rotation, split/floating keyboard, and multi-window resizing.

A unit test for key-code translation is not evidence that an Android IME or physical keyboard
works correctly on a device.

## Resource, battery, and memory measurements

Although the resource dashboard is a later G5 workstream, baseline measurements are required
now so terminal and keyboard changes do not create regressions.

Capture before/after measurements for idle app, active terminal output, scrolling, and multiple
sessions:

- Process PSS/RSS and Java/native heap where available.
- CPU usage and wakeups over a fixed observation interval.
- Battery charge/current or Android batterystats deltas, with charging state and screen
  brightness held constant.
- Frame timing, dropped frames, and input latency.
- Storage usage attributable to app cache/log growth.

Use repeated controlled runs and report device conditions. Do not claim battery impact from
short tests or compare measurements taken under different thermal, brightness, network, or
charging conditions. No always-on polling should be introduced merely to collect telemetry.

## Identity and data preservation checks

Before and after any approved read-only device validation, collect and compare:

- `pm path com.termux.dev` and `dumpsys package com.termux.dev` identity/version data.
- `pm path com.termux` and its identity/version data, where official Termux is installed.
- CZ prefix path and read-only filesystem metadata.
- Read-only hashes/metadata for the selected signing certificate, bootstrap marker files,
  package database summary, and a user-approved sentinel file.
- CZ home/prefix free-space and mount information.

Do not export private keys or user file contents. Record hashes only for explicitly approved
sentinel files. If any invariant changes unexpectedly, stop testing and preserve logs; do not
attempt automatic repair or rollback on the user's phone.

## Test execution order

1. Host-side unit tests and static checks.
2. Disposable Android emulator instrumentation tests.
3. Read-only device identity/preflight checks, only with explicit approval.
4. Short device usability/performance observations, only after preflight passes.
5. Extended battery tests only on a controlled test profile.

Each report must state the exact commit and APK hash, device profile, commands, results,
limitations, and whether any device state was changed. A test is not passed if it was skipped
or not run.

## Acceptance rule

G5.1/G5.2 may be marked implementation-verified only when automated tests pass and the
emulator scenarios are reproducible. Device compatibility, battery impact, and preservation
claims remain unverified until their corresponding non-destructive device evidence exists.
Final G5 acceptance remains blocked on G2, G3, and G4.
