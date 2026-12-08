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

Install:
  brew install xcodegen
EOF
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
echo "==> XcodeGen $(xcodegen --version 2>/dev/null || true)"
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
