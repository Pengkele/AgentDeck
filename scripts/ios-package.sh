#!/usr/bin/env bash
# No developer credentials or provisioning profiles are needed on the builder.
set -euo pipefail
cd "$(dirname "$0")/.."

root="$PWD"
output="$root/dist/ios"
if [[ -e "ios/AgentX/AgentXStreamConsent.bin" ]]; then
  echo "Remove any simulator-only consent fixture before building public packages."
  exit 1
fi
build="$root/build/ios"
mkdir -p "$output" "$build"
number="${BUILD_NUMBER:-$((10 + ${GITHUB_RUN_NUMBER:-0}))}"
[[ "$number" =~ ^[1-9][0-9]+$ && "$number" -ge 10 ]] || { echo "Invalid build number"; exit 2; }

plist() {
  /usr/libexec/PlistBuddy -c "Print :$2" "$1/Info.plist"
}

for variant in Sideloadly Widgets; do
  spec=project.yml
  project=AgentX
  if [[ "$variant" == Widgets ]]; then
    spec=widgets.yml
    project=AgentXWidgets
  fi
  (cd ios && xcodegen generate --spec "$spec")
  xcodebuild -quiet -project "ios/$project.xcodeproj" -scheme AgentX \
    -configuration Release -destination 'generic/platform=iOS' \
    -derivedDataPath "$build/$variant" CURRENT_PROJECT_VERSION="$number" \
    CODE_SIGNING_ALLOWED=NO build

  stage="$(mktemp -d "$build/$variant.XXXXXX")"
  mkdir -p "$stage/Payload"
  app="$stage/Payload/AgentX.app"
  ditto "$build/$variant/Build/Products/Release-iphoneos/AgentX.app" "$app"
  version="$(plist "$app" CFBundleShortVersionString)"
  [[ "$(plist "$app" CFBundleIdentifier)" == com.pengkele.agentdeck.native ]]
  [[ "$(plist "$app" CFBundleVersion)" == "$number" ]]
  [[ "$(plist "$app" DTPlatformName)" == iphoneos ]]
  [[ "$(plist "$app" UIDeviceFamily:0)" == 1 ]]
  if plist "$app" UIDeviceFamily:1 >/dev/null 2>&1; then
    echo "Unexpected device family. AgentX targets iPhone only."
    exit 1
  fi
  [[ -x "$app/AgentX" && -f "$app/Assets.car" && ! -e "$app/AgentXStreamConsent.bin" ]]
  xcrun lipo "$app/AgentX" -verify_arch arm64

  extension="$app/PlugIns/AgentXWidget.appex"
  if [[ "$variant" == Widgets ]]; then
    [[ "$(plist "$extension" UIDeviceFamily:0)" == 1 ]]
    [[ "$(plist "$extension" CFBundleIdentifier)" == com.pengkele.agentdeck.native.Dashboard ]]
    [[ "$(plist "$extension" CFBundleVersion)" == "$number" ]]
    [[ "$(plist "$extension" CFBundleShortVersionString)" == "$version" ]]
    # Retain the requested group in the signature metadata for the eventual
    # signer. These ad hoc signatures cannot install the app on a device.
    cp ios/Config/AppGroup.entitlements "$output/"
    for bundle in "$extension" "$app"; do
      codesign --force --sign - --timestamp=none --entitlements ios/Config/AppGroup.entitlements "$bundle"
      codesign --verify --strict "$bundle"
    done
  else
    [[ ! -d "$app/PlugIns" ]]
  fi
  file="AgentX-$version-$variant.ipa"
  (cd "$stage" && COPYFILE_DISABLE=1 zip -qyr "$file" Payload)
  unzip -tq "$stage/$file"
  mv "$stage/$file" "$output/$file"
done

(cd "$output" && shasum -a 256 "AgentX-$version-Sideloadly.ipa" "AgentX-$version-Widgets.ipa" > SHA256SUMS)
cat "$output/SHA256SUMS"
