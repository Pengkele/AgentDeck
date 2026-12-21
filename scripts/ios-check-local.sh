#!/usr/bin/env bash
# Exercise only synthetic consent, on copies of freshly packaged CI artifacts.
set -euo pipefail
cd "$(dirname "$0")/.."
testdir="$(mktemp -d "$PWD/build/ios/consent-check.XXXXXX")"
trap 'rm -rf "$testdir"' EXIT
tool="$testdir/rcodesign.tar.gz"
curl -fsSL --retry 2 --proto '=https' --proto-redir '=https' \
  'https://github.com/indygreg/apple-platform-rs/releases/download/apple-codesign/0.29.0/apple-codesign-0.29.0-macos-universal.tar.gz' \
  -o "$tool"
echo "d98372d5524226ccf9dc0eda03d4e4f5826182dabb2fc3f2bd303ed9113a748d  $tool" | shasum -a 256 -c -
tar -xzf "$tool" -C "$testdir"
signer="$(find "$testdir" -type f -name rcodesign -print -quit)"
test -x "$signer"
python3 - "$signer" "$testdir" <<'PY'
from pathlib import Path
import sys
from scripts.prepare_phone import _local_copy
signer, root = map(Path, sys.argv[1:])
for variant in ("Sideloadly", "Widgets"):
    src, = Path("dist/ios").glob("AgentX-*-" + variant + ".ipa")
    _local_copy(src, root / (variant + ".ipa"), bytes([1]) + bytes(72), signer,
                Path("dist/ios/AppGroup.entitlements"), widgets=variant == "Widgets")
PY
unzip -q "$testdir/Widgets.ipa" -d "$testdir/verify"
app="$testdir/verify/Payload/AgentX.app"
for bundle in "$app/PlugIns/AgentXWidget.appex" "$app"; do
  codesign --verify --strict "$bundle"
  # Current codesign displays a human-readable summary without --xml.
  codesign -d --entitlements - --xml "$bundle" | plutil -convert xml1 -o - - > "$testdir/reported.plist"
  python3 - "$testdir/reported.plist" <<'PY'
from pathlib import Path
import plistlib, sys
requested = plistlib.loads(Path("dist/ios/AppGroup.entitlements").read_bytes())
signed = plistlib.loads(Path(sys.argv[1]).read_bytes())
assert signed["com.apple.security.application-groups"] == requested["com.apple.security.application-groups"]
PY
done
echo "Local package simulation verified by codesign with matching App Groups."
