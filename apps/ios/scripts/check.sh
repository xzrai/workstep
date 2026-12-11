#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
swift run --scratch-path ../../tmp/ios-direct/swift-build CoreChecks
node --test --test-concurrency=2 tests/*.test.mjs
swiftc -frontend -parse WorkStep/*.swift WorkStep/Core/*.swift WorkStep/Core/Direct/*.swift WorkStepUITests/*.swift
plutil -lint WorkStep/Info.plist WorkStep.xcodeproj/project.pbxproj
