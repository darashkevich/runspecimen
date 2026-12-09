# Release candidate checklist

Prepared engine identity is **`0.2.0`**. This tree's engine is **`0.2.0`** (published 2026-12-07). Tag **`v0.2.0`** is pushed on `daf0fa3`. Approved Mac App Store **historical 0.1.4 (9)** is `Removed from App Store` (EU trader status missing) and freezes rc14. The current local successor label is **0.2.0 (17)** and is not an upload. Earlier local labels **historical 0.1.5 (10)**, **(11)**, and **(12)** are not this candidate. Mac app sandbox versus payload: [apps/macos/docs/SECURITY_BOUNDARY.md](../apps/macos/docs/SECURITY_BOUNDARY.md). There is no `docs/SECURITY_BOUNDARY.md` at the repository root. Signal-cleanup advisory: [GHSA-8357-m9wf-gjh9](https://github.com/darashkevich/runspecimen/security/advisories/GHSA-8357-m9wf-gjh9).

- [x] One non-blocking workspace lease covers each lifecycle mutation.
- [x] Approval requires a real stdin and stdout TTY.
- [x] Contract, source, executable, identity, and expiry are rechecked at launch.
- [x] Asserted outputs are never overwritten.
- [x] Timeout kills the launched process group and cannot be certified.
- [x] Postflight and live receipt verification are mandatory for successors.
- [x] Lease status cannot display a stale holder as active.
- [x] Python package metadata, license, changelog, security policy, and threat model exist.
- [x] Codex and Cursor adapters preserve the CLI enforcement boundary.
- [x] Abandoned runs are permanently terminal and cannot be reused.
- [x] Recovery status checks active leases before allowing abandonment.
- [x] Key storage is hardened against symlink escapes and race conditions.
- [x] Receipt authentication requires full evidence verification before signing.
- [x] Configured interpreters are the exact launch vector (fail closed).
- [x] Environment secrets are never persisted (only domain-separated hashes).
- [x] Candidate-receipt substitution attack prevented (certificate must match canonical).
- [x] No validate=False bypass in receipt signing APIs.
- [x] ldd never invoked on untrusted workspace/configured binaries.
- [x] All symlinked control-plane directories rejected (save, load, list-keys).
- [x] sign and verify-signature CLI commands import and execute correctly.
- [x] Full release gate passes on every supported Python version in CI
  (matrix: Linux 3.9-3.14, macOS 3.11/3.14).
- [x] Wheel is built and smoke-tested from a clean target directory.
- [x] Release smoke includes keygen/list-keys success and sign/verify-signature error handling.
- [x] Plugin and skill validators pass.
- [x] Tag `v0.2.0-rc.17` on the published RC cut is published. GitHub Release
  `v0.2.0-rc.17` and PyPI `0.2.0rc17` are identical bytes (checksum-only, not
  attested). Do not publish or move draft `v0.2.0-rc.11`; do not move
  `v0.2.0-rc.12` through `v0.2.0-rc.16`.
  - Release URL: https://github.com/darashkevich/runspecimen/releases/tag/v0.2.0-rc.17

Stable `0.2.0` is published (GitHub Release `v0.2.0` = PyPI `0.2.0`, checksum-only);
`0.2.0rc17` was the last pre-release. A green suite or CI run is not the
publish gate. The product site (`darashkevich/darashkevich.com`
`sites/runspecimen/`) and the Homebrew tap were updated on 2026-12-07; the
in-tree Homebrew formula pins the published `0.2.0` sdist after the
post-publish checksum bump.

Run `python3 scripts/release_check.py` before tagging. A stable release does
not change the explicit limitations in the threat model.


## Stable 0.2.0 gate

**Status: published 2026-12-07** (tag `v0.2.0`, GitHub Release, PyPI, Homebrew tap, site). Historical gate text follows. This tree is **`0.2.0`**. Do not tag,
promote, or publish until CI is green on the cut commit and the honesty
constraints below remain true. This PR does not tag or publish.

### Honesty constraints (must stay true on the cut commit)

- [x] Default `isolation.backend` remains **`none`** (unconfined). Docs must not
      imply confinement by default.
- [x] Opt-in `sandbox-exec` / `bwrap` / container / microVM adapters are **not**
      an OS sandbox; threat model and README Limitations language must match
      receipts (`residual` / claim text).
- [x] No telemetry / phone-home; TTY `APPROVE` remains the only approval path
      (plugins cannot manufacture approval).

### Already landed (do not re-litigate)

- [x] Linux `bwrap` confinement regression (#19) and follow-on real-spawn coverage
      when CI installs bubblewrap.
- [x] Reproducible wheel/sdist bytes across release builds (#20).
- [x] Publish path downloads GitHub Release assets for PyPI (identical bytes;
      checksum-only until SLSA is intentionally designed).
- [x] Integration surface from #114: container isolation, Eval Integrity,
      reproduction receipts, tripwire, human presence, MCP pinning, PQ hybrid
      (classical verify of hybrid refused), attest / audit-pack.

### Still required before tagging `v0.2.0`

- [x] Version / classifier bump from `0.2.0rc17` → `0.2.0` (package, plugins,
      docs identity pins) on a dedicated PR.
- [x] CI green on the exact cut commit (Linux 3.9–3.14, macOS 3.11/3.14, macos-app) — `daf0fa3`.
- [x] Copy audit: USER_GUIDE, THREAT_MODEL, FAQ, SUBMISSION, site pins — no
      “unreleased” language for shipped isolation; no overclaim of sandboxing.
- [x] `python3 scripts/release_check.py` passes on the cut commit (`daf0fa3`, macOS, CPython 3.9.6: 1407 tests, 42 skipped, 0 failed; 2026-12-07).

### Publish order (only after the gate above is honestly checked)

1. Merge the version bump PR with green CI.
2. Tag `v0.2.0` and publish the GitHub Release (do not move `v0.2.0-rc.*` tags).
3. PyPI via existing OIDC workflow (identical Release bytes).
4. Homebrew tap formula bump for the new sdist (record real PyPI digest; do not
   invent checksums in this prep PR).
5. Update site / RELEASE_IDENTITY live-channel pins.

**Out of scope for the stable engine cut:** ASC / Mac App Store / TestFlight /
marketplace acceptance.
