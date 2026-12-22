#!/usr/bin/env bash
# Use a temporary simulator so screenshots can never include personal data.
set -euo pipefail
cd "$(dirname "$0")/.."

build="$PWD/build/ios"
shots="$build/screenshots"
fixture="$build/PinTest.json"
consent="ios/AgentX/AgentXStreamConsent.bin"
# Only this script may create the disposable simulator resource.
[[ ! -e "$consent" ]]
mkdir -p "$shots"

# Pick an installed iPhone/runtime pair without hardcoding Xcode image models.
sdk="$(xcrun --sdk iphonesimulator --show-sdk-version)"
read -r model runtime < <(xcrun simctl list devices available -j | python3 -c '
import json, re, sys
devices = json.load(sys.stdin)["devices"]
choices = [
    (tuple(map(int, runtime.split(".iOS-")[1].split("-"))), bool(re.fullmatch(r"iPhone \d+", d["name"])),
     d["deviceTypeIdentifier"], runtime)
    for runtime, rows in devices.items() if ".iOS-" in runtime
    if int(runtime.split(".iOS-")[1].split("-")[0]) <= int(sys.argv[1].split(".")[0])
    for d in rows if d["name"].startswith("iPhone") and d["isAvailable"]
]
print(*max(choices)[2:])
' "$sdk")
device="$(xcrun simctl create AgentX-CI "$model" "$runtime")"
cleanup() {
  if [[ -n "${server:-}" ]]; then kill "$server" 2>/dev/null || true; fi
  rm -f "$fixture" "$consent"
  xcrun simctl delete "$device" || true
}
trap cleanup EXIT
echo "Starting $model on $runtime at $(date -u)"
# Start the loopback fixture before the first simulator boot puts pressure
# on the host. A cold Intel runner can take tens of seconds to initialise.
rm -f "$fixture"
python3 scripts/ios-pin-test.py "$fixture" &
server=$!
xcrun simctl boot "$device"
for i in {1..120}; do
  if [[ -s "$fixture" ]]; then break; fi
  if ! kill -0 "$server" 2>/dev/null; then
    echo "The simulator TLS fixture stopped before publishing its configuration" >&2
    exit 1
  fi
  sleep 1
done
if [[ ! -s "$fixture" ]]; then
  echo "Timed out waiting for simulator TLS fixture" >&2
  exit 1
fi

# Scope the loopback exception to the simulator's debug build.
python3 - "$build/TestApp.plist" "$fixture" "$consent" <<'PY'
from pathlib import Path
import json, os, plistlib, sys, uuid
plist = plistlib.loads(Path("ios/Config/App.plist").read_bytes())
exceptions = plist["NSAppTransportSecurity"]["NSExceptionDomains"]
exceptions["127.0.0.1"] = {"NSExceptionAllowsInsecureHTTPLoads": True}
plist["AgentXTLSFixture"] = json.loads(Path(sys.argv[2]).read_text())
if fixture_id := os.getenv("AGENTX_STREAM_FIXTURE"):
    demo = uuid.UUID(fixture_id)
    if demo.version != 4 or str(demo) != fixture_id:
        raise SystemExit("Only a synthetic fixture UUIDv4 is permitted")
    plist["AgentXStreamFixture"] = str(demo)
    # Simulate a locally prepared package. This uses only a public throwaway
    # UUID, with no access to a Windows credential, directory or real device.
    import base64, hashlib, hmac, secrets, time
    seed = hashlib.sha256(("AgentX/simulator-only/v1/" + str(demo)).encode()).digest()
    ikm = hashlib.sha256(base64.urlsafe_b64encode(seed).rstrip(b"=")).digest()
    salt = secrets.token_bytes(32)
    # RFC 5869 test vector, one output block, standard library only.
    prk = hmac.digest(salt, ikm, "sha256")
    key = hmac.digest(prk, b"AgentX/relay/v2/stream-consent/v1" + bytes([1]), "sha256")
    header = bytes([1]) + int(time.time()).to_bytes(8, "big") + salt
    target = b"AgentX/consent/ppng.io/v1/" + str(demo).encode() + b"/" + b"0" * 64
    with Path(sys.argv[3]).open("xb") as f:
        f.write(header + hmac.digest(key, header + target, "sha256"))
Path(sys.argv[1]).write_bytes(plistlib.dumps(plist))
PY
(cd ios && xcodegen generate --spec project.yml)
echo "Building simulator tests at $(date -u)"
options=(-project ios/AgentX.xcodeproj -scheme AgentX
  -configuration Debug -destination "platform=iOS Simulator,id=$device"
  -derivedDataPath "$build/Simulator" -parallel-testing-enabled NO
  AGENTX_APP_PLIST="$build/TestApp.plist")
xcodebuild "${options[@]}" build-for-testing
app="$build/Simulator/Build/Products/Debug-iphonesimulator/AgentX.app"
/usr/libexec/PlistBuddy -c 'Print :AgentXTLSFixture:pin' "$app/Info.plist" >/dev/null
if [[ -n "${AGENTX_STREAM_FIXTURE:-}" ]]; then
  cmp "$consent" "$app/AgentXStreamConsent.bin"
else
  [[ ! -e "$app/AgentXStreamConsent.bin" ]]
fi
xcrun --sdk macosx swiftc scripts/ios-check-preview.swift -o "$build/check-preview"
xcodebuild "${options[@]}" -test-timeouts-enabled YES \
  -default-test-execution-time-allowance 60 test-without-building

# The app-hosted XCTest writes synthetic WidgetKit layout previews here. Keep
# the normal screenshots and test result even if Xcode removed its test host.
container="$(xcrun simctl get_app_container "$device" com.pengkele.agentdeck.native data 2>/dev/null || true)"
if [[ -n "$container" ]]; then
  for color in light dark; do
    preview="$container/Documents/$color-widgets.png"
    if [[ -s "$preview" ]]; then
      cp "$preview" "$shots/" || echo "Could not copy $color widget preview"
    fi
  done
fi

xcrun simctl install "$device" "$app"
echo "Starting screen capture at $(date -u)"
for color in light dark; do
  xcrun simctl ui "$device" appearance "$color"
  for screen in inbox review delivery organization members mascots projects team usage devices scan connection voice; do
    xcrun simctl launch --terminate-running-process "$device" com.pengkele.agentdeck.native \
      -AppleLanguages '(zh-Hans)' -AppleLocale zh_CN -AgentXPreview -Screen "$screen"
    # Cold launch may return before SwiftUI has drawn the first frame.
    # Save only a rendered preview. Never overwrite an earlier good image
    # with the white or black launch screen.
    sleep 2
    for attempt in {1..6}; do
      frame="$build/frame-$color-$screen-$attempt.png"
      xcrun simctl io "$device" screenshot "$frame"
      if "$build/check-preview" "$frame"; then
        mv "$frame" "$shots/$color-$screen.png"
        break
      fi
      if [[ "$attempt" == 6 ]]; then
        echo "No visible preview for $color-$screen" >&2
        exit 1
      fi
      echo "Waiting for visible content on $color-$screen"
      sleep 2
    done
    if [[ "$color" == "light" && ("$screen" == "organization" || "$screen" == "mascots") ]]; then
      # Only original vector art and the synthetic project above are recorded.
      # Cold simctl can miss an interrupt sent before recording starts.
      # Bound the optional clip independently of stills and XCTest. Only
      # publish a finished, reasonably sized clip from this attempt.
      python3 - "$device" "$build/$screen.mp4" "$shots" <<'PY'
from pathlib import Path
import os, signal, subprocess, sys
device, path, shots = sys.argv[1:]
clip = Path(path)
clip.unlink(missing_ok=True)
recorder = subprocess.Popen(
    ["xcrun", "simctl", "io", device, "recordVideo", "--codec=h264", path],
    start_new_session=True)
try:
    for delay in (6, 6, 4):
        try:
            recorder.wait(timeout=delay)
            break
        except subprocess.TimeoutExpired:
            recorder.send_signal(signal.SIGINT)
    if recorder.wait(timeout=5) == 0 and clip.exists() and 0 < clip.stat().st_size <= 48 * 1024**2:
        clip.replace(Path(shots) / clip.name)
    else:
        print("::warning::Simulator did not produce a usable video for", clip.name)
except subprocess.TimeoutExpired:
    print("::warning::Stopped a stalled simulator recording for", clip.name)
finally:
    if recorder.poll() is None:
        try:
            os.killpg(recorder.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        recorder.wait(timeout=5)
PY
    fi
  done
done
xcrun simctl terminate "$device" com.pengkele.agentdeck.native || true
