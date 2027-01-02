#!/usr/bin/env bash
set -euo pipefail

: "${ANDROID_HOME:?ANDROID_HOME is required}"
: "${RUNNER_TEMP:?RUNNER_TEMP is required}"

export PATH="$ANDROID_HOME/emulator:$ANDROID_HOME/platform-tools:$PATH"
export ANDROID_I_WANT_MY_TCG=yes

log="$RUNNER_TEMP/g5-emulator.log"
touch "$log"
start_epoch="$(date +%s)"
emulator_pid=""

adb_bounded() {
  local seconds="$1"
  shift
  perl -e 'alarm shift; exec @ARGV' "$seconds" adb "$@" 2>/dev/null || true
}

cleanup() {
  rc=$?
  adb_bounded 20 logcat -d -v threadtime > "$RUNNER_TEMP/cz-logcat.txt" 2>&1 || true
  adb_bounded 20 shell getprop > "$RUNNER_TEMP/cz-emulator-props.txt" 2>&1 || true
  adb_bounded 20 shell dumpsys activity activities > "$RUNNER_TEMP/cz-emulator-activities.txt" 2>&1 || true
  adb_bounded 10 emu kill >/dev/null 2>&1 || true
  if [ -n "$emulator_pid" ]; then
    kill "$emulator_pid" >/dev/null 2>&1 || true
    sleep 1
    kill -9 "$emulator_pid" >/dev/null 2>&1 || true
  fi
  echo "=== G5 emulator log tail ==="
  tail -n 160 "$log" || true
  exit "$rc"
}
trap cleanup EXIT

echo "=== Installing API 35 ARM64 emulator and ATD image ==="
yes | sdkmanager --licenses >/dev/null 2>&1 || true
sdkmanager --install \
  "platform-tools" \
  "emulator" \
  "build-tools;36.0.0" \
  "platforms;android-36" \
  "system-images;android-35;aosp_atd;arm64-v8a" </dev/null
"$ANDROID_HOME/emulator/emulator" -version | head -n 5
"$ANDROID_HOME/emulator/emulator" -accel-check | tee "$RUNNER_TEMP/emulator-accel-check.txt" || true

APK="$(find custom-prefix-artifact/termux-app -maxdepth 1 -type f -name '*arm64-v8a.apk' -print -quit)"
test -n "$APK"
AAPT="$ANDROID_HOME/build-tools/36.0.0/aapt"
"$AAPT" dump badging "$APK" | tee "$RUNNER_TEMP/cz-apk-badging.txt"
grep -q "package: name='com.termux.dev'" "$RUNNER_TEMP/cz-apk-badging.txt"
grep -q "application-label:'CZ'" "$RUNNER_TEMP/cz-apk-badging.txt"
"$AAPT" dump resources "$APK" > "$RUNNER_TEMP/cz-apk-resources.txt"
grep -qF '/data/data/com.termux.dev/files/usr' "$RUNNER_TEMP/cz-apk-resources.txt"
"$ANDROID_HOME/build-tools/36.0.0/apksigner" verify "$APK"
APK_SHA256="$(shasum -a 256 "$APK" | awk '{print $1}')"
echo "expected_apk_sha256=${APK_SHA256}" | tee "$RUNNER_TEMP/cz-apk-sha256.txt"

avd_name="g5_tcg_api35"
echo no | avdmanager create avd --force --name "$avd_name" \
  --package "system-images;android-35;aosp_atd;arm64-v8a" \
  --device pixel_2
config="$HOME/.android/avd/${avd_name}.avd/config.ini"
test -f "$config"
python3 - "$config" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
overrides = {
    "hw.gpu.enabled": "yes",
    "hw.gpu.mode": "swangle",
    "hw.ramSize": "3072",
    "hw.cpu.ncore": "3",
    "disk.dataPartition.size": "6G",
    "hw.keyboard": "yes",
    "showDeviceFrame": "no",
}
lines = path.read_text().splitlines()
kept = [line for line in lines if line.split("=", 1)[0] not in overrides]
kept.extend(f"{key}={value}" for key, value in overrides.items())
path.write_text("\n".join(kept) + "\n")
PY
cat "$config"

echo "=== Launching API 35 ARM64 emulator with software TCG ==="
"$ANDROID_HOME/emulator/emulator" -avd "$avd_name" \
  -accel off -feature -HVF -gpu swangle \
  -no-window -no-audio -no-boot-anim -no-snapshot -wipe-data \
  -no-metrics -camera-back none -cores 3 -memory 3072 -verbose \
  </dev/null >"$log" 2>&1 &
emulator_pid=$!
echo "emulator_pid=$emulator_pid"
sleep 5
if ! kill -0 "$emulator_pid" 2>/dev/null; then
  echo "Emulator exited immediately." >&2
  exit 1
fi

adb_online=0
for attempt in $(seq 1 180); do
  if ! kill -0 "$emulator_pid" 2>/dev/null; then
    echo "Emulator process exited while waiting for adb." >&2
    exit 1
  fi
  state="$(adb get-state 2>/dev/null | tr -d '\r' || true)"
  if [ "$state" = "device" ]; then
    adb_online=1
    break
  fi
  elapsed=$(( $(date +%s) - start_epoch ))
  if [ $((attempt % 6)) -eq 1 ]; then
    echo "t=${elapsed}s adb_state='${state}'"
  fi
  sleep 5
done
if [ "$adb_online" -ne 1 ]; then
  echo "Timed out waiting for adb." >&2
  exit 1
fi
echo "adb online after $(( $(date +%s) - start_epoch ))s"

adb root >/dev/null 2>&1 || true
adb wait-for-device || true
rooted=0
for attempt in $(seq 1 30); do
  if adb shell id 2>/dev/null | grep -q 'uid=0'; then
    rooted=1
    break
  fi
  sleep 2
done
echo "rooted=${rooted}"
adb shell id || true

mult_before="$(adb shell getprop ro.hw_timeout_multiplier 2>/dev/null | tr -d '\r' || true)"
pid_before="$(adb shell pidof system_server 2>/dev/null | tr -d '\r' || true)"
echo "before timeout multiplier='${mult_before}' system_server='${pid_before}'"
adb shell 'setprop ro.hw_timeout_multiplier 10' || true
mult_after="$(adb shell getprop ro.hw_timeout_multiplier 2>/dev/null | tr -d '\r' || true)"
pid_after="$(adb shell pidof system_server 2>/dev/null | tr -d '\r' || true)"
echo "after timeout multiplier='${mult_after}' system_server='${pid_after}'"
if [ -n "$pid_after" ] && [ "$pid_after" = "$pid_before" ] && [ "$mult_before" != "$mult_after" ]; then
  echo "Restarting framework so it reads the new timeout multiplier."
  adb shell 'stop; setprop sys.boot_completed 0; start' || true
fi

if [ "$rooted" -eq 1 ]; then
  adb unroot >/dev/null 2>&1 || true
  adb wait-for-device || true
  for attempt in $(seq 1 30); do
    if adb shell id 2>/dev/null | grep -q 'uid=2000'; then break; fi
    sleep 2
  done
  adb shell id || true
fi

echo "=== Waiting for a stable API 35 boot ==="
booted=0
stable_checks=0
last_pid=""
for attempt in $(seq 1 240); do
  if ! kill -0 "$emulator_pid" 2>/dev/null; then
    echo "Emulator process exited during boot." >&2
    exit 1
  fi
  boot="$(adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r' || true)"
  ss_pid="$(adb shell pidof system_server 2>/dev/null | tr -d '\r' || true)"
  elapsed=$(( $(date +%s) - start_epoch ))
  if [ $((attempt % 3)) -eq 1 ]; then
    echo "t=${elapsed}s boot='${boot}' system_server='${ss_pid}' stable=${stable_checks}"
  fi
  if [ "$boot" = "1" ] && [ -n "$ss_pid" ]; then
    if [ "$ss_pid" = "$last_pid" ]; then
      stable_checks=$((stable_checks + 1))
    else
      stable_checks=1
      last_pid="$ss_pid"
    fi
    if [ "$stable_checks" -ge 6 ]; then
      if adb shell pm path android 2>/dev/null | grep -q '^package:'; then
        booted=1
        break
      fi
    fi
  else
    stable_checks=0
  fi
  sleep 10
done
if [ "$booted" -ne 1 ]; then
  echo "API 35 emulator did not reach a stable booted state." >&2
  exit 1
fi
echo "Stable boot completed after $(( $(date +%s) - start_epoch ))s"

adb shell getprop ro.build.version.sdk | tr -d '\r' | tee "$RUNNER_TEMP/cz-emulator-api.txt"
grep -qx '35' "$RUNNER_TEMP/cz-emulator-api.txt"
adb shell getprop ro.product.cpu.abi | tr -d '\r' | tee "$RUNNER_TEMP/cz-emulator-abi.txt"
grep -qx 'arm64-v8a' "$RUNNER_TEMP/cz-emulator-abi.txt"
{
  echo "boot_total_seconds=$(( $(date +%s) - start_epoch ))"
  echo "flavor=$(adb shell getprop ro.build.flavor | tr -d '\r')"
  echo "build_type=$(adb shell getprop ro.build.type | tr -d '\r')"
  echo "timeout_multiplier=$(adb shell getprop ro.hw_timeout_multiplier | tr -d '\r')"
  echo "system_server_pid=$(adb shell pidof system_server | tr -d '\r')"
  echo "boot_completed=$(adb shell getprop sys.boot_completed | tr -d '\r')"
  echo "shell_id=$(adb shell id)"
} | tee "$RUNNER_TEMP/cz-emulator-boot-info.txt"

adb shell settings put global hide_error_dialogs 1 || true
adb shell settings put secure anr_show_background 0 || true
adb shell settings put global heads_up_notifications_enabled 0 || true
adb shell settings put global window_animation_scale 0 || true
adb shell settings put global transition_animation_scale 0 || true
adb shell settings put global animator_duration_scale 0 || true
adb shell svc power stayon true || true
adb shell input keyevent KEYCODE_WAKEUP || true
adb shell wm dismiss-keyguard || true
adb shell input keyevent 82 || true
sleep 5
adb shell dumpsys power > "$RUNNER_TEMP/cz-emulator-power.txt" 2>&1 || true

echo "=== Installing the exact custom-prefix APK ==="
install_start="$(date +%s)"
adb install -r "$APK" | tee "$RUNNER_TEMP/cz-apk-install.txt"
echo "APK install took $(( $(date +%s) - install_start ))s"
adb shell pm path com.termux.dev | tee "$RUNNER_TEMP/installed-apk-path.txt"
grep -q 'package:/data/app/' "$RUNNER_TEMP/installed-apk-path.txt"
installed_path_before="$(adb shell pm path com.termux.dev | tr -d '\r' | sed -n 's/^package://p' | head -n 1)"
installed_sha_before="$(adb shell sha256sum "$installed_path_before" | tr -d '\r' | awk '{print $1}')"
echo "installed_apk_sha256=${installed_sha_before}" | tee "$RUNNER_TEMP/installed-apk-sha256.txt"
test "$installed_sha_before" = "$APK_SHA256"
adb shell dumpsys package com.termux.dev > "$RUNNER_TEMP/cz-package-dump.txt"
grep -q 'com.termux.dev' "$RUNNER_TEMP/cz-package-dump.txt"
adb shell appops set com.termux.dev MANAGE_EXTERNAL_STORAGE allow
adb shell appops get com.termux.dev MANAGE_EXTERNAL_STORAGE | tee "$RUNNER_TEMP/cz-storage-appop.txt"
grep -qi 'allow' "$RUNNER_TEMP/cz-storage-appop.txt"
adb shell pm grant com.termux.dev android.permission.READ_EXTERNAL_STORAGE || true
adb shell pm grant com.termux.dev android.permission.WRITE_EXTERNAL_STORAGE || true

echo "=== Launching the app and waiting for its isolated runtime prefix ==="
adb shell am start -W -n com.termux.dev/com.termux.app.TermuxActivity | tee "$RUNNER_TEMP/cz-app-launch.txt"
prefix_ready=0
near_end_logged=0
for attempt in $(seq 1 360); do
  if [ "$near_end_logged" -eq 0 ] && adb shell "run-as com.termux.dev test -e files/usr-staging/var/lib/dpkg/info/coreutils.md5sums" >/dev/null 2>&1; then
    echo "Near-end bootstrap staging marker present at t=$(( $(date +%s) - start_epoch ))s"
    near_end_logged=1
  fi
  if adb shell "run-as com.termux.dev sh -c 'test -x files/usr/bin/sh'" >/dev/null 2>&1; then
    prefix_ready=1
    break
  fi
  if [ $((attempt % 5)) -eq 0 ]; then
    echo "prefix poll t=$(( $(date +%s) - start_epoch ))s attempt=${attempt} near_end_marker=${near_end_logged}"
  fi
  sleep 10
done
if [ "$prefix_ready" -ne 1 ]; then
  echo "The isolated Termux runtime prefix did not become ready." >&2
  exit 1
fi
echo "Runtime prefix became ready after $(( $(date +%s) - start_epoch ))s total."
adb shell "run-as com.termux.dev sh -c 'test -x files/usr/bin/sh && printf \"prefix=/data/data/com.termux.dev/files/usr\\n\"'" \
  | tee "$RUNNER_TEMP/cz-prefix-check.txt"
grep -qF 'prefix=/data/data/com.termux.dev/files/usr' "$RUNNER_TEMP/cz-prefix-check.txt"

echo "=== Running the connected instrumented tests against the installed APK ==="
./gradlew --no-daemon \
  -Pandroid.injected.androidTest.leaveApksInstalledAfterRun=true \
  -x installDebug \
  :terminal-emulator:connectedDebugAndroidTest \
  :app:connectedDebugAndroidTest

report_count="$(find app/build/outputs/androidTest-results terminal-emulator/build/outputs/androidTest-results \
  -type f -name '*.xml' -print 2>/dev/null | wc -l | tr -d ' ')"
echo "Instrumentation XML report count: ${report_count}"
test "$report_count" -ge 2

adb shell pm path com.termux.dev | tee "$RUNNER_TEMP/installed-apk-path-after-tests.txt"
grep -q 'package:/data/app/' "$RUNNER_TEMP/installed-apk-path-after-tests.txt"
installed_path_after="$(adb shell pm path com.termux.dev | tr -d '\r' | sed -n 's/^package://p' | head -n 1)"
installed_sha_after="$(adb shell sha256sum "$installed_path_after" | tr -d '\r' | awk '{print $1}')"
echo "installed_apk_sha256_after_tests=${installed_sha_after}" | tee "$RUNNER_TEMP/installed-apk-sha256-after-tests.txt"
test "$installed_sha_after" = "$APK_SHA256"
test "$installed_path_after" = "$installed_path_before"
adb shell appops get com.termux.dev MANAGE_EXTERNAL_STORAGE \
  | tee "$RUNNER_TEMP/cz-storage-appop-after-tests.txt"
grep -qi 'allow' "$RUNNER_TEMP/cz-storage-appop-after-tests.txt"
adb shell "run-as com.termux.dev sh -c 'test -d files && printf \"private_data_dir=%s\\n\" \"\$PWD\"'" \
  | tee "$RUNNER_TEMP/cz-private-data.txt"
grep -q 'com.termux.dev' "$RUNNER_TEMP/cz-private-data.txt"

echo "G5 API 35 ARM64 acceptance completed after $(( $(date +%s) - start_epoch ))s."
