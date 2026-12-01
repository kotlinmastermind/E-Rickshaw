#!/usr/bin/env bash
set -u

DIAG_DIR="artifacts/android-ci"
mkdir -p "$DIAG_DIR"

collect_android_diagnostics() {
  echo "::group::Android emulator diagnostics"
  adb devices -l > "$DIAG_DIR/adb-devices.txt" 2>&1 || true
  adb get-state > "$DIAG_DIR/adb-state.txt" 2>&1 || true
  adb shell getprop > "$DIAG_DIR/device-getprop.txt" 2>&1 || true
  adb shell df -h /data > "$DIAG_DIR/device-storage.txt" 2>&1 || true
  adb shell pm list packages > "$DIAG_DIR/device-packages.txt" 2>&1 || true
  adb shell ls -la /data/anr > "$DIAG_DIR/device-anr-list.txt" 2>&1 || true
  adb logcat -d -b all -t 5000 > "$DIAG_DIR/logcat.txt" 2>&1 || true
  echo "::endgroup::"
  echo "Device state:"
  cat "$DIAG_DIR/adb-state.txt" || true
  echo "Storage:"
  cat "$DIAG_DIR/device-storage.txt" || true
  echo "Customer APK installation output:"
  cat "$DIAG_DIR/customer-apk-install.txt" 2>/dev/null || true
  echo "Driver APK installation output:"
  cat "$DIAG_DIR/driver-apk-install.txt" 2>/dev/null || true
}

wait_for_pm_ready() {
  adb wait-for-device
  for _ in $(seq 1 30); do
    if adb shell pm path android >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  return 1
}

install_apk_with_retry() {
  local label="$1"
  local apk_path="$2"
  local log_file="$3"
  local attempt=1
  local max_attempts=3
  local rc=1

  while [ "$attempt" -le "$max_attempts" ]; do
    wait_for_pm_ready || {
      echo "::error::Package Manager service did not become ready before installing $label (attempt $attempt)."
      return 1
    }
    echo "Installing $label (attempt $attempt/$max_attempts, non-streaming)..."
    set +e
    adb install --no-streaming -r -t "$apk_path" > "$log_file" 2>&1
    rc=$?
    set -e
    cat "$log_file" || true
    if [ "$rc" -eq 0 ]; then
      echo "$label installation succeeded."
      return 0
    fi
    echo "::warning::$label installation failed on attempt $attempt (exit $rc). Waiting before retry..."
    sleep 10
    attempt=$((attempt + 1))
  done

  return "$rc"
}

run_connected_test_with_install_retry() {
  local gradle_task="$1"
  local log_file="$2"
  local attempt=1
  local max_attempts=2
  local rc=1

  while [ "$attempt" -le "$max_attempts" ]; do
    wait_for_pm_ready || true
    echo "Running $gradle_task (attempt $attempt/$max_attempts)..."
    set +e
    ./gradlew "$gradle_task" --no-daemon --stacktrace 2>&1 | tee "$log_file"
    rc=${PIPESTATUS[0]}
    set -e
    if [ "$rc" -eq 0 ]; then
      return 0
    fi
    if [ "$attempt" -lt "$max_attempts" ] && grep -qE "Broken pipe|InstallException|ShellCommandUnresponsiveException|Unable to install" "$log_file"; then
      echo "::warning::$gradle_task hit transient emulator/install error on attempt $attempt; waiting for PM and retrying..."
      sleep 10
      attempt=$((attempt + 1))
      continue
    fi
    return "$rc"
  done
  return "$rc"
}

CUSTOMER_APK="apps/customer-android/build/outputs/apk/dev/debug/customer-android-dev-debug.apk"
CUSTOMER_TEST_APK="apps/customer-android/build/outputs/apk/androidTest/dev/debug/customer-android-dev-debug-androidTest.apk"
DRIVER_APK="apps/driver-android/build/outputs/apk/dev/debug/driver-android-dev-debug.apk"
DRIVER_TEST_APK="apps/driver-android/build/outputs/apk/androidTest/dev/debug/driver-android-dev-debug-androidTest.apk"

for apk in "$CUSTOMER_APK" "$CUSTOMER_TEST_APK" "$DRIVER_APK" "$DRIVER_TEST_APK"; do
  if [ ! -s "$apk" ]; then
    echo "::error::Expected APK missing or empty: $apk"
    find apps -path '*/build/outputs/apk/*' -type f -name '*.apk' -print > "$DIAG_DIR/available-apks.txt" 2>&1 || true
    cat "$DIAG_DIR/available-apks.txt" || true
    exit 1
  fi
done

echo "Checking emulator readiness before instrumentation tests..."
adb devices -l
adb wait-for-device
adb shell getprop sys.boot_completed | grep -q '^1$' || {
  echo "::error::Emulator has not completed boot."
  collect_android_diagnostics
  exit 1
}

echo "Waiting for Package Manager service readiness..."
wait_for_pm_ready || {
  echo "::error::Package Manager service did not become ready in time."
  collect_android_diagnostics
  exit 1
}

echo "Emulator /data storage before APK installation:"
adb shell df -h /data || true

install_apk_with_retry "Customer target APK" "$CUSTOMER_APK" "$DIAG_DIR/customer-apk-install.txt" || {
  rc=$?
  echo "::error::Direct Customer APK installation failed (adb exit $rc). See android-instrumentation-diagnostics artifact."
  collect_android_diagnostics
  exit "$rc"
}

install_apk_with_retry "Driver target APK" "$DRIVER_APK" "$DIAG_DIR/driver-apk-install.txt" || {
  rc=$?
  echo "::error::Direct Driver APK installation failed (adb exit $rc). See android-instrumentation-diagnostics artifact."
  collect_android_diagnostics
  exit "$rc"
}

run_connected_test_with_install_retry ":apps:customer-android:connectedDevDebugAndroidTest" "$DIAG_DIR/customer-gradle-test.txt" || {
  rc=$?
  echo "::error::Customer instrumentation tests failed. Capturing emulator and Package Manager diagnostics."
  collect_android_diagnostics
  exit "$rc"
}

run_connected_test_with_install_retry ":apps:driver-android:connectedDevDebugAndroidTest" "$DIAG_DIR/driver-gradle-test.txt" || {
  rc=$?
  echo "::error::Driver instrumentation tests failed. Capturing emulator and Package Manager diagnostics."
  collect_android_diagnostics
  exit "$rc"
}
