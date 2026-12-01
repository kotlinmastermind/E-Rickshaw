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
PM_READY=0
for _ in $(seq 1 30); do
  if adb shell pm path android >/dev/null 2>&1; then
    PM_READY=1
    break
  fi
  sleep 2
done
if [ "$PM_READY" -ne 1 ]; then
  echo "::error::Package Manager service did not become ready in time."
  collect_android_diagnostics
  exit 1
fi

echo "Emulator /data storage before APK installation:"
adb shell df -h /data || true

echo "Installing Customer target APK directly to expose Package Manager errors..."
set +e
adb install -r -t "$CUSTOMER_APK" > "$DIAG_DIR/customer-apk-install.txt" 2>&1
CUSTOMER_INSTALL_RC=$?
set -e
cat "$DIAG_DIR/customer-apk-install.txt" || true
if [ "$CUSTOMER_INSTALL_RC" -ne 0 ]; then
  echo "::error::Direct Customer APK installation failed (adb exit $CUSTOMER_INSTALL_RC). See android-instrumentation-diagnostics artifact."
  collect_android_diagnostics
  exit "$CUSTOMER_INSTALL_RC"
fi
echo "Direct Customer APK installation succeeded."

echo "Installing Driver target APK directly to expose Package Manager errors..."
set +e
adb install -r -t "$DRIVER_APK" > "$DIAG_DIR/driver-apk-install.txt" 2>&1
DRIVER_INSTALL_RC=$?
set -e
cat "$DIAG_DIR/driver-apk-install.txt" || true
if [ "$DRIVER_INSTALL_RC" -ne 0 ]; then
  echo "::error::Direct Driver APK installation failed (adb exit $DRIVER_INSTALL_RC). See android-instrumentation-diagnostics artifact."
  collect_android_diagnostics
  exit "$DRIVER_INSTALL_RC"
fi
echo "Direct Driver APK installation succeeded."

echo "Running Customer and Driver Compose instrumentation tests..."
set +e
./gradlew :apps:customer-android:connectedDevDebugAndroidTest :apps:driver-android:connectedDevDebugAndroidTest --no-daemon --stacktrace
TEST_RC=$?
set -e
if [ "$TEST_RC" -ne 0 ]; then
  echo "::error::Connected Android instrumentation tests failed. Capturing emulator and Package Manager diagnostics."
  collect_android_diagnostics
fi
exit "$TEST_RC"
