#!/usr/bin/env bash
set -euo pipefail

export ANDROID_I_WANT_MY_TCG=yes
export PATH="$ANDROID_HOME/cmdline-tools/latest/bin:$ANDROID_HOME/emulator:$ANDROID_HOME/platform-tools:$PATH"

artifacts_dir="$PWD/artifacts"
mkdir -p "$artifacts_dir"
log="$artifacts_dir/emulator.log"
emulator_pid=""

cleanup() {
  if [ -n "${emulator_pid:-}" ] && kill -0 "$emulator_pid" 2>/dev/null; then
    adb -s emulator-5554 emu kill >/dev/null 2>&1 || true
    sleep 5
    kill "$emulator_pid" >/dev/null 2>&1 || true
    sleep 1
    kill -9 "$emulator_pid" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
start_epoch=$(date +%s)
echo "stage=start t=$(now)"

"$ANDROID_HOME/emulator/emulator" -version | head -n 5 | tee "$artifacts_dir/emulator-version.txt"
"$ANDROID_HOME/emulator/emulator" -accel-check | tee "$artifacts_dir/emulator-accel-check.txt" || true

avd_name="g6_tcg_api35"
echo no | avdmanager create avd --force --name "$avd_name" \
  --package "system-images;android-35;aosp_atd;arm64-v8a" \
  --device pixel_2 | tee "$artifacts_dir/avd-create.txt"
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
cp "$config" "$artifacts_dir/avd-config.txt"

echo "stage=launch t=$(now)"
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
  tail -n 200 "$log" >&2 || true
  exit 1
fi

adb_online=0
for attempt in $(seq 1 180); do
  if ! kill -0 "$emulator_pid" 2>/dev/null; then
    echo "Emulator process exited while waiting for adb." >&2
    tail -n 200 "$log" >&2 || true
    exit 1
  fi
  state="$(adb get-state 2>/dev/null || true)"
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
  tail -n 200 "$log" >&2 || true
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
fi

echo "stage=wait-boot t=$(now)"
booted=0
stable_checks=0
last_pid=""
for attempt in $(seq 1 240); do
  if ! kill -0 "$emulator_pid" 2>/dev/null; then
    echo "Emulator process exited during boot." >&2
    tail -n 200 "$log" >&2 || true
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
  tail -n 200 "$log" >&2 || true
  exit 1
fi
echo "Stable boot completed after $(( $(date +%s) - start_epoch ))s"

abi="$(adb shell getprop ro.product.cpu.abi | tr -d '\r')"
api="$(adb shell getprop ro.build.version.sdk | tr -d '\r')"
echo "$abi" | tee "$artifacts_dir/emulator-abi.txt"
echo "$api" | tee "$artifacts_dir/emulator-api.txt"
test "$abi" = "arm64-v8a"
test "$api" = "35"
adb shell settings put global hide_error_dialogs 1 || true
adb shell settings put global window_animation_scale 0 || true
adb shell settings put global transition_animation_scale 0 || true
adb shell settings put global animator_duration_scale 0 || true
{
  echo "boot_total_seconds=$(( $(date +%s) - start_epoch ))"
  echo "flavor=$(adb shell getprop ro.build.flavor | tr -d '\r')"
  echo "timeout_multiplier=$(adb shell getprop ro.hw_timeout_multiplier | tr -d '\r')"
  echo "system_server_pid=$(adb shell pidof system_server | tr -d '\r')"
  echo "boot_completed=$(adb shell getprop sys.boot_completed | tr -d '\r')"
} | tee "$artifacts_dir/emulator-boot-info.txt"

echo "stage=install t=$(now)"
adb install -r -t apks/app-debug-arm64.apk | tee "$artifacts_dir/app-install.txt"
adb install -r -t apks/app-debug-androidTest.apk | tee "$artifacts_dir/test-apk-install.txt"
runner="$(adb shell pm list instrumentation | tr -d '\r' | sed -n 's/^instrumentation:\([^ ]*\).*/\1/p' | head -n 1)"
echo "$runner" | tee "$artifacts_dir/instrumentation-runner.txt"
test -n "$runner"

echo "stage=model-push t=$(now)"
adb push apks/SmolLM2-135M-Instruct-Q4_K_M.gguf /data/local/tmp/g6-model.gguf | tee "$artifacts_dir/model-push.txt"
adb shell chmod 644 /data/local/tmp/g6-model.gguf
adb shell "run-as com.termux sh -c 'mkdir -p cache && cat /data/local/tmp/g6-model.gguf > cache/SmolLM2-135M-Instruct-Q4_K_M.gguf'" | tee "$artifacts_dir/model-copy.txt"
adb shell rm -f /data/local/tmp/g6-model.gguf
adb shell run-as com.termux rm -f files/g6-inference-poc-report.json || true

echo "stage=instrumentation t=$(now)"
set +e
perl -e 'alarm shift; exec @ARGV' 1800 adb shell am instrument -w -r \
  -e class com.termux.app.ai.poc.LlamaCppPocInstrumentedTest \
  "$runner" | tee "$artifacts_dir/instrumentation.txt"
test_exit=${PIPESTATUS[0]}
echo "stage=instrumentation-complete exit=${test_exit} t=$(now)"
adb shell run-as com.termux cat files/g6-inference-poc-report.json > "$artifacts_dir/g6-inference-poc-report.json" 2> "$artifacts_dir/report-pull-error.txt"
report_exit=$?
adb shell dumpsys thermalservice > "$artifacts_dir/thermalservice.txt" 2>&1
adb shell dumpsys meminfo com.termux > "$artifacts_dir/meminfo-after-test.txt" 2>&1
adb logcat -d -s CZ_G6_POC:I > "$artifacts_dir/g6-poc-logcat.txt"
adb logcat -d > "$artifacts_dir/logcat.txt" 2>&1 || true
set -e
test "$report_exit" -eq 0
test -s "$artifacts_dir/g6-inference-poc-report.json"
python3 - <<'PY'
import json
from pathlib import Path
report = json.loads(Path("artifacts/g6-inference-poc-report.json").read_text())
assert report["abi"] == "arm64-v8a"
assert report["android_api"] == 35
assert report["streamed_token_callbacks"] > 0
assert report["streamed_text"].strip()
assert report["cancel_result"] == 1
assert report["tokens_before_cancel"] > 0
assert report["live_native_engines_after_unload"] == 0
PY
test "$test_exit" -eq 0
echo "stage=complete t=$(now)"
