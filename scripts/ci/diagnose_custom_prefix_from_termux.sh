#!/usr/bin/env bash
# Read-only diagnostics run from inside the CZ Termux session on Android.
#
# Usage:
#   bash scripts/ci/diagnose_custom_prefix_from_termux.sh [report-dir]
#
# This script refuses to run unless the active PREFIX is exactly the CZ prefix.
# It writes report files only beneath the custom app's private HOME. It does
# not install/remove/upgrade packages, change APT sources or keys, or use ADB.
set -uo pipefail

readonly EXPECTED_PREFIX="/data/data/com.termux.dev/files/usr"
readonly PREFIX_NOW="${PREFIX:-}"
readonly HOME_NOW="${HOME:-}"
readonly REPORT_ROOT="${1:-$HOME_NOW/cz-device-diagnostics}"
readonly TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
readonly REPORT="$REPORT_ROOT/diagnostics-$TIMESTAMP"

if [[ "$PREFIX_NOW" != "$EXPECTED_PREFIX" ]]; then
  printf 'Refusing to run: PREFIX must be %s (actual: %s)\n' \
    "$EXPECTED_PREFIX" "${PREFIX_NOW:-<unset>}" >&2
  exit 2
fi
if [[ -z "$HOME_NOW" || "$HOME_NOW" != "/data/data/com.termux.dev/files/home" ]]; then
  printf 'Refusing to run: HOME is not the CZ private home: %s\n' \
    "${HOME_NOW:-<unset>}" >&2
  exit 2
fi

mkdir -p "$REPORT"
: > "$REPORT/summary.txt"

capture() {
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

capture_shell() {
  local name="$1"
  local command="$2"
  {
    printf '\n===== %s =====\n' "$name"
    printf '%s\n' "$command"
    /system/bin/sh -c "$command"
  } > "$REPORT/$name.txt" 2>&1
  local status=$?
  printf '%s=%s\n' "$name" "$status" | tee -a "$REPORT/summary.txt"
  return 0
}

{
  echo "timestamp_utc=$TIMESTAMP"
  echo "app_package=com.termux.dev"
  echo "official_package=com.termux"
  echo "prefix=$PREFIX_NOW"
  echo "home=$HOME_NOW"
  echo "mode=on-device-read-only"
  echo "device=$(getprop ro.product.manufacturer) $(getprop ro.product.model)"
  echo "android_release=$(getprop ro.build.version.release)"
  echo "android_sdk=$(getprop ro.build.version.sdk)"
  echo "abi=$(getprop ro.product.cpu.abi)"
} | tee "$REPORT/metadata.txt"

capture storage_df df -k /data
capture prefix_df df -k "$PREFIX_NOW"
capture dpkg_version dpkg --version
capture dpkg_audit dpkg --audit
capture apt_check apt-get check
capture dpkg_status dpkg-query -W -f='${Package} ${Version} ${Status}\n'
capture apt_sources /system/bin/sh -c \
  "for f in '$PREFIX_NOW/etc/apt/sources.list' '$PREFIX_NOW/etc/apt/sources.list.d/'*.list; do [ -f \"\$f\" ] || continue; echo ---\$f; cat \"\$f\"; done"
capture apt_trusted_keys ls -l "$PREFIX_NOW/etc/apt/trusted.gpg.d"
capture apt_archive_cache /system/bin/sh -c \
  "find '$PREFIX_NOW/var/cache/apt/archives' -maxdepth 1 -type f -name '*.deb' -exec ls -ln {} \\; 2>/dev/null"
capture apt_package_policy apt-cache policy clang git python make cmake libllvm

# These checks are read-only. Do not add apt-get update/install/remove here.
capture forbidden_official_prefix_scan /system/bin/sh -c \
  "if grep -R -n -E '/data/data/com\\.termux/files/usr|packages(-cf)?\\.termux\\.dev' '$PREFIX_NOW/etc/apt' 2>/dev/null; then exit 1; else echo no_official_prefix_or_mirror_references_found; fi"

# Android restricts log access on some builds; record denial rather than
# attempting elevated access or clearing the log buffer.
capture logcat_snapshot logcat -d -t 600 -s AndroidRuntime ActivityManager PackageManager installd

{
  echo "Read-only on-device diagnostics completed."
  echo "No ADB commands, package transactions, app-data changes, APT source edits, or key changes were attempted."
  echo "Report files are stored under the CZ private home: $REPORT"
} | tee "$REPORT/README.txt"

echo "REPORT_DIR=$REPORT"
