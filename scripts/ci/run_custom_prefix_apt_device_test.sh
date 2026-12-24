#!/usr/bin/env bash
# Clean-device end-to-end proof for the custom-prefix APT repository.
#
# Runs on a self-hosted runner with adb access to an ARM64 Android device.
# Usage: run_custom_prefix_apt_device_test.sh <apk> [report-dir]
set -euo pipefail

apk=${1:?APK path is required}
report_dir=${2:-device-apt-report}
expected_commit=${EXPECTED_COMMIT:?EXPECTED_COMMIT is required}
app_package=${APP_PACKAGE:-com.termux.dev}
prefix=${TERMUX_PREFIX:-/data/data/$app_package/files/usr}
adb_bin=${ADB:-adb}
attempts=${BOOTSTRAP_WAIT_ATTEMPTS:-120}
delay=${BOOTSTRAP_WAIT_SECONDS:-5}
adb_wait_attempts=${ADB_WAIT_ATTEMPTS:-60}
adb_wait_delay=${ADB_WAIT_SECONDS:-5}
upgrade_package=${UPGRADE_PACKAGE:-git}
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
diagnostics_collector="$script_dir/collect_custom_prefix_apt_device_diagnostics.py"

if ! timeout --kill-after=1s 5s env true >/dev/null 2>&1; then
  echo "GNU-compatible timeout and env are required for bounded device cleanup" >&2
  exit 1
fi

serial_args=()
if [[ -n "${ANDROID_SERIAL:-}" ]]; then
  serial_args+=(-s "$ANDROID_SERIAL")
fi

mkdir -p "$report_dir"
rm -f "$report_dir"/*.log "$report_dir/device-report.json"

run_host() {
  MSYS_NO_PATHCONV=1 "$adb_bin" "${serial_args[@]}" "$@"
}

wait_for_device() {
  local attempt state
  for attempt in $(seq 1 "$adb_wait_attempts"); do
    state=$(run_host get-state 2>/dev/null | tr -d '\r' || true)
    if [[ "$state" == "device" ]]; then
      return 0
    fi
    echo "Waiting for authorized Android device ($attempt/$adb_wait_attempts)" >&2
    sleep "$adb_wait_delay"
  done
  echo "No authorized Android device after $adb_wait_attempts attempts" >&2
  return 1
}

keep_device_awake() {
  run_host shell svc power stayon true >/dev/null 2>&1 || true
  run_host shell input keyevent KEYCODE_WAKEUP >/dev/null 2>&1 || true
  run_host shell wm dismiss-keyguard >/dev/null 2>&1 || true
}

cleanup_device() {
  timeout --kill-after=5s 15s env MSYS_NO_PATHCONV=1 "$adb_bin" "${serial_args[@]}" \
    shell svc power stayon false >/dev/null 2>&1 || true
}

record_device() {
  {
    echo "date=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    for prop in ro.product.manufacturer ro.product.model ro.product.device \
      ro.build.version.release ro.build.version.sdk ro.product.cpu.abilist; do
      echo "$prop=$(run_host shell getprop "$prop" | tr -d '\r')"
    done
    echo "apk_sha256=$(sha256sum "$apk" | cut -d' ' -f1)"
    echo "commit=$expected_commit"
    echo "app_package=$app_package"
    echo "prefix=$prefix"
  } | tee "$report_dir/device.log"
}

collect_failure_diagnostics() {
  local original_status="$1"
  local diagnostics_dir="$report_dir/diagnostics"
  local collector_out collector_err collector_status
  if [[ -e "$diagnostics_dir" || -L "$diagnostics_dir" ]]; then
    echo "Refusing to overwrite existing diagnostics directory: $diagnostics_dir" >&2
    return 0
  fi
  collector_out="$(mktemp)"
  collector_err="$(mktemp)"
  TERMUX_PREFIX="$prefix" APP_PACKAGE="$app_package" \
    ANDROID_SERIAL="${ANDROID_SERIAL:-}" ADB="$adb_bin" \
    MSYS_NO_PATHCONV=1 \
    python3 - --report-dir "$report_dir" --exit-status "$original_status" \
    < "$diagnostics_collector" > "$collector_out" 2> "$collector_err"
  collector_status=$?
  if [[ "$collector_status" -ne 0 || ! -s "$diagnostics_dir/summary.json" ]]; then
    mkdir -p "$diagnostics_dir"
    printf 'collector_status=%s\nstdout_bytes=%s\nstderr_bytes=%s\n' \
      "$collector_status" "$(wc -c < "$collector_out" | tr -d ' ')" \
      "$(wc -c < "$collector_err" | tr -d ' ')" \
      > "$diagnostics_dir/collector-error.txt"
    printf 'exit_status=%s\n' "$original_status" \
      > "$diagnostics_dir/exit-status.txt"
  fi
  rm -f "$collector_out" "$collector_err"
  echo "Failure diagnostics collected in $diagnostics_dir (original status $original_status)"
}

on_exit() {
  local original_status=$?
  trap - EXIT
  set +e
  if [[ "$original_status" -ne 0 ]]; then
    collect_failure_diagnostics "$original_status"
  fi
  cleanup_device
  exit "$original_status"
}

trap on_exit EXIT
wait_for_device
keep_device_awake

official_packages_before=$(run_host shell pm list packages | tr -d '\r' \
  | grep -vx "package:$app_package" | sort || true)

run_host uninstall "$app_package" > "$report_dir/uninstall.log" 2>&1 || true
run_host install -g "$apk" | tee "$report_dir/install.log"
record_device
run_host shell monkey -p "$app_package" -c android.intent.category.LAUNCHER 1 \
  > "$report_dir/launch.log" 2>&1 || true

bootstrapped=0
for attempt in $(seq 1 "$attempts"); do
  if run_host shell "run-as $app_package /system/bin/sh -c 'test -x $prefix/bin/bash'" 2>/dev/null; then
    bootstrapped=1
    break
  fi
  echo "Waiting for bootstrap ($attempt/$attempts)"
  sleep "$delay"
done
if [[ "$bootstrapped" != 1 ]]; then
  echo "Bootstrap did not complete within the timeout" >&2
  exit 1
fi

cat > "$report_dir/on-device-test.sh" <<'DEVICE_SCRIPT'
#!/system/bin/sh
set -eu
export PREFIX="@PREFIX@"
export HOME="${PREFIX%/usr}/home"
export TMPDIR="$PREFIX/tmp"
export PATH="$PREFIX/bin"
export LD_LIBRARY_PATH="$PREFIX/lib"
export TERMUX_PACKAGE_MANAGER=apt
export TERMUX_PACKAGE_ARCH=aarch64
cd "$HOME"

is_prefix_ancestor() {
  candidate="$1"
  [ "$candidate" = "/." ] && candidate="/"
  ancestor="$PREFIX"
  while [ "$ancestor" != "/" ]; do
    ancestor=$(dirname "$ancestor")
    [ "$candidate" = "$ancestor" ] && return 0
  done
  return 1
}

echo "=== apt-get update ==="
apt-get update
echo "=== apt-get check ==="
apt-get check
echo "=== install requested packages ==="
apt-get install -y clang git python make cmake
echo "=== installed package status ==="
for package in clang git python make cmake; do
  dpkg-query -W -f='${Package} ${Version} ${Status}\n' "$package"
done
echo "=== cmake declared dependencies ==="
dpkg-query -W -f='${Depends}\n' cmake
echo "=== binary checks ==="
git --version
python --version
make --version
cmake --version
clang --version
echo "=== upgrade attempt ==="
upgrade_package="@UPGRADE@"
repo_version=$(dpkg-query -W -f='${Version}' "$upgrade_package")
lower_version="${repo_version}~downgradeproof"
dpkg --compare-versions "$lower_version" lt "$repo_version"
fixture_root="$HOME/.custom-prefix-upgrade-fixture"
marker="$PREFIX/share/custom-prefix-upgrade-proof/marker"
rm -rf "$fixture_root"
mkdir -p "$fixture_root"
cd "$fixture_root"
apt-get download "$upgrade_package"
deb=""
for candidate in ./${upgrade_package}_*.deb; do
  if [ -f "$candidate" ]; then
    deb="$candidate"
    break
  fi
done
if [ -z "$deb" ]; then
  echo "No downloaded package found for $upgrade_package" >&2
  exit 1
fi
command -v dpkg-deb >/dev/null 2>&1
rm -rf pkg fixture.deb
dpkg-deb -R "$deb" pkg
sed -i "s/^Version: .*/Version: $lower_version/" pkg/DEBIAN/control
grep -qxF "Version: $lower_version" pkg/DEBIAN/control
mkdir -p "pkg$PREFIX/share/custom-prefix-upgrade-proof"
printf '%s\n' 'synthetic downgrade fixture for genuine upgrade proof' > "pkg$marker"
dpkg-deb -b pkg fixture.deb
echo "=== downgrade fixture ==="
echo "upgrade_package=$upgrade_package"
echo "repo_version=$repo_version"
echo "downgrade_version=$lower_version"
apt-get install -y --allow-downgrades --allow-unauthenticated ./fixture.deb
downgrade_installed_version=$(dpkg-query -W -f='${Version}' "$upgrade_package")
echo "downgrade_installed_version=$downgrade_installed_version"
test "$downgrade_installed_version" = "$lower_version"
test -f "$marker"
echo "downgrade_installed=true"
echo "=== genuine upgrade ==="
apt-get install --only-upgrade -y "$upgrade_package"
upgrade_installed_version=$(dpkg-query -W -f='${Version}' "$upgrade_package")
echo "upgrade_installed_version=$upgrade_installed_version"
test "$upgrade_installed_version" = "$repo_version"
test ! -e "$marker"
cd "$HOME"
echo "genuine_upgrade=true"
echo "=== installed paths ==="
for package in coreutils clang git python make cmake; do
  dpkg -L "$package" | while IFS= read -r path; do
    [ -n "$path" ] || continue
    case "$path" in
      "$PREFIX"|"$PREFIX"/*) ;;
      *)
        if ! is_prefix_ancestor "$path"; then
          echo "Installed path outside custom prefix: $path (package $package)" >&2
          exit 1
        fi
        ;;
    esac
  done
done
echo "=== repository configuration ==="
if grep -R -E 'packages(-cf)?\.termux\.dev' "$PREFIX/etc/apt" 2>/dev/null; then
  echo "Official Termux repository reference found in custom apt configuration" >&2
  exit 1
fi
expected_source='deb [signed-by=@PREFIX@/etc/apt/trusted.gpg.d/custom-prefix-archive.gpg] https://od-prog.github.io/termux-app/apt stable main'
grep -qxF "$expected_source" "$PREFIX/etc/apt/sources.list"
test -s "$PREFIX/etc/apt/trusted.gpg.d/custom-prefix-archive.gpg"
echo "DEVICE_TEST_PASS"
DEVICE_SCRIPT
sed -e "s|@PREFIX@|$prefix|g" -e "s|@UPGRADE@|$upgrade_package|g" \
  "$report_dir/on-device-test.sh" > "$report_dir/on-device-test.rendered.sh"

run_host push "$report_dir/on-device-test.rendered.sh" /data/local/tmp/custom-prefix-test.sh \
  | tee "$report_dir/push.log"
set +e
run_host shell "run-as $app_package /system/bin/sh /data/local/tmp/custom-prefix-test.sh" \
  2>&1 | tee "$report_dir/apt-test.log"
test_status=${PIPESTATUS[0]:-1}
set -e
if [[ "$test_status" != 0 ]]; then
  echo "On-device apt test failed with status $test_status" >&2
  exit "$test_status"
fi
grep -q 'DEVICE_TEST_PASS' "$report_dir/apt-test.log"

official_packages_after=$(run_host shell pm list packages | tr -d '\r' \
  | grep -vx "package:$app_package" | sort || true)
if [[ "$official_packages_before" != "$official_packages_after" ]]; then
  echo "Installed package set changed during the test" >&2
  exit 1
fi
if grep -q '^package:com.termux$' <<< "$official_packages_after"; then
  echo "official_com_termux_present=true"
else
  echo "official_com_termux_present=false"
fi

MSYS_NO_PATHCONV=1 DEVICE_PREFIX="$prefix" python3 - "$report_dir" "$app_package" "$upgrade_package" "$expected_commit" <<'PY'
import json
import os
import re
import sys
from pathlib import Path

report_dir = Path(sys.argv[1])
expected_commit = sys.argv[4]
prefix = os.environ["DEVICE_PREFIX"]
log = (report_dir / "apt-test.log").read_text(errors="replace")
device = (report_dir / "device.log").read_text(errors="replace")
device_info = dict(
    line.split("=", 1) for line in device.splitlines() if "=" in line
)
def log_field(name):
    match = re.search(rf"(?m)^{re.escape(name)}=(.+)$", log)
    return match.group(1) if match else None

checks = {
    "apt_update": "=== apt-get update ===" in log and "Err:" not in log,
    "apt_check": "=== apt-get check ===" in log,
    "installed_packages": (
        "=== installed package status ===" in log
        and all(
            re.search(rf"(?m)^{name} \S+ install ok installed$", log)
            for name in ("clang", "git", "python", "make", "cmake")
        )
    ),
    "declared_runtime_dependencies": (
        "=== cmake declared dependencies ===" in log
        and "libandroid-execinfo" in log.split("=== cmake declared dependencies ===", 1)[1]
        .split("=== binary checks ===", 1)[0]
    ),
    "binaries_executed": all(
        marker in log for marker in ("git version", "Python ", "GNU Make", "cmake version", "clang version")
    ),
    "upgrade_attempted": "=== upgrade attempt ===" in log,
    "genuine_upgrade": (
        "=== downgrade fixture ===" in log
        and "downgrade_installed=true" in log
        and "=== genuine upgrade ===" in log
        and "genuine_upgrade=true" in log
        and bool(log_field("downgrade_installed_version"))
        and bool(log_field("upgrade_installed_version"))
        and log_field("downgrade_installed_version") != log_field("upgrade_installed_version")
    ),
    "paths_in_custom_prefix": (
        "=== installed paths ===" in log
        and "Installed path outside custom prefix" not in log
        and "Argument list too long" not in log
    ),
    "no_official_repository": (
        "=== repository configuration ===" in log
        and "Official Termux repository reference" not in log
    ),
    "device_test_pass": "DEVICE_TEST_PASS" in log
    and device_info.get("commit") == expected_commit
    and bool(device_info.get("apk_sha256")),
}
report = {
    "schema": 1,
    "result": "PASS" if all(checks.values()) else "FAIL",
    "app_package": sys.argv[2],
    "prefix": prefix,
    "upgrade_package": sys.argv[3],
    "commit": device_info.get("commit"),
    "apk_sha256": device_info.get("apk_sha256"),
    "device": device_info,
    "upgrade_proof": {
        "repo_version": log_field("repo_version"),
        "downgrade_version": log_field("downgrade_version"),
        "downgrade_installed_version": log_field("downgrade_installed_version"),
        "upgrade_installed_version": log_field("upgrade_installed_version"),
    },
    "checks": checks,
    "log_sha256_note": "see apt-test.log artifact",
}
if report["result"] != "PASS":
    print(json.dumps(report, indent=2))
    raise SystemExit("Device report checks failed")
(report_dir / "device-report.json").write_text(json.dumps(report, indent=2) + "\n")
print(json.dumps(report, indent=2))
PY

echo "Clean-device APT test passed"
