#!/usr/bin/env bash
# Build firmware/frame and push it to the frame over Wi-Fi.
# Usage: firmware/tools/ota.sh <pairing-code> [host]
# Uses curl -4: macOS otherwise spends 5 s on an IPv6 (AAAA) lookup for .local names.
# Start a Wi-Fi session first (hold KEY 2 s); the code is on the back panel.
set -euo pipefail
CODE=${1:?usage: ota.sh <pairing-code> [host]}
HOST=${2:-trailframe.local}
CLI=${ARDUINO_CLI:-arduino-cli}
FQBN="esp32:esp32:esp32s3:CDCOnBoot=cdc,FlashSize=16M,PartitionScheme=app3M_fat9M_16MB,PSRAM=opi"
HERE=$(cd "$(dirname "$0")/.." && pwd)
BUILD="$HERE/frame/build"

if ! OUT=$("$CLI" compile -b "$FQBN" --output-dir "$BUILD" "$HERE/frame" 2>&1); then
  echo "$OUT" | grep -E 'error' || echo "$OUT" | tail -20
  echo "Build failed; nothing uploaded."
  exit 1
fi
echo "$OUT" | grep -E 'Sketch uses' || true
echo "Frame before: $(curl -4 -s --max-time 5 "http://$HOST/status" || echo unreachable)"
curl -4 --fail-with-body -sS --max-time 120 -F "firmware=@$BUILD/frame.ino.bin" "http://$HOST/update?code=$CODE"
echo "Waiting for the new firmware to reboot and rejoin Wi-Fi (same code)..."
for i in $(seq 1 30); do sleep 3; S=$(curl -4 -s --max-time 3 "http://$HOST/status" || true); [ -n "$S" ] && { echo "Frame after:  $S"; exit 0; }; done; echo "Frame did not come back within 90 s; if it can't rejoin Wi-Fi in 60 s it rolls back to the previous firmware."; exit 1
