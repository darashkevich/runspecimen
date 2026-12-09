#!/usr/bin/env bash
# Build a drag-to-Applications .dmg from a Developer ID–signed (or smoke ad-hoc) .app.
#
# Modes:
#   release — require Developer ID–signed + stapled .app; sign / notarize / staple the .dmg
#   smoke   — ad-hoc only; no notarization (CI / local structural packaging)
#
# Usage:
#   ./Scripts/make_dmg.sh release|smoke [/path/to/RunSpecimen.app]
#
# Env:
#   RS_APP_PATH          input .app (default: build/RunSpecimen.app)
#   RS_DMG_PATH          output .dmg (default: build/RunSpecimen.dmg)
#   RS_DMG_VOLUME_NAME   volume name (default: RunSpecimen)
#   RS_SIGN_IDENTITY     optional codesign identity override
#   RS_NOTARY_PROFILE    notarytool keychain profile name (required for release)
#   Config/signing.env   sourced when present (gitignored)
#
# Fail-closed: release refuses ad-hoc / unsigned apps and missing notary profile.
# Never hardcodes secrets or identities. No -allowProvisioningUpdates.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BUILD="$ROOT/build"
ENV_FILE="$ROOT/Config/signing.env"
MODE="${1:-}"
APP_ARG="${2:-}"

# Caller-set packaging paths must win over Config/signing.env (which may export
# empty or stale RS_APP_PATH / RS_DMG_PATH). Sentinel marks "was unset".
_CALLER_RS_APP_PATH="${RS_APP_PATH-__RS_UNSET__}"
_CALLER_RS_DMG_PATH="${RS_DMG_PATH-__RS_UNSET__}"
_CALLER_RS_DMG_VOLUME_NAME="${RS_DMG_VOLUME_NAME-__RS_UNSET__}"

if [[ -f "$ENV_FILE" ]]; then
  # shellcheck disable=SC1090
  set -a && source "$ENV_FILE" && set +a
fi

if [[ "$_CALLER_RS_APP_PATH" != "__RS_UNSET__" ]]; then
  RS_APP_PATH="$_CALLER_RS_APP_PATH"
fi
if [[ "$_CALLER_RS_DMG_PATH" != "__RS_UNSET__" ]]; then
  RS_DMG_PATH="$_CALLER_RS_DMG_PATH"
fi
if [[ "$_CALLER_RS_DMG_VOLUME_NAME" != "__RS_UNSET__" ]]; then
  RS_DMG_VOLUME_NAME="$_CALLER_RS_DMG_VOLUME_NAME"
fi
unset _CALLER_RS_APP_PATH _CALLER_RS_DMG_PATH _CALLER_RS_DMG_VOLUME_NAME

APP="${APP_ARG:-${RS_APP_PATH:-$BUILD/RunSpecimen.app}}"
DMG="${RS_DMG_PATH:-$BUILD/RunSpecimen.dmg}"
VOLUME_NAME="${RS_DMG_VOLUME_NAME:-RunSpecimen}"

die() {
  echo "ERROR: $*" >&2
  exit 1
}

usage() {
  cat <<'EOF' >&2
Usage: ./Scripts/make_dmg.sh release|smoke [/path/to/RunSpecimen.app]

  release  Developer ID–signed + stapled .app → signed/notarized/stapled .dmg
  smoke    ad-hoc packaging only (CI); no notarization

Env: RS_APP_PATH RS_DMG_PATH RS_DMG_VOLUME_NAME RS_SIGN_IDENTITY RS_NOTARY_PROFILE
EOF
  exit 2
}

for arg in "$@"; do
  case "$arg" in
    *allowProvisioningUpdates*)
      die "allowProvisioningUpdates is forbidden"
      ;;
  esac
done

[[ -n "$MODE" ]] || usage
case "$MODE" in
  release|smoke) ;;
  -h|--help|help) usage ;;
  *)
    echo "ERROR: unknown mode: $MODE (expected release|smoke)" >&2
    usage
    ;;
esac

[[ -d "$APP" ]] || die "App not found at $APP — pass a .app path or run ./Scripts/build_app.sh first."
[[ "$APP" == *.app ]] || die "Expected an .app bundle, got: $APP"

resolve_bundle_executable() {
  local app="$1"
  local plist="$app/Contents/Info.plist"
  local exe=""
  if [[ ! -f "$plist" ]]; then
    printf '%s\n' "RunSpecimen"
    return 0
  fi
  if [[ -x /usr/libexec/PlistBuddy ]]; then
    exe="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$plist" 2>/dev/null || true)"
  fi
  if [[ -z "$exe" ]]; then
    exe="$(python3 -c 'import plistlib,sys
with open(sys.argv[1],"rb") as fh:
    data=plistlib.load(fh)
exe=data.get("CFBundleExecutable") or ""
if not exe:
    raise SystemExit("missing CFBundleExecutable")
print(exe)' "$plist" 2>/dev/null || true)"
  fi
  [[ -n "$exe" ]] || die "Info.plist missing CFBundleExecutable: $plist"
  printf '%s\n' "$exe"
}

BUNDLE_EXE="$(resolve_bundle_executable "$APP")"
[[ -x "$APP/Contents/MacOS/$BUNDLE_EXE" ]] \
  || die "Missing executable Contents/MacOS/$BUNDLE_EXE (CFBundleExecutable) in $APP"

# codesign -dv text (production or harness fixture).
codesign_dv_for_app() {
  local path="$1"
  if [[ -n "${RS_TEST_CODESIGN_DV_APP_FILE:-}" && -f "${RS_TEST_CODESIGN_DV_APP_FILE}" ]]; then
    if [[ "${RS_ALLOW_TEST_CODESIGN_DV:-}" != "1" ]]; then
      die "RS_TEST_CODESIGN_DV_APP_FILE requires RS_ALLOW_TEST_CODESIGN_DV=1 (test harness only)"
    fi
    cat "$RS_TEST_CODESIGN_DV_APP_FILE"
    return 0
  fi
  if ! command -v codesign >/dev/null 2>&1; then
    die "codesign is required to inspect $path"
  fi
  codesign -dv --verbose=4 "$path" 2>&1 || true
}

assert_release_app_signed() {
  local dv sig auth team
  dv="$(codesign_dv_for_app "$APP")"
  sig="$(printf '%s\n' "$dv" | awk -F= '/^Signature=/{print $2; exit}')"
  auth="$(printf '%s\n' "$dv" | awk -F= '/^Authority=/{print $2; exit}')"
  team="$(printf '%s\n' "$dv" | awk -F= '/^TeamIdentifier=/{print $2; exit}')"

  if [[ -z "$sig" && -z "$auth" ]]; then
    die "release mode refuses unsigned app (no Signature/Authority from codesign -dv): $APP"
  fi
  if [[ "$sig" == "adhoc" || "$sig" == "ad-hoc" ]]; then
    die "release mode refuses ad-hoc signed app: $APP (sign + notarize + staple first)"
  fi
  case "$auth" in
    *"Developer ID Application"*) ;;
    *)
      die "release mode requires Authority=Developer ID Application; got: ${auth:-empty}"
      ;;
  esac
  if [[ -z "$team" || "$team" == "not set" ]]; then
    die "release mode refuses app with TeamIdentifier unset (ad-hoc): $APP"
  fi
  echo "OK: app Developer ID Authority + TeamIdentifier=$team"
}

resolve_devid_identity() {
  if [[ -n "${RS_SIGN_IDENTITY:-}" ]]; then
    printf '%s\n' "$RS_SIGN_IDENTITY"
    return 0
  fi
  # Same preference surface as resolve_codesign_identity.sh / sign_and_notarize.sh:
  # env override, then keychain scan — never hardcode the identity string.
  if [[ -x "$ROOT/Scripts/resolve_codesign_identity.sh" ]]; then
    local resolved mode
    resolved="$("$ROOT/Scripts/resolve_codesign_identity.sh")"
    mode="$(printf '%s\n' "$resolved" | awk -F= '/^MODE=/{print $2; exit}')"
    local identity
    identity="$(printf '%s\n' "$resolved" | awk -F= '/^IDENTITY=/{print substr($0,10); exit}')"
    if [[ "$mode" != "adhoc" && "$identity" == *"Developer ID Application"* ]]; then
      printf '%s\n' "$identity"
      return 0
    fi
  fi
  local line
  line="$(security find-identity -v -p codesigning 2>/dev/null | grep 'Developer ID Application' | head -1 || true)"
  if [[ -z "$line" ]]; then
    echo ""
    return 0
  fi
  echo "$line" | sed -n 's/.*"\(.*\)".*/\1/p'
}

write_sha256sums() {
  local dmg_path="$1"
  local dir base digest
  dir="$(cd "$(dirname "$dmg_path")" && pwd)"
  base="$(basename "$dmg_path")"
  [[ -f "$dir/$base" ]] || die "cannot checksum missing dmg: $dmg_path"
  if command -v shasum >/dev/null 2>&1; then
    digest="$( (cd "$dir" && shasum -a 256 "$base") | awk '{print $1}' )"
  elif command -v sha256sum >/dev/null 2>&1; then
    digest="$( (cd "$dir" && sha256sum "$base") | awk '{print $1}' )"
  else
    die "shasum or sha256sum required to write SHA256SUMS"
  fi
  # Release SHA256SUMS style: "<hex>  <filename>\n" (two spaces).
  printf '%s  %s\n' "$digest" "$base" >"$dir/SHA256SUMS"
  echo "Wrote $dir/SHA256SUMS"
  cat "$dir/SHA256SUMS"
}

create_dmg() {
  local stage
  command -v hdiutil >/dev/null 2>&1 || die "hdiutil is required (macOS only)"
  mkdir -p "$(dirname "$DMG")"
  rm -f "$DMG"
  stage="$(mktemp -d "${TMPDIR:-/tmp}/rs-dmg.XXXXXX")"
  cleanup_stage() { rm -rf "$stage"; }
  trap cleanup_stage EXIT

  echo "Staging drag-to-Applications layout in $stage"
  ditto "$APP" "$stage/RunSpecimen.app"
  ln -s /Applications "$stage/Applications"

  echo "Creating UDZO image: $DMG (volume: $VOLUME_NAME)"
  hdiutil create \
    -volname "$VOLUME_NAME" \
    -srcfolder "$stage" \
    -ov \
    -format UDZO \
    "$DMG"

  cleanup_stage
  trap - EXIT
  [[ -f "$DMG" ]] || die "hdiutil did not produce $DMG"
  echo "Created: $DMG"
  ls -lh "$DMG"
}

sign_dmg_release() {
  local identity
  identity="$(resolve_devid_identity)"
  [[ -n "$identity" ]] || die "Cannot sign .dmg: no Developer ID Application identity. Set RS_SIGN_IDENTITY or install the cert — see apps/macos/NOTARIZATION.md"
  case "$identity" in
    *"Developer ID Application"*) ;;
    -)
      die "release mode refuses ad-hoc identity for .dmg signing"
      ;;
    *)
      die "release mode requires a Developer ID Application identity; got: $identity"
      ;;
  esac
  echo "Signing .dmg with: $identity"
  codesign --force --sign "$identity" --timestamp "$DMG"
  codesign --verify --verbose=2 "$DMG"
}

sign_dmg_smoke() {
  echo "Smoke mode: ad-hoc signing .dmg (no notarization)"
  codesign --force --sign - "$DMG" || {
    echo "WARNING: ad-hoc codesign of .dmg failed; continuing (smoke structural only)" >&2
  }
}

notarize_and_staple_dmg() {
  local profile="${RS_NOTARY_PROFILE:-}"
  [[ -n "$profile" ]] || die "RS_NOTARY_PROFILE is required for release (notarytool keychain profile name). See apps/macos/NOTARIZATION.md"

  echo "Submitting .dmg to notarytool (keychain profile: $profile)…"
  xcrun notarytool submit "$DMG" --keychain-profile "$profile" --wait

  echo "Stapling .dmg…"
  xcrun stapler staple "$DMG"
  xcrun stapler validate "$DMG"

  echo "Gatekeeper assess (open / primary-signature)…"
  spctl -a -t open --context context:primary-signature -vv "$DMG"
  echo "Notarized + stapled OK: $DMG"
}

# --- mode guards (run before packaging) ---
if [[ "$MODE" == "release" ]]; then
  [[ -n "${RS_NOTARY_PROFILE:-}" ]] \
    || die "release mode requires RS_NOTARY_PROFILE (notarytool keychain profile name)"
  assert_release_app_signed
  if [[ "${RS_ALLOW_TEST_CODESIGN_DV:-}" == "1" && -n "${RS_TEST_CODESIGN_DV_APP_FILE:-}" ]]; then
    echo "OK: release mode guards passed (test fixture; skipping hdiutil / notarize)"
    exit 0
  fi
  if ! xcrun --find stapler >/dev/null 2>&1; then
    die "xcrun stapler is required for release mode"
  fi
  xcrun stapler validate "$APP" \
    || die "release mode requires a stapled .app (run ./Scripts/sign_and_notarize.sh staple first): $APP"
fi

# Harness-only short-circuit after smoke arg/mode validation.
if [[ "$MODE" == "smoke" && "${RS_DMG_GUARD_ONLY:-}" == "1" ]]; then
  echo "OK: smoke mode guards passed (RS_DMG_GUARD_ONLY=1)"
  exit 0
fi

create_dmg

if [[ "$MODE" == "release" ]]; then
  sign_dmg_release
  notarize_and_staple_dmg
else
  sign_dmg_smoke
fi

write_sha256sums "$DMG"
echo "DMG OK ($MODE): $DMG"
