# Developer ID notarization — Target B ship path

Primary v1 distribution for the RunSpecimen macOS app. Mac App Store (Target A)
remains a stretch; see [APP_STORE.md](APP_STORE.md).

**This machine may have no signing identity.** Scripts under `Scripts/` fail with
setup instructions when certs or notary credentials are missing. Do not commit
secrets; use `Config/signing.env` (gitignored) copied from the example.

## Prerequisites

| Item | How to obtain |
| --- | --- |
| Apple Developer Program membership | [developer.apple.com](https://developer.apple.com) |
| **Developer ID Application** certificate | Xcode → Settings → Accounts → Manage Certificates, or Certificates, Identifiers & Profiles |
| Team ID | Membership details in the Apple Developer portal (`UN6KF8636A` for this project) |
| Notary credentials | App Store Connect → Users and Access → Integrations → **Team Keys** (Issuer ID + Key ID + `.p8`), **or** an Apple ID app-specific password for `notarytool` |
| Full **Xcode.app** (recommended) | Archive / Organizer; CLT can compile via `Scripts/build_app.sh` but Archive UI needs Xcode |
| Hardened Runtime | Enabled at codesign time (`--options runtime`) — required for notarization |

Check local readiness:

```bash
cd apps/macos
./Scripts/check_signing_identity.sh
```

Expected when ready: one line containing `Developer ID Application: …`
(for Yahor: `Developer ID Application: YAHOR DARASHKEVICH (UN6KF8636A)`).
When not ready: non-zero exit and install steps (current status on many build hosts).

## Exact ship sequence (CLI)

Pasteable blocks below contain **no `#` comment lines** (zsh treats a leading
`#` poorly when pasting multi-line selections on some setups).

### 1. Build the `.app`

```bash
cd apps/macos
./Scripts/build_app.sh
```

Output: `build/RunSpecimen.app` (ad-hoc signed for local smoke).
For a distribution build, re-sign with Developer ID (next step) rather than shipping
the ad-hoc signature.

### 2. Codesign with Developer ID + Hardened Runtime

```bash
cd apps/macos
cp -n Config/signing.env.example Config/signing.env
set -a && source Config/signing.env && set +a
./Scripts/sign_and_notarize.sh sign
```

What the script does:

1. Resolves `RS_SIGN_IDENTITY` (or the first `Developer ID Application` identity).
2. Runs `codesign --force --deep --options runtime --timestamp \
     --entitlements Entitlements/RunSpecimen.developer-id.entitlements \
     --sign "$IDENTITY" build/RunSpecimen.app`.
3. Verifies with `codesign --verify --deep --strict` and prints
   `codesign -dv --verbose=2` (confirm **Runtime=Hardened** / flags include runtime).

Entitlements stay sandbox-aligned with MAS (see `APP_STORE.md`). Do **not** add
Hardened Runtime *exception* entitlements (`allow-unsigned-executable-memory`,
`disable-library-validation`, etc.) unless an embedded helper forces them — document
any exception in `APP_STORE.md` first.

### 3. Notarize the `.app`

```bash
cd apps/macos
set -a && source Config/signing.env && set +a
./Scripts/sign_and_notarize.sh notarize
```

Submits a zip of the app via `xcrun notarytool submit … --wait`, using either:

- `RS_NOTARY_KEY` / `RS_NOTARY_KEY_ID` / `RS_NOTARY_ISSUER` (API key — preferred), or
- `RS_NOTARY_APPLE_ID` / `RS_NOTARY_PASSWORD` / `RS_NOTARY_TEAM_ID` (app-specific password).

On success, Apple stores a notarization ticket for the binary’s CDHash.

### 4. Staple the `.app`

```bash
cd apps/macos
./Scripts/sign_and_notarize.sh staple
```

Stapling embeds the ticket so Gatekeeper works offline.

### 5. Zip (optional) and/or DMG

Zip (existing path):

```bash
cd apps/macos
./Scripts/sign_and_notarize.sh package
```

Drag-to-Applications `.dmg` (signed, notarized, stapled; writes `build/SHA256SUMS`):

One-time: store a notarytool keychain profile (interactive; do not put secrets on argv):

```bash
xcrun notarytool store-credentials
```

Then set `RS_NOTARY_PROFILE` in `Config/signing.env` to that profile name
(example value shape only: `runspecimen-notary`). Optionally set
`RS_SIGN_IDENTITY` to the exact Developer ID string from
`security find-identity -v -p codesigning` so the resolver does not pick
Apple Distribution when both certs are present.

```bash
cd apps/macos
set -a && source Config/signing.env && set +a
./Scripts/make_dmg.sh release
spctl -a -t open --context context:primary-signature -vv build/RunSpecimen.dmg
xcrun stapler validate build/RunSpecimen.dmg
cat build/SHA256SUMS
```

`make_dmg.sh release` fails closed on ad-hoc or unsigned input. It builds the
image with `hdiutil` only (volume name + `/Applications` symlink), signs the
`.dmg` with the resolved Developer ID Application identity, notarizes via
`notarytool --keychain-profile "$RS_NOTARY_PROFILE"`, staples, and verifies.

CI uses smoke mode only (ad-hoc, no notarization):

```bash
cd apps/macos
./Scripts/make_dmg.sh smoke /path/to/RunSpecimen.app
```

One-shot app path (sign → notarize → staple → zip), then DMG:

```bash
cd apps/macos
set -a && source Config/signing.env && set +a
./Scripts/sign_and_notarize.sh all
./Scripts/make_dmg.sh release
```

## Exact ship sequence (Xcode Archive UI)

1. Open the package in Xcode (`xed Package.swift` or generate an Xcode project).
2. Select the RunSpecimen scheme → **Product → Archive**.
3. Organizer → select archive → **Distribute App** → **Developer ID** → Upload / Export.
4. Ensure the archive uses `Entitlements/RunSpecimen.developer-id.entitlements` and
   Hardened Runtime is enabled on the target.
5. After Apple finishes notarization (Organizer or email), staple if you exported a
   local copy:

```bash
xcrun stapler staple /path/to/RunSpecimen.app
```

6. Zip and/or DMG from the stapled app:

```bash
ditto -c -k --keepParent RunSpecimen.app RunSpecimen-macos.zip
cd /path/to/apps/macos
export RS_APP_PATH=/path/to/RunSpecimen.app
set -a
source Config/signing.env
set +a
./Scripts/make_dmg.sh release
```

## Verification (operator)

```bash
spctl --assess --type execute -vv build/RunSpecimen.app
codesign --verify --deep --strict --verbose=2 build/RunSpecimen.app
xcrun stapler validate build/RunSpecimen.app
spctl -a -t open --context context:primary-signature -vv build/RunSpecimen.dmg
xcrun stapler validate build/RunSpecimen.dmg
cat build/SHA256SUMS
```

Expect `spctl` to report accepted / source = Notarized Developer ID (wording varies by OS).

## What this repo does *not* store

- Private keys, `.p8` files, app-specific passwords, or provisioning profiles
- A checked-in `Config/signing.env` (only `signing.env.example`)
- Hard-coded Developer ID identity strings inside Scripts (resolved from
  `RS_SIGN_IDENTITY` / keychain via the `resolve_codesign_identity.sh` pattern)

## Current blocker (typical agent / CI Mac)

If `security find-identity -v -p codesigning` prints `0 valid identities found`, you
cannot complete steps 2–5 here. Local smoke remains:

```bash
cd apps/macos
./Scripts/build_app.sh
open build/RunSpecimen.app
./Scripts/smoke_macos.sh
```

Obtain a Developer ID Application certificate on the release Mac, then re-run
`./Scripts/sign_and_notarize.sh all` and `./Scripts/make_dmg.sh release`.

Short operator checklist (cert → signing.env → notarize → staple → zip/DMG → MAS):
[RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md).

When a helper is staged (`Helpers/payload/runspecimen`), `build_app.sh` copies it into
`Contents/Helpers/`. Sign that child with `Entitlements/RunSpecimen.helper.entitlements`
(same Team ID) before notarizing the whole bundle — see `Scripts/stage_helper.sh`.
Optional freeze: `RS_FREEZE_HELPER=1 ./Scripts/freeze_helper.sh --verify` or
`./Scripts/build_app.sh --frozen-helper`.
