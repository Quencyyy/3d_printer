#!/usr/bin/env bash
set -euo pipefail
export DOTNET_CLI_TELEMETRY_OPTOUT=1
export AVALONIA_TELEMETRY_OPTOUT=1
controller_dir="$(cd "$(dirname "$0")/.." && pwd)"
project_dir="$(cd "$controller_dir/.." && pwd)"
output_dir="$project_dir/releases/macos-arm64"
app_dir="$output_dir/QuencyPrinter.app"
dotnet run --project "$controller_dir/Printer.Tests"
dotnet publish "$controller_dir/Printer.Desktop/Printer.Desktop.csproj" -c Release -r osx-arm64 --self-contained true -p:PublishSingleFile=false -o "$app_dir/Contents/MacOS"
cat > "$app_dir/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd"><plist version="1.0"><dict><key>CFBundleExecutable</key><string>QuencyPrinter</string><key>CFBundleIdentifier</key><string>local.quency.printer</string><key>CFBundleName</key><string>QuencyPrinter</string><key>CFBundleDisplayName</key><string>Quency Printer</string><key>CFBundleVersion</key><string>0.1.0</string><key>CFBundleShortVersionString</key><string>0.1.0</string><key>CFBundlePackageType</key><string>APPL</string><key>NSHighResolutionCapable</key><true/></dict></plist>
PLIST
codesign --force --deep --sign - "$app_dir"
codesign --verify --deep --strict "$app_dir"
cp "$controller_dir/README.zh-TW.md" "$controller_dir/THIRD-PARTY-NOTICES.txt" "$output_dir/"
cp -R "$controller_dir/samples" "$output_dir/"
ditto -c -k --keepParent "$output_dir" "$project_dir/releases/QuencyPrinter-0.1.0-macos-arm64.zip"
