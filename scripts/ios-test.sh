#!/usr/bin/env bash
# Use a temporary simulator so screenshots can never include personal data.
set -euo pipefail
cd "$(dirname "$0")/.."

build="$PWD/build/ios"
shots="$build/screenshots"
fixture="$PWD/ios/Tests/build/PinTest.json"
mkdir -p "$shots" "$(dirname "$fixture")"

# Pick an installed iPhone/runtime pair without hardcoding Xcode image models.
read -r model runtime < <(xcrun simctl list devices available -j | python3 -c '
import json, sys
devices = json.load(sys.stdin)["devices"]
choices = [
    (tuple(map(int, runtime.split(".iOS-")[1].split("-"))), "Pro" not in d["name"],
     d["deviceTypeIdentifier"], runtime)
    for runtime, rows in devices.items() if ".iOS-" in runtime
    for d in rows if d["name"].startswith("iPhone") and d["isAvailable"]
]
print(*max(choices)[2:])
')
device="$(xcrun simctl create AgentX-CI "$model" "$runtime")"
cleanup() {
  if [[ -n "${server:-}" ]]; then kill "$server" 2>/dev/null || true; fi
  rm -f "$fixture"
  xcrun simctl delete "$device" || true
}
trap cleanup EXIT
xcrun simctl bootstatus "$device" -b
rm -f "$fixture"
python3 scripts/ios-pin-test.py "$fixture" &
server=$!
for i in {1..50}; do
  [[ -s "$fixture" ]] && break
  kill -0 "$server"
  sleep 0.2
done
[[ -s "$fixture" ]]

# Scope the loopback exception to the simulator's debug build.
python3 - "$build/TestApp.plist" <<'PY'
from pathlib import Path
import plistlib, sys
plist = plistlib.loads(Path("ios/Config/App.plist").read_bytes())
exceptions = plist["NSAppTransportSecurity"]["NSExceptionDomains"]
exceptions["127.0.0.1"] = {"NSExceptionAllowsInsecureHTTPLoads": True}
Path(sys.argv[1]).write_bytes(plistlib.dumps(plist))
PY
(cd ios && xcodegen generate --spec project.yml)
xcodebuild -quiet -project ios/AgentX.xcodeproj -scheme AgentX \
  -configuration Debug -destination "platform=iOS Simulator,id=$device" \
  -derivedDataPath "$build/Simulator" -parallel-testing-enabled NO \
  AGENTX_APP_PLIST="$build/TestApp.plist" test
app="$build/Simulator/Build/Products/Debug-iphonesimulator/AgentX.app"
test -s "$app/PlugIns/AgentXTests.xctest/PinTest.json"
xcrun simctl install "$device" "$app"
for color in light dark; do
  xcrun simctl ui "$device" appearance "$color"
  for screen in inbox review projects team usage devices scan; do
    xcrun simctl launch --terminate-running-process "$device" com.pengkele.agentdeck.native \
      -AppleLanguages '(zh-Hans)' -AppleLocale zh_CN -AgentXPreview -Screen "$screen"
    sleep 2
    xcrun simctl io "$device" screenshot "$shots/$color-$screen.png"
  done
done
