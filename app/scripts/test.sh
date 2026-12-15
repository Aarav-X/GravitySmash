#!/bin/sh
# Run the Swift test suite.
#
# With full Xcode, plain `swift test` works. With Command Line Tools only,
# SwiftPM cannot locate swift-testing's Testing.framework for the test runner
# it synthesises, so plain `swift test` builds but runs zero tests. Passing the
# framework path to every target fixes that. Extra arguments go to swift test
# (for example: scripts/test.sh --filter ParserTests).
set -eu
cd "$(dirname "$0")/.."
CLT_FW=/Library/Developer/CommandLineTools/Library/Developer/Frameworks
CLT_LIB=/Library/Developer/CommandLineTools/Library/Developer/usr/lib
if [ -d "$CLT_FW/Testing.framework" ] && ! xcrun --show-sdk-platform-path >/dev/null 2>&1; then
  set -- -Xswiftc -F -Xswiftc "$CLT_FW" \
         -Xlinker -rpath -Xlinker "$CLT_FW" "$@"
  # Swift 6.3 in the Command Line Tools keeps lib_TestingInterop.dylib in usr/lib,
  # which is not on the runner's default rpath.
  if [ -f "$CLT_LIB/lib_TestingInterop.dylib" ]; then
    set -- -Xlinker -rpath -Xlinker "$CLT_LIB" "$@"
  fi
  exec swift test "$@"
fi
exec swift test "$@"
