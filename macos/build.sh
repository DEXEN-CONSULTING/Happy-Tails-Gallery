#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
rm -rf build && mkdir -p build/HappyTails.app/Contents/MacOS
for arch in arm64 x86_64; do
  swiftc -O -parse-as-library -target "$arch-apple-macos13.0" HappyTails/HappyTails.swift -o "build/HappyTails-$arch"
done
lipo -create build/HappyTails-arm64 build/HappyTails-x86_64 -output build/HappyTails.app/Contents/MacOS/HappyTails
sed "s/__BUILD__/${BUILD_NUMBER:-1}/" HappyTails/Info.plist > build/HappyTails.app/Contents/Info.plist
codesign --force --deep --sign - build/HappyTails.app
ditto -c -k --keepParent build/HappyTails.app build/HappyTails.zip
