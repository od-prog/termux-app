#!/usr/bin/env bash
# Read-only diagnostics for the CZ custom-prefix installation.
#
# This script runs on a host with Android platform-tools and an authorized
# USB/Wi-Fi ADB connection. It writes reports only on the host.
#
# It MUST NOT install/uninstall apps, clear app data, change package state,
# change APT configuration, or write files to the Android device.
#
# Usage:
#   scripts/ci/diagnose_custom_prefix_device.sh [report-dir]
#
# Optional:
#   ADB=adb ANDROID_SERIAL=<serial> scripts/ci/diagnose_custom_prefix_device.sh
set -uo pipefail

readonly APP_PACKAGE="com.termux.dev"
readonly OFFICIAL_PACKAGE="com.termux"
readonly PREFIX="/data/data/com.termux.dev/files/usr"
readonly ADB_BIN="${ADB:-adb}"
readonly REPORT_DIR="${1:-custom-prefix-device-diagnostics}"
readonly TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
readonly REPORT="$REPORT_DIR/diagnostics-$TIMESTAMP"

mkdir -p "$REPORT"
: > "$REPORT/summary.txt"

serial_args=()
if [[ -n "${ANDROID_SERIAL:-}" ]]; then
  serial_args=(-s "$ANDROID_SERIAL")
fi

run_adb() {
  MSYS_NO_PATHCONV=1 "$ADB_BIN" "${serial_args[@]}" "$@"
}

record() {
  local name="$1"
  shift
  {
    printf '\n===== %s =====\n' "$name"
    printf 'command:'
    printf ' %q' "$@"
    printf '\n'
    "$@"
  } > "$REPORT/$name.txt" 2>&1
  local status=$?
  printf '%s=%s\n' "$name" "$status" | tee -a "$REPORT/summary.txt"
  return 0
}

record_adb() {
  local name="$1"
  shift
  {
    printf '\n===== %s =====\n' "$name"
    printf 'adb command:'
    printf ' %q' "$@"
    printf '\n'
    run_adb "$@"
  } > "$REPORT/$name.txt" 2>&1
  local status=$?
  printf '%s=%s\n' "$name" "$status" | tee -a "$REPORT/summary.txt"
  return 0
}

{
  echo "timestamp_utc=$TIMESTAMP"
  echo "app_package=$APP_PACKAGE"
  echo "official_package=$OFFICIAL_PACKAGE"
  echo "prefix=$PREFIX"
  echo "adb_binary=$ADB_BIN"
  echo "android_serial=${ANDROID_SERIAL:-<default>}"
  echo "mode=read-only"
} | tee "$REPORT/metadata.txt"

record adb_version "$ADB_BIN" version
record_adb adb_devices devices -l
record_adb adb_get_state get-state

for property in \
  ro.product.manufacturer \
  ro.product.model \
  ro.product.device \
  ro.build.version.release \
  ro.build.version.sdk \
  ro.product.cpu.abilist; do
  record_adb "property-${property//./_}" shell getprop "$property"
done

record_adb storage_df shell df -k /data
record_adb custom_app_path shell pm path "$APP_PACKAGE"
record_adb official_app_path shell pm path "$OFFICIAL_PACKAGE"
record_adb custom_app_package_dump shell dumpsys package "$APP_PACKAGE"
record_adb official_app_package_dump shell dumpsys package "$OFFICIAL_PACKAGE"

# run-as commands below are intentionally read-only. A missing app or
# non-debuggable build is recorded as a diagnostic failure, not worked around.
record_adb custom_prefix_status shell run-as "$APP_PACKAGE" /system/bin/sh -c \
  "printf 'uid='; id; printf '\\n'; printf 'home='; echo \"\$HOME\"; \
   test -d '$PREFIX' && echo prefix_exists=true || echo prefix_exists=false; \
   test -x '$PREFIX/bin/bash' && echo bash_exists=true || echo bash_exists=false; \
   test -x '$PREFIX/bin/dpkg' && echo dpkg_exists=true || echo dpkg_exists=false; \
   df -k '$PREFIX'"

record_adb dpkg_audit shell run-as "$APP_PACKAGE" /system/bin/sh -c \
  "export PREFIX='$PREFIX'; export PATH='$PREFIX/bin:/system/bin'; \
   export HOME='/data/data/com.termux.dev/files/home'; export LD_LIBRARY_PATH='$PREFIX/lib'; \
   '$PREFIX/bin/dpkg' --audit"

record_adb apt_check shell run-as "$APP_PACKAGE" /system/bin/sh -c \
  "export PREFIX='$PREFIX'; export PATH='$PREFIX/bin:/system/bin'; \
   export HOME='/data/data/com.termux.dev/files/home'; export LD_LIBRARY_PATH='$PREFIX/lib'; \
   '$PREFIX/bin/apt-get' check"

record_adb apt_sources shell run-as "$APP_PACKAGE" /system/bin/sh -c \
  "for f in '$PREFIX/etc/apt/sources.list' '$PREFIX/etc/apt/sources.list.d/'*.list; do \
     [ -f \"\$f\" ] || continue; echo ---\$f; cat \"\$f\"; \
   done"

record_adb apt_trusted_keys shell run-as "$APP_PACKAGE" /system/bin/sh -c \
  "ls -l '$PREFIX/etc/apt/trusted.gpg.d'"

# A bounded logcat snapshot can reveal package-manager crashes or Android
# process kills around an interrupted ADB/APT operation. It does not clear logs.
record_adb relevant_logcat logcat -d -t 1200 -s \
  AndroidRuntime ActivityManager PackageManager installd \
  com.termux com.termux.dev

{
  echo "Read-only diagnostics finished."
  echo "No package install/uninstall, app-data clear, APT update, or device file write was attempted."
  echo "Review individual command exit codes in summary.txt and outputs in $REPORT."
} | tee "$REPORT/README.txt"

echo "REPORT_DIR=$REPORT"
