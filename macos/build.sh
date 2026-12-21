#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
rm -rf build && mkdir -p build/HappyTails.app/Contents/MacOS build/HappyTails.app/Contents/Resources build/AppIcon.iconset
for size in 16 32 128 256 512; do
  sips -z $size $size HappyTails/Resources/app-icon-1024.png --out "build/AppIcon.iconset/icon_${size}x${size}.png" >/dev/null
  sips -z $((size * 2)) $((size * 2)) HappyTails/Resources/app-icon-1024.png --out "build/AppIcon.iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns build/AppIcon.iconset -o build/HappyTails.app/Contents/Resources/AppIcon.icns
cp HappyTails/Resources/menubarTemplate.png HappyTails/Resources/menubarTemplate@2x.png build/HappyTails.app/Contents/Resources/
for arch in arm64 x86_64; do
  swiftc -O -parse-as-library -target "$arch-apple-macos13.0" HappyTails/HappyTails.swift -o "build/HappyTails-$arch"
done
lipo -create build/HappyTails-arm64 build/HappyTails-x86_64 -output build/HappyTails.app/Contents/MacOS/HappyTails
sed "s/__BUILD__/${BUILD_NUMBER:-1}/" HappyTails/Info.plist > build/HappyTails.app/Contents/Info.plist
codesign --force --deep --sign - build/HappyTails.app
ditto -c -k --keepParent build/HappyTails.app build/HappyTails.zip
