#!/usr/bin/env bash
# Fail if the committed RunSpecimen.xcodeproj/project.pbxproj drifts from
# XcodeGen output for project.yml. Used by CI and local release prep.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PBX="$ROOT/RunSpecimen.xcodeproj/project.pbxproj"
cd "$ROOT"

if ! command -v xcodegen >/dev/null 2>&1; then
  cat <<EOF >&2
check_xcodeproj_sync: xcodegen is required.

Install the pinned release (2.46.0), for example:
  https://github.com/yonaskolb/XcodeGen/releases/tag/2.46.0
EOF
  exit 1
fi

EXPECTED_VERSION="${RS_XCODEGEN_EXPECTED_VERSION:-2.46.0}"
VERSION_LINE="$(xcodegen --version 2>/dev/null || true)"
# xcodegen prints "Version: X.Y.Z". Accept that form or a bare version string.
REPORTED_VERSION="$(
  printf '%s\n' "$VERSION_LINE" | sed -nE 's/^[[:space:]]*(Version:[[:space:]]*)?([0-9]+(\.[0-9]+)*)[[:space:]]*$/\2/p' | head -1
)"
if [[ -z "$REPORTED_VERSION" ]]; then
  echo "check_xcodeproj_sync: could not parse xcodegen --version ($VERSION_LINE)" >&2
  exit 1
fi
if [[ "$REPORTED_VERSION" != "$EXPECTED_VERSION" ]]; then
  echo "check_xcodeproj_sync: XcodeGen $EXPECTED_VERSION required, found $REPORTED_VERSION" >&2
  echo "Override only intentionally via RS_XCODEGEN_EXPECTED_VERSION (default 2.46.0)." >&2
  exit 1
fi

if [[ ! -f "$PBX" ]]; then
  echo "check_xcodeproj_sync: missing $PBX" >&2
  exit 1
fi

BEFORE="$(mktemp)"
AFTER="$(mktemp)"
cleanup() {
  rm -f "$BEFORE" "$AFTER"
}
trap cleanup EXIT

cp "$PBX" "$BEFORE"
echo "==> XcodeGen $REPORTED_VERSION"
xcodegen generate --spec "$ROOT/project.yml"
cp "$PBX" "$AFTER"

if ! cmp -s "$BEFORE" "$AFTER"; then
  echo "ERROR: apps/macos/RunSpecimen.xcodeproj/project.pbxproj drifts from XcodeGen output." >&2
  echo "Re-run: cd apps/macos && ./Scripts/generate_xcodeproj.sh" >&2
  echo "Then commit the refreshed project.pbxproj." >&2
  diff -u "$BEFORE" "$AFTER" >&2 || true
  # Restore the committed file so a failed check does not leave a dirty tree.
  cp "$BEFORE" "$PBX"
  exit 1
fi

echo "OK: project.pbxproj matches XcodeGen output"
