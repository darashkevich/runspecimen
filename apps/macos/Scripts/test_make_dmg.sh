#!/usr/bin/env bash
# Argument + mode guards for make_dmg.sh (fail-closed release path).
# Does not call Apple notary services. Uses codesign -dv fixtures like
# test_store_export_gate.sh; never enables allowProvisioningUpdates.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
SCRIPT=./Scripts/make_dmg.sh
chmod +x "$SCRIPT"

TMP="$(mktemp -d "${TMPDIR:-/tmp}/rs-make-dmg.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

expect_reject() {
  local label="$1"
  shift
  local out rc
  set +e
  out="$("$@" 2>&1)"
  rc=$?
  set -e
  if [[ "$rc" -eq 0 ]]; then
    echo "FAIL: expected reject ($label) but script accepted:" >&2
    echo "$out" >&2
    exit 1
  fi
  echo "OK reject: $label (rc=$rc)"
}

expect_reject_msg() {
  local label="$1"
  local needle="$2"
  shift 2
  local out rc
  set +e
  out="$("$@" 2>&1)"
  rc=$?
  set -e
  if [[ "$rc" -eq 0 ]]; then
    echo "FAIL: expected reject ($label) but script accepted:" >&2
    echo "$out" >&2
    exit 1
  fi
  echo "$out" | grep -Eq "$needle" \
    || { echo "FAIL: $label missing /$needle/: $out" >&2; exit 1; }
  echo "OK reject: $label"
}

expect_accept_guard() {
  local label="$1"
  shift
  local out
  out="$("$@" 2>&1)" \
    || { echo "FAIL: expected accept ($label): $out" >&2; exit 1; }
  echo "$out" | grep -Eq 'guards passed' \
    || { echo "FAIL: $label missing guards-passed marker: $out" >&2; exit 1; }
  echo "OK accept: $label"
}

make_min_app() {
  local app="$1"
  local exe_name="${2:-RunSpecimen}"
  mkdir -p "$app/Contents/MacOS"
  printf '#!/bin/sh\nexit 0\n' >"$app/Contents/MacOS/$exe_name"
  chmod +x "$app/Contents/MacOS/$exe_name"
  cat >"$app/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleExecutable</key><string>$exe_name</string>
  <key>CFBundleIdentifier</key><string>com.darashkevich.runspecimen</string>
</dict></plist>
EOF
}

write_dv_fixture() {
  local path="$1" authority="$2" team="$3" signature="${4:-standard}"
  cat >"$path" <<EOF
Executable=/tmp/fixture
Identifier=com.darashkevich.runspecimen
Format=app bundle with Mach-O thin (arm64)
Authority=$authority
Authority=Developer ID Certification Authority
Authority=Apple Root CA
TeamIdentifier=$team
Signature=$signature
EOF
}

APP="$TMP/RunSpecimen.app"
make_min_app "$APP"
MISSING="$TMP/missing.app"
UNSIGNED="$TMP/unsigned.app"
make_min_app "$UNSIGNED"

ADHOC_DV="$TMP/dv-adhoc.txt"
write_dv_fixture "$ADHOC_DV" "" "not set" "adhoc"
# Ad-hoc dumps often omit Authority= entirely.
cat >"$ADHOC_DV" <<'EOF'
Executable=/tmp/fixture
Identifier=com.darashkevich.runspecimen
Format=app bundle with Mach-O thin (arm64)
Signature=adhoc
TeamIdentifier=not set
EOF

EMPTY_DV="$TMP/dv-empty.txt"
cat >"$EMPTY_DV" <<'EOF'
Executable=/tmp/fixture
Identifier=com.darashkevich.runspecimen
Format=app bundle with Mach-O thin (arm64)
EOF

DIST_DV="$TMP/dv-dist.txt"
write_dv_fixture "$DIST_DV" "Apple Distribution: Fixture (ABCD123456)" "ABCD123456" "standard"

DEVID_DV="$TMP/dv-devid.txt"
write_dv_fixture "$DEVID_DV" "Developer ID Application: Fixture (UN6KF8636A)" "UN6KF8636A" "standard"

echo "==> usage / mode guards"
expect_reject "no-args" env -u RS_NOTARY_PROFILE -u RS_APP_PATH "$SCRIPT"
expect_reject_msg "unknown-mode" 'unknown mode|Usage:' \
  env -u RS_NOTARY_PROFILE "$SCRIPT" weird "$APP"
expect_reject_msg "allowProvisioningUpdates" 'allowProvisioningUpdates is forbidden' \
  env -u RS_NOTARY_PROFILE "$SCRIPT" smoke "$APP" -allowProvisioningUpdates

echo "==> missing / malformed app"
expect_reject_msg "missing-app" 'App not found' \
  env -u RS_NOTARY_PROFILE RS_DMG_GUARD_ONLY=1 "$SCRIPT" smoke "$MISSING"

BAD_SUFFIX="$TMP/NotAnAppBundle"
mkdir -p "$BAD_SUFFIX/Contents/MacOS"
printf '#!/bin/sh\nexit 0\n' >"$BAD_SUFFIX/Contents/MacOS/RunSpecimen"
chmod +x "$BAD_SUFFIX/Contents/MacOS/RunSpecimen"
expect_reject_msg "not-an-app-suffix" 'Expected an .app bundle' \
  env -u RS_NOTARY_PROFILE RS_DMG_GUARD_ONLY=1 "$SCRIPT" smoke "$BAD_SUFFIX"

NO_EXE_APP="$TMP/NoExe.app"
mkdir -p "$NO_EXE_APP/Contents/MacOS"
cat >"$NO_EXE_APP/Contents/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleExecutable</key><string>RunSpecimen</string>
</dict></plist>
EOF
expect_reject_msg "missing-CFBundleExecutable-binary" 'Contents/MacOS/RunSpecimen|CFBundleExecutable' \
  env -u RS_NOTARY_PROFILE RS_DMG_GUARD_ONLY=1 "$SCRIPT" smoke "$NO_EXE_APP"

echo "==> smoke mode accepts after guards (no hdiutil)"
expect_accept_guard "smoke-guard-only" \
  env -u RS_NOTARY_PROFILE RS_DMG_GUARD_ONLY=1 "$SCRIPT" smoke "$APP"

echo "==> caller RS_APP_PATH / RS_DMG_PATH survive Config/signing.env"
SIGNING_ENV="$ROOT/Config/signing.env"
if [[ -e "$SIGNING_ENV" ]]; then
  echo "skip: Config/signing.env already present (would clobber operator file)"
else
  cleanup_signing_env() {
    rm -f "$SIGNING_ENV"
  }
  trap 'cleanup_signing_env; rm -rf "$TMP"' EXIT
  cat >"$SIGNING_ENV" <<EOF
RS_APP_PATH=$TMP/wrong-from-signing-env.app
RS_DMG_PATH=$TMP/wrong-from-signing-env.dmg
RS_DMG_VOLUME_NAME=WrongVolume
RS_NOTARY_PROFILE=from-signing-env
EOF
  expect_accept_guard "caller-RS_APP_PATH-survives-signing.env" \
    env RS_APP_PATH="$APP" \
      RS_DMG_PATH="$TMP/caller-out.dmg" \
      RS_DMG_VOLUME_NAME=CallerVolume \
      RS_DMG_GUARD_ONLY=1 \
      "$SCRIPT" smoke
  expect_reject_msg "signing.env-used-when-caller-unset" 'App not found' \
    env -u RS_APP_PATH -u RS_DMG_PATH RS_DMG_GUARD_ONLY=1 "$SCRIPT" smoke
  cleanup_signing_env
  trap 'rm -rf "$TMP"' EXIT
fi

echo "==> release refuses without notary profile"
expect_reject_msg "release-no-profile" 'RS_NOTARY_PROFILE' \
  env -u RS_NOTARY_PROFILE \
    RS_ALLOW_TEST_CODESIGN_DV=1 \
    RS_TEST_CODESIGN_DV_APP_FILE="$DEVID_DV" \
    "$SCRIPT" release "$APP"

echo "==> release refuses ad-hoc / unsigned / wrong Authority"
expect_reject_msg "release-adhoc" 'ad-hoc|adhoc' \
  env RS_NOTARY_PROFILE=rs-test-profile \
    RS_ALLOW_TEST_CODESIGN_DV=1 \
    RS_TEST_CODESIGN_DV_APP_FILE="$ADHOC_DV" \
    "$SCRIPT" release "$APP"

expect_reject_msg "release-unsigned" 'unsigned|Authority' \
  env RS_NOTARY_PROFILE=rs-test-profile \
    RS_ALLOW_TEST_CODESIGN_DV=1 \
    RS_TEST_CODESIGN_DV_APP_FILE="$EMPTY_DV" \
    "$SCRIPT" release "$UNSIGNED"

expect_reject_msg "release-apple-distribution" 'Developer ID Application' \
  env RS_NOTARY_PROFILE=rs-test-profile \
    RS_ALLOW_TEST_CODESIGN_DV=1 \
    RS_TEST_CODESIGN_DV_APP_FILE="$DIST_DV" \
    "$SCRIPT" release "$APP"

echo "==> release accepts Developer ID fixture guards (no notary network)"
expect_accept_guard "release-devid-fixture" \
  env RS_NOTARY_PROFILE=rs-test-profile \
    RS_ALLOW_TEST_CODESIGN_DV=1 \
    RS_TEST_CODESIGN_DV_APP_FILE="$DEVID_DV" \
    "$SCRIPT" release "$APP"

echo "==> test fixtures refused without RS_ALLOW_TEST_CODESIGN_DV"
expect_reject_msg "fixture-without-allow" 'RS_ALLOW_TEST_CODESIGN_DV' \
  env RS_NOTARY_PROFILE=rs-test-profile \
    RS_TEST_CODESIGN_DV_APP_FILE="$DEVID_DV" \
    "$SCRIPT" release "$APP"

echo "OK: make_dmg argument and mode guards"
