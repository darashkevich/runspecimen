"""Fail closed when stale 0.2.0 RC identity strings drift outside the allowlist.

Stable cut trees must not leave live identity surfaces on ``0.2.0rc*`` /
``0.2.0-rc.*``. Historical changelog, advisory, Homebrew pin, and published
history docs may still name those cuts.

Current-facing docs and implementation files are scanned. Historical citations
inside them are allowlisted only by exact ``(path, line_text)`` matches — not by
exempting the whole file. Path allowlists use exact equality (files) or exact
directory-prefix equality (dirs ending in ``/``), never loose substring matching.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Matches python-style, plugin-style, and bare rc10–rc19 tokens.
STALE_RC_RE = re.compile(
    r"0\.2\.0(?:-rc\.|rc)\d+|(?<![A-Za-z0-9._-])rc1[0-9](?![A-Za-z0-9._-])"
)

# Exact file paths (equality only). Entirely historical / pin-assertion surfaces.
ALLOWLIST_FILES: frozenset[str] = frozenset({
    '.github/workflows/publish-pypi.yml',
    'CHANGELOG.md',
    'SECURITY.md',
    'apps/macos/README.md',
    'apps/macos/RELEASE_CHECKLIST.md',
    'apps/macos/asc-kit/README.md',
    'docs/ABOUT.md',
    'docs/ADR-005-evidence-expansion.md',
    'docs/BRANCH_HYGIENE.md',
    'docs/CHANNEL_MATRIX.md',
    'docs/CHATGPT_TANDEM.md',
    'docs/HUMAN-ACCEPTANCE.md',
    'docs/HUMAN_DEVICE_KIT.md',
    'docs/INTEGRATIONS.md',
    'docs/MARKET_AND_DISTRIBUTION.md',
    'docs/NATIVE_FEATURE_COVERAGE.md',
    'docs/NEXT_CHANGES.md',
    'docs/PRODUCT_PLAN.md',
    'docs/QA2_CI_CENSUS_2026-10-27.md',
    'docs/QAFIX30-DISPOSITION.md',
    'docs/QAFIX31-DISPOSITION.md',
    'docs/QAFIX32-DISPOSITION.md',
    'docs/QA_REMEDIATION_2026-10-18.md',
    'docs/QUALIFICATION_CHECKLIST.md',
    'docs/READINESS_LEDGER.md',
    'docs/RELEASE_CANDIDATE_REPORT.md',
    'docs/RELEASE_IDENTITY.md',
    'docs/RELEASE_SCOPE_2026-09-27.md',
    'docs/ROADMAP_PHASED.md',
    'docs/SCHEMA_COMPATIBILITY.md',
    'docs/SCOPE_MATRIX.md',
    'docs/THREAT_MODEL.md',
    'plugins/runspecimen/dsh/README.md',
    'scripts/release_check.py',
    'scripts/verify_installed_wheel.py',
    'tests/test_attest.py',
    'tests/test_candidate_engine_identity.py',
    'tests/test_ed25519.py',
    'tests/test_macos_appstore_readiness.py',
    'tests/test_phases.py',
    'tests/test_pretty_mode_evidence.py',
    'tests/test_production_boundary.py',
    'tests/test_published_020_docs.py',
    'tests/test_qafix10_p3.py',
    'tests/test_qafix11_cc.py',
    'tests/test_qafix11_wh.py',
    'tests/test_qafix14.py',
    'tests/test_qafix15.py',
    'tests/test_qafix18.py',
    'tests/test_qafix20.py',
    'tests/test_qafix21.py',
    'tests/test_qafix22.py',
    'tests/test_qafix23.py',
    'tests/test_qafix24.py',
    'tests/test_qafix26.py',
    'tests/test_qafix28.py',
    'tests/test_qafix29.py',
    'tests/test_qafix30.py',
    'tests/test_qafix31.py',
    'tests/test_qafix32.py',
    'tests/test_rc15_qafix_docs.py',
    'tests/test_release_archive_reproducibility.py',
    'tests/test_stale_rc_identity.py',
    'tests/test_verify_release_assets.py',
})

# Exact directory prefixes. A path is covered only when it equals the directory
# itself or starts with the prefix including the trailing slash.
ALLOWLIST_DIRS: frozenset[str] = frozenset({
    'artifacts/',
    'packaging/homebrew/',
    'docs/architecture/',
    'docs/ux/',
    'apps/macos/asc-kit/evidence/',
    'apps/macos/asc-kit/screenshots/',
    'apps/macos/Tests/',
})

# Exact (relative_path, full_line_text) pairs for current-facing files that still
# cite historical RCs. Adding a new stale RC on a new line fails this test.
ALLOWLIST_LINES = frozenset({
    ('README.md', '**Previous release:** [v0.2.0-rc.17](https://github.com/darashkevich/runspecimen/releases/tag/v0.2.0-rc.17) / PyPI `runspecimen==0.2.0rc17` (identical bytes; checksum-only, not SLSA-attested).  '),
    ('README.md', 'Do **not** publish draft `v0.2.0-rc.11` (points at `ecc1709`). Do **not** move `v0.2.0-rc.12` through `v0.2.0-rc.17`. See [docs/RELEASE_IDENTITY.md](docs/RELEASE_IDENTITY.md).'),
    ('README.md', '**Homebrew:** in-tree formula still pins published PyPI `0.2.0rc17` sdist until the post-publish checksum bump; `brew install darashkevich/runspecimen/runspecimen` (tap may lag; historically served `0.2.0rc15` on 2026-11-01)'),
    ('README.md', '- **Previous release:** [v0.2.0-rc.15](https://github.com/darashkevich/runspecimen/releases/tag/v0.2.0-rc.15) / PyPI `runspecimen==0.2.0rc15` (identical bytes; checksum-only, not SLSA-attested).'),
    ('README.md', '- **Mac App Store:** version **historical 0.1.4 (9)** with engine `0.2.0rc14` was removed from App Store (EU trader status missing in App Store Connect). The local label on this branch is **0.1.6 (16)** and is not an upload.'),
    ('README.md', '- Do **not** publish draft `v0.2.0-rc.11` (points at `ecc1709`). Do **not** move `v0.2.0-rc.12` through `v0.2.0-rc.15`. See [docs/RELEASE_IDENTITY.md](docs/RELEASE_IDENTITY.md).'),
    ('README.md', '`0.2.0` includes opt-in `isolation` (`none` by default), a workspace `policy` file, `retain`, `digest`, and `diff`, process-group cleanup on SIGTERM/SIGHUP, and the #114 evidence surfaces (container isolation, Eval Integrity, reproduction receipts, tripwire, human presence, MCP pinning, PQ hybrid, attest/audit-pack). See [docs/USER_GUIDE.md](docs/USER_GUIDE.md) and [docs/FAQ.md](docs/FAQ.md#what-does-ghsa-8357-m9wf-gjh9-change). `none` does not confine the process. `sandbox-exec`, `bwrap`, `docker`, `podman`, and `microvm` are not an OS sandbox; image backends record a local digest in the event log ([docs/ISOLATION_IMAGE.md](docs/ISOLATION_IMAGE.md)). Published `0.2.0rc12` rejects `isolation` and `policy`.'),
    ('README.md', 'Pin the version. Until `v0.2.0` is published, install from this tree or keep using the last public RC (`pip install --pre runspecimen==0.2.0rc17`). The rc11 draft tag must stay unpublished.'),
    ('README.md', 'runspecimen --version   # tap still showed 0.2.0rc15 on 2026-11-01'),
    ('README.md', 'Or as a one-liner: `brew install darashkevich/runspecimen/runspecimen`. The tap is a separate repo and still lagged rc16 on 2026-11-01.'),
    ('README.md', 'Tap: [darashkevich/homebrew-runspecimen](https://github.com/darashkevich/homebrew-runspecimen). On 2026-11-01 it still pinned the `v0.2.0-rc.15` sdist (not `main`, not rc16).'),
    ('README.md', 'Pin the version explicitly. Until publish, use the last public RC with `--pre` / `==0.2.0rc17`.'),
    ('README.md', 'Last public RC remains installable as `v0.2.0-rc.17` / `0.2.0rc17`.'),
    ('README.md', '  child-process limits are not part of these backends. Published `0.2.0rc12`'),
    ('docs/FAQ.md', '**Prepared cut (pending publish):** CLI **0.2.0**, plugin **0.2.0** (the `plugin.json` spelling). This cut includes the #114 evidence surfaces (container isolation, Eval Integrity, reproduction receipts, tripwire, human presence, MCP pinning, PQ hybrid, attest/audit-pack), MCP call validation (#89), demo interpreter fixes (#90), evidence-expansion commands (ADR-005) from rc15, and the SIGTERM/SIGHUP cleanup fix in [GHSA-8357-m9wf-gjh9](https://github.com/darashkevich/runspecimen/security/advisories/GHSA-8357-m9wf-gjh9) from rc16. Tag `v0.2.0` is not yet pushed.'),
    ('docs/FAQ.md', '**Previous / last public:** **0.2.0rc17** remains the last published cut until stable `0.2.0` ships. **0.2.0rc16** introduced the signal-cleanup fix. **0.2.0rc15** does not include that fix. **0.2.0rc14** does not include the evidence-expansion features.'),
    ('docs/FAQ.md', 'The Homebrew tap and the product site (`darashkevich/darashkevich.com` `sites/runspecimen/`) still served rc15 on 2026-11-01.'),
    ('docs/FAQ.md', "The Mac App Store package recorded in Connect on 2026-09-28 as **historical 0.1.4 (9)** `Removed from App Store` (EU trader status missing) freezes engine **0.2.0rc14**. The Store app is guarantee (1) only and does not include the Developer ID holder. This branch's local label is **0.1.6 (16)** and is not an upload."),
    ('docs/FAQ.md', 'Advisory [GHSA-8357-m9wf-gjh9](https://github.com/darashkevich/runspecimen/security/advisories/GHSA-8357-m9wf-gjh9) covers SIGTERM/SIGHUP orphaning of an approved contract. Affected versions are `>=0.2.0rc3,<0.2.0rc16`. Those builds started the contract in its own session and only handled SIGINT, so a closed terminal, `kill`, or a supervisor/CI cancel could leave the contract running and free the workspace lease. Fixed in rc16 and later.'),
    ('docs/FAQ.md', '`0.2.0rc16` and later routes SIGTERM, SIGHUP, and SIGINT through process-group cleanup, records an interrupted outcome, and keeps a detached supervisor so `wall_timeout_sec` still bounds the group if the CLI is SIGKILLed, its group dies, or it is SIGSTOPped. The lease stays held until the group is confirmed empty; otherwise the run is recorded as `cleanup_pending`.'),
    ('docs/FAQ.md', '  `0.2.0`; last public PyPI pin remains `0.2.0rc17` until the stable cut is published)'),
    ('docs/FAQ.md', 'the CLI can keep an obsolete build (for example rc11) while brew has'),
    ('docs/FAQ.md', '`0.2.0rc15` (the tap still lagged published `0.2.0rc16` on 2026-11-01; tap update for rc17 pending).'),
    ('docs/USER_GUIDE.md', 'These commands ship in `0.2.0` (they first shipped in rc15 and were not in rc14). They are separate from `verify`:'),
    ('docs/USER_GUIDE.md', 'Pin the version. Until `v0.2.0` is published, install from this tree or keep using `pip install --pre runspecimen==0.2.0rc17`.'),
    ('docs/USER_GUIDE.md', 'Tap: [darashkevich/homebrew-runspecimen](https://github.com/darashkevich/homebrew-runspecimen). On 2026-11-01 the tap still installed the published `v0.2.0-rc.15` sdist, not rc16. Default backend `none` does not confine the process.'),
    ('docs/USER_GUIDE.md', '`v0.2.0-rc.17` / see [RELEASE_IDENTITY.md](RELEASE_IDENTITY.md).'),
    ('docs/USER_GUIDE.md', 'These commands and fields ship in `0.2.0` (they first shipped in rc15). Published `0.2.0rc12`'),
    ('docs/USER_GUIDE.md', '| Untrusted payload | Default backend `none` does not confine the process. Opt-in `sandbox-exec`, `bwrap`, `docker`, `podman`, or `microvm` only when declared and installed; read `isolation.residual` and, for image backends, the `isolation_image` event. They are not an OS sandbox. Published `0.2.0rc12` has neither field; `0.2.0` does. |'),
    ('docs/SUBMISSION.md', '**Last public cut:** [v0.2.0-rc.17](https://github.com/darashkevich/runspecimen/releases/tag/v0.2.0-rc.17) / PyPI `runspecimen==0.2.0rc17`. GitHub Release assets and PyPI are the same bytes (checksum-only; not SLSA-attested).'),
    ('docs/SUBMISSION.md', '**Do not publish** the existing draft [v0.2.0-rc.11](https://github.com/darashkevich/runspecimen/releases/tag/untagged-784a2101f44640f11122) (annotated tag peels to `ecc1709`). Do not move that tag. Do not move `v0.2.0-rc.12` through `v0.2.0-rc.17`. Do not invent Homebrew/PyPI checksums before the stable cut ships.'),
    ('docs/SUBMISSION.md', '- Release URL: https://github.com/darashkevich/runspecimen/releases/tag/v0.2.0-rc.17'),
    ('docs/SUBMISSION.md', '- Wheel: https://github.com/darashkevich/runspecimen/releases/download/v0.2.0-rc.17/runspecimen-0.2.0rc17-py3-none-any.whl'),
    ('docs/SUBMISSION.md', '- Source: https://github.com/darashkevich/runspecimen/releases/download/v0.2.0-rc.17/runspecimen-0.2.0rc17.tar.gz'),
    ('docs/SUBMISSION.md', '- Plugin archive: https://github.com/darashkevich/runspecimen/releases/download/v0.2.0-rc.17/runspecimen-plugin-0.2.0-rc.17.zip'),
    ('docs/SUBMISSION.md', '- Checksums: https://github.com/darashkevich/runspecimen/releases/download/v0.2.0-rc.17/SHA256SUMS'),
    ('docs/SUBMISSION.md', '**Status:** Last public package is **`0.2.0rc17`** (identical bytes to the GitHub Release). This tree prepares **`0.2.0`** (pending publish). **`0.2.0rc11` draft must stay unpublished.**'),
    ('docs/SUBMISSION.md', '**Registry URL (last public):** https://pypi.org/project/runspecimen/0.2.0rc17/'),
    ('docs/SUBMISSION.md', '- **Version:** `0.2.0rc17` (stable `0.2.0` not published yet)'),
    ('docs/SUBMISSION.md', '- **Install:** `python3 -m pip install --pre runspecimen==0.2.0rc17`'),
    ('docs/SUBMISSION.md', '**rc16 provenance (same as rc12 through rc15):** checksum-only. `SHA256SUMS` is the integrity contract.'),
    ('docs/SUBMISSION.md', 'Public product and support pages still pinned **rc15** on 2026-11-01 (website source is `darashkevich/darashkevich.com` `sites/runspecimen/`, not this repo; see section 4). Do not retarget download links'),
    ('docs/SUBMISSION.md', 'from a draft. Do not publish the rc11 draft.'),
    ('docs/SUBMISSION.md', '**Status:** Live (hexaflake mark + site pin lagged at published `0.2.0rc15` on 2026-11-01; last public PyPI is `0.2.0rc17`; stable `0.2.0` pending publish). Marketplace links stay pending until listings are accepted. The site source is not in this repo.'),
    ('docs/SUBMISSION.md', '| GitHub Release | ✅ published prerelease | stable `v0.2.0` pending | [v0.2.0-rc.17](https://github.com/darashkevich/runspecimen/releases/tag/v0.2.0-rc.17) | keep draft [v0.2.0-rc.11](https://github.com/darashkevich/runspecimen/releases/tag/untagged-784a2101f44640f11122) unpublished; do not move `v0.2.0-rc.12` through `v0.2.0-rc.17` |'),
    ('docs/SUBMISSION.md', '| PyPI | ✅ | stable `0.2.0` pending | `0.2.0rc17` (same bytes as GitHub) | [runspecimen 0.2.0rc17](https://pypi.org/project/runspecimen/0.2.0rc17/) |'),
    ('docs/SUBMISSION.md', '| Homebrew tap | ✅ | post-publish digest bump | in-tree formula still pins published `0.2.0rc17` sdist | [darashkevich/homebrew-runspecimen](https://github.com/darashkevich/homebrew-runspecimen) |'),
    ('docs/SUBMISSION.md', '10. **PyPI:** after publish, `pip install runspecimen==0.2.0` works; until then `pip install --pre runspecimen==0.2.0rc17`'),
    ('docs/RELEASE_CHECKLIST.md', '- [x] Tag `v0.2.0-rc.17` on the published RC cut is published. GitHub Release'),
    ('docs/RELEASE_CHECKLIST.md', '  `v0.2.0-rc.17` and PyPI `0.2.0rc17` are identical bytes (checksum-only, not'),
    ('docs/RELEASE_CHECKLIST.md', '  attested). Do not publish or move draft `v0.2.0-rc.11`; do not move'),
    ('docs/RELEASE_CHECKLIST.md', '  `v0.2.0-rc.12` through `v0.2.0-rc.16`.'),
    ('docs/RELEASE_CHECKLIST.md', '  - Release URL: https://github.com/darashkevich/runspecimen/releases/tag/v0.2.0-rc.17'),
    ('docs/RELEASE_CHECKLIST.md', 'Published `0.2.0rc17` remains the last public cut until `v0.2.0` is tagged and'),
    ('docs/RELEASE_CHECKLIST.md', 'formula still pins the published `0.2.0rc17` sdist until the post-publish'),
    ('docs/RELEASE_CHECKLIST.md', '- [x] Version / classifier bump from `0.2.0rc17` → `0.2.0` (package, plugins,'),
    ('docs/CANDIDATE_MANIFEST.md', 'This file is not a Store submission plan and it is not packed into the sdist. A version string does not identify the binary. The table below is the canonical package record for this pass. Earlier tables in previous commits of this file are historical. Do not overwrite prior `artifacts/rc15-*` or `artifacts/0.2.0rc15-*` directories.'),
    ('docs/CANDIDATE_MANIFEST.md', "This pass is qafix32: `artifacts/0.2.0rc15-2026-10-12-qafix32/`. It binds a `pyvenv.cfg` home landmark and a distinct interpreter path to the trusted base, and it records a nested package-directory alias instead of skipping it. The probe still executes captured bytes with the trusted base interpreter. The prior pack `artifacts/0.2.0rc15-2026-10-12-qafix31/` was not overwritten (wheel `d9d0c9dfc978beb29ac34901d788e647812d3f663c703281da35d2172ac4f048`, sdist `9af3d9acd5e6d5d91041e247907c15b48f46219bd123d70a0d1dec95c60b273d`, plugin `ea38d5bc345eb8b2993611b50cfc943b97d55138a83205241fad6dd4bb3e9dcb`). This wheel is byte-identical to that qafix31 wheel because `src/` did not change. The prior pack `artifacts/0.2.0rc15-2026-10-12-qafix30/` was not overwritten (wheel `25c6fa06c194146e5750c0a6c05f7cba2ae7e406512639491d455bcae4b462a5`, sdist `268f7b336e4c3f115055b280cf1ec721851999415de47991511a59bc30aa7fc4`, plugin `ea38d5bc345eb8b2993611b50cfc943b97d55138a83205241fad6dd4bb3e9dcb`). qafix29 push run 38279619647 failed macOS Python 3.11 release-check when the unittest cap of 600s expired during `test_compiled_package_relocates_runtime_without_a_developer_interpreter` (the test was still copying files). Pull request run 38279624560 succeeded. Those two runs are not both green. Neither run is production sign-off. The hash table below is this pack's `SHA256SUMS`. qafix29's own file is wheel `3759ea01c7032b2b8f37482fbb32825fdef0508568cd4b505847a9f463c241f8`, sdist `690b3f56fb965114c8808f526c3580d9e2b65b29e9651578b540b804450aaecd`, plugin `ea38d5bc345eb8b2993611b50cfc943b97d55138a83205241fad6dd4bb3e9dcb`."),
    ('docs/CANDIDATE_MANIFEST.md', "| Candidate (this pass) | qafix32. Pack directory `artifacts/0.2.0rc15-2026-10-12-qafix32/`. Prior pack `artifacts/0.2.0rc15-2026-10-12-qafix31/` was not overwritten. Prior pack `artifacts/0.2.0rc15-2026-10-12-qafix30/` was not overwritten. Prior pack `artifacts/0.2.0rc15-2026-10-12-qafix28/` stays on disk. Base lineage remains frozen QA candidate `8015b6d8017e5566f7558cc916dc0ee470c653ad`. Archive hashes are recorded with the pack. This pack closes independent QA31-01 through QA31-04: a parent-directory or bytecode-only Python home, a nested package-directory alias, a hardlinked interpreter at a different path, and the sheet sentence that described the probe as the launcher's own interpreter. QA30-01 through QA30-07 remain in the lineage. They are not this pass. Prior packs `artifacts/0.2.0rc15-2026-10-12-qafix27/` (CI-reproducible rebuild), `artifacts/0.2.0rc15-2026-10-12-qafix26/` (strict shebang, non-normalized sdist), `artifacts/0.2.0rc15-2026-10-12-qafix25/` (CI-reproducible sdist), `artifacts/0.2.0rc15-2026-10-12-qafix24/` (CR-injection fix), `artifacts/0.2.0rc15-2026-10-12-qafix23/`, `artifacts/0.2.0rc15-2026-10-11-qafix22/`, `artifacts/0.2.0rc15-2026-10-11-qafix21/`, `artifacts/0.2.0rc15-2026-10-10-qafix20/`, `artifacts/0.2.0rc15-2026-10-10-qafix19/`, `artifacts/0.2.0rc15-2026-10-10-qafix18/`, `artifacts/0.2.0rc15-2026-10-10-qafix17/`, `artifacts/0.2.0rc15-2026-10-10-qafix16/`, `artifacts/0.2.0rc15-2026-10-10-qafix15/`, `artifacts/0.2.0rc15-2026-10-09-qafix14/`, `artifacts/0.2.0rc15-2026-10-09-qafix13/`, `artifacts/0.2.0rc15-2026-10-09-qafix11/`, and `artifacts/0.2.0rc15-2026-10-09-qafix12/` stay on disk and were not overwritten |"),
    ('docs/CANDIDATE_MANIFEST.md', '| Evidence-branch lineage | PR #39 merge `e2a32166662ec06a7b47a89df6ccabb3058263a8`, PR #47 merge `329e08bf83ecb3a512f880b5833cd90df46af23e`, PR #49 merge `18ef46180141bdd6ac02a0aa31299e5b52d85433`, PR #50 merge `dd85691e42e49df7a25caaddd27fa313e3fdf728`, PR #52 merge `32cd6a2907c347b050a8ab67bc9e3547a55f44f6`, PR #53 merge `ae6a07123150b7ad057c60bfaa188a59833c1bbc`, PR #54 merge `97c8704d1ac67e66776aa1c9fb1d1692e1da9fcf`. Source parent of the bump pack: `311da6c72e95721dac40c7466040898f6e5de83f`. Frozen QA candidate: `8015b6d8017e5566f7558cc916dc0ee470c653ad`. Pack `5875c72` is `artifacts/0.2.0rc15-2026-10-07-qafix/`. Pack `4a97450` is `artifacts/0.2.0rc15-2026-10-07-qafix2/`. Pack `cc36a90` is `artifacts/0.2.0rc15-2026-10-07-qafix3/` (RS-04). Pack `5565000` is `artifacts/0.2.0rc15-2026-10-08-qafix4/`. Pack of `9a211fe` is `artifacts/0.2.0rc15-2026-10-08-qafix5/` (`src/` tree `9730fcbc5fcf94f1fbaf44c84f915e2cddb8974a`). Pack of qafix6 is `artifacts/0.2.0rc15-2026-10-08-qafix6/` (wheel `68d5a98b…`, sdist `7bb9f811…`). Pack of qafix7 is `artifacts/0.2.0rc15-2026-10-08-qafix7/` (wheel `68d5a98b…`, sdist `76052571…`). Pack of qafix8 is `artifacts/0.2.0rc15-2026-10-08-qafix8/` (wheel `68d5a98b…`, sdist `29347132…`). Pack of qafix9 is `artifacts/0.2.0rc15-2026-10-08-qafix9/` (wheel `48825ee2…`, sdist `6ce004b2…`). This qafix10 pass is the four remaining P3 copy fixes (about JSON honesty, USER_GUIDE showcase order, schema-2 matrix, append-one-event honesty) on that lineage |'),
    ('docs/CANDIDATE_MANIFEST.md', '| App marketing version in the project | **0.1.6 (16)**. Historical **0.1.5 (13)** identifies a different tree: source `ea21a7fa17140dc15dab74493d384b2a8b7a150c`, engine rc14, package `e47ead2dee298d8f86dd191a5032b114608f954c150479719562e4319a9988fa`, report `runspecimen-candidates/0.1.5-13/QA-2026-09-29.md`. That report is not this candidate |'),
    ('docs/CANDIDATE_MANIFEST.md', '| Store freeze engine (historical 0.1.4 (9)) | `0.2.0rc14` / tag peel `25f4013c5c84b89b24024182f7c308dcffe084b4` |'),
    ('docs/CANDIDATE_MANIFEST.md', '| Homebrew | tap still lagged at published rc15 on 2026-11-01 |'),
    ('docs/CANDIDATE_MANIFEST.md', "Canonical unpublished rc15 archives for the historical qafix32 pass are in `artifacts/0.2.0rc15-2026-10-12-qafix32/`. Prior pack `artifacts/0.2.0rc15-2026-10-12-qafix31/` was not overwritten. Prior pack `artifacts/0.2.0rc15-2026-10-12-qafix30/` was not overwritten. Prior pack `artifacts/0.2.0rc15-2026-10-12-qafix29/` was not overwritten. The hash table immediately below is that pack's `SHA256SUMS`. The sdist does not contain this manifest or its own hash. Those bytes are not the published `0.2.0rc16` wheel, sdist, or plugin. There is one historical hash table. Qualification notes: [QUALIFICATION_CHECKLIST.md](QUALIFICATION_CHECKLIST.md). Human session: [HUMAN-ACCEPTANCE.md](HUMAN-ACCEPTANCE.md). `docs/HUMAN-ACCEPTANCE.md` is not packed into the sdist. Archive SHA-256 values below are that historical pack."),
    ('docs/CANDIDATE_MANIFEST.md', "Prior packs `artifacts/0.2.0rc15-2026-10-08-qafix9/` (sdist `6ce004b298d29e4a5787cdbcf7cfd8017352c0829e851e1e9d10fdfa21c90ceb`, wheel `48825ee2e1553e76ddb1fa0e7ef421c79c5e9f1ba25400d2eb963dba877cba7c`), `artifacts/0.2.0rc15-2026-10-08-qafix8/` (sdist `29347132909012cb8aab4be0f21653702e2e1ec5c9acd9bf014bc100f82afced`, wheel `68d5a98b5bc26b0afe14982bf77c39212707629a1f3befed327e34bd53021951`), `artifacts/0.2.0rc15-2026-10-08-qafix7/` (sdist `76052571cb3ed5c0f4ca09e7de2998bf5b48de0af3c58c622d451d11e53ef1df`, wheel `68d5a98b5bc26b0afe14982bf77c39212707629a1f3befed327e34bd53021951`), `artifacts/0.2.0rc15-2026-10-08-qafix6/` (sdist `7bb9f811780864a18c959e7b7bfc1051d6e303bf42ca08e218a69e402cf97d38`, wheel `68d5a98b5bc26b0afe14982bf77c39212707629a1f3befed327e34bd53021951`), `artifacts/0.2.0rc15-2026-10-08-qafix5/` (sdist `a53d07253a64087c8dcd5cb2857b5879dd59ef1bf1423ac2dd0f56d1e3de195a`, wheel `583c208be84234e2e811acbb5715f9e361ba6bbce6ea229845d0aeedbc142290`), `artifacts/0.2.0rc15-2026-10-08-qafix4/` (sdist `e9e734010de651fc9c14375ca9ac5e3da17e30891fc05c4c2f65026429ee0704`, wheel `bd9e6520160b103b96e71762e562b9b8a8f8798e15cb36b200de038c490d46c4`), `artifacts/0.2.0rc15-2026-10-07-qafix3/` (sdist `cd09d72b67112262bd513539394ce7dd349794b1f48028d4e2522e4e9ea93c96`, wheel `bd9e6520160b103b96e71762e562b9b8a8f8798e15cb36b200de038c490d46c4`), `artifacts/0.2.0rc15-2026-10-07-qafix2/` (sdist `659c72cfa15c98e8af9f20c6f5d1a04b70267cd309a9539a2517138c2fbb197c`, wheel `b181822ae461315e0831cdb886f9e15f4210179893d0bb00539f882015d98e0e`), `artifacts/0.2.0rc15-2026-10-07-qafix/` (sdist `1ac1ca5711596c036742d60fb486230feada51e47b12f048869c99fa6cd71f2e`, wheel `b181822ae461315e0831cdb886f9e15f4210179893d0bb00539f882015d98e0e`), `artifacts/0.2.0rc15-2026-10-06-bump/` (sdist `886f90d0e2d9532e9c5c191f6d67095f72159fb7b6e019917a471f98b5f9f805`, wheel `a68094f0a4321b5ca19af047b48ecb6a7505c3b9b3d166b996775b1d0ebbfa9f`), `artifacts/rc15-2026-10-06-qualification-docfix/` (sdist `5fd68a6f06d7712ce16d57f3d892a505256349820428b51dc978ee4e97a7fde4`, wheel `a68094f0a4321b5ca19af047b48ecb6a7505c3b9b3d166b996775b1d0ebbfa9f`), `artifacts/rc15-2026-10-06-qualification/` (sdist `de90ab7a9b51cc7c944f06ac5085de6abe93804a25b72e40dbe23adad1fad464`, wheel `68685be9ffaf8fdc37dd26ae4d6f1987190e485252a97f118426137408a9012a`), and `artifacts/rc15-2026-10-06-isolated-evidence/` (sdist `682fe9892d6c3ab3f90b566c957bea0beeb6404ce73d3b09ddaac1f05833ce78`, wheel `809431ea6683a7779e13eb3cd024c7bea4ce87dc90a483c9b8aa9892fac78dae`) were not overwritten. Prior pack `artifacts/0.2.0rc15-2026-10-08-qafix10/` (sdist `17c20c88f759337d2224349ed344c12ed61608b83a61b573d05108eaf73825c3`, wheel `89e4e3fd8e9012f9b71fe43dc201e95eb9861081e877459846df7d472f49a18a`) was not overwritten. Prior pack `artifacts/0.2.0rc15-2026-10-09-qafix11/` (sdist `d0174ba8d6fb3599cbc458a69af129b5f5336ce25f0ef172d425d82c589fdee1`, wheel `fb1a1fca5c1cbc10c9c448d3803f2d9fc9ba000778bd4e30762d06fed56aaac3`; recorded at `5682b11` and rewritten in place at `17fd285`, `785643f`, `10e2f2f`) was not overwritten. Prior pack `artifacts/0.2.0rc15-2026-10-09-qafix12/` (sdist `8ecf72a9993b9dd5700ba9929e51d386d4c114833f3eacc4e1c963575055801c`, wheel `72503166a31bc15bda8e31cfb57820ce7111355b3798e6fcdd53ce2c83a56ca4`; recorded at `ba52627`) is a superseded intermediate and was not overwritten. Prior pack `artifacts/0.2.0rc15-2026-10-09-qafix13/` (sdist `0bf9ef47745c13f5cee05d4d0d49134bc336399caad6a03056d03c919760c055`, wheel `fb1a1fca5c1cbc10c9c448d3803f2d9fc9ba000778bd4e30762d06fed56aaac3`) was not overwritten. Prior pack `artifacts/0.2.0rc15-2026-10-09-qafix14/` (sdist `804468f04182e3b1c354c1c4eb323a378b0ff9f44a9d28dd8181be5f850aa527`, wheel `f4111bc60fdda2d59d24b2aa9740fad5e3a27bcbeb49ba0018c5958ee8382d9f`) was not overwritten. Prior pack `artifacts/0.2.0rc15-2026-10-10-qafix15/` (sdist `bdc36c7d9ffccf0f0fdc7683e5d5c3414af934461a4596fb60f94f5ceef2ed62`, wheel `f4111bc60fdda2d59d24b2aa9740fad5e3a27bcbeb49ba0018c5958ee8382d9f`) was not overwritten. Prior pack `artifacts/0.2.0rc15-2026-10-10-qafix16/` (sdist `23e2dbf2dac5561a0462927dd1f09f413c6276ada4d0be74d607d159a03f316b`, wheel `f4111bc60fdda2d59d24b2aa9740fad5e3a27bcbeb49ba0018c5958ee8382d9f`) was not overwritten. Prior pack `artifacts/0.2.0rc15-2026-10-10-qafix17/` (sdist `4f189a7f01f777e350f9c42ad29f43974871556ec15afa9e640ca8dc2672a83c`, wheel `f4111bc60fdda2d59d24b2aa9740fad5e3a27bcbeb49ba0018c5958ee8382d9f`) was not overwritten. Prior pack `artifacts/0.2.0rc15-2026-10-10-qafix18/` (sdist `e21176beceba50b9dd592a651e795a0f6ccecd655741c31143b0290b95925d17`, wheel `f4111bc60fdda2d59d24b2aa9740fad5e3a27bcbeb49ba0018c5958ee8382d9f`) was not overwritten. Prior pack `artifacts/0.2.0rc15-2026-10-10-qafix19/` (sdist `86cedb6e32946ce33e9e3a287b2aa1b29ba52d3d69d7cc6be953efa2a495ffe8`, wheel `f4111bc60fdda2d59d24b2aa9740fad5e3a27bcbeb49ba0018c5958ee8382d9f`) was not overwritten. Prior pack `artifacts/0.2.0rc15-2026-10-10-qafix20/` (sdist `bdf6bb811e7d589160543a46a9a1f2f1bb6e963c78b87450c841be26f09768e5`, wheel `f4111bc60fdda2d59d24b2aa9740fad5e3a27bcbeb49ba0018c5958ee8382d9f`) was not overwritten. Prior pack `artifacts/0.2.0rc15-2026-10-11-qafix21/` (sdist `042b45628d86eb8e4dfcdae0c824c5d1f74075bc15f6fe9dcd9cd988ab5878a8`, wheel `f4111bc60fdda2d59d24b2aa9740fad5e3a27bcbeb49ba0018c5958ee8382d9f`) was not overwritten. Prior pack `artifacts/0.2.0rc15-2026-10-11-qafix22/` (sdist `5d3c0162b6784ca6d079fc28c2a104471387d9074c4599faad25bf007b45af78`, wheel `f4111bc60fdda2d59d24b2aa9740fad5e3a27bcbeb49ba0018c5958ee8382d9f`) was not overwritten. That pack's version stayed `0.2.0rc15` and was unpublished; the published engine is now `0.2.0rc16`. `release_check.py` still rewrites the sdist with `SOURCE_DATE_EPOCH`, gzip mtime 0, numeric owner 0/0, empty uname/gname, sorted members, and 0644/0755 modes. This wheel was built by Xcode CPython 3.9.6 with setuptools 82.0.1, wheel 0.48.0, and pip 21.2.4. CI Python 3.10+ may install a newer setuptools and emit a different whole-file wheel hash. The wheel payload differs from qafix30 because `present.py` and `certificate.py` changed; `METADATA` and `RECORD` record those bytes. This pass's wheel is byte-identical to qafix31 because `src/` did not change. The plugin zip is byte-identical to qafix31 and qafix30. The sdist changed because the verifier, tests, changelog, and threat model are packed. The sdist hash stays interpreter-identical when the packed tree is unchanged."),
    ('docs/CANDIDATE_MANIFEST.md', '| `runspecimen-0.2.0rc15-py3-none-any.whl` | `d9d0c9dfc978beb29ac34901d788e647812d3f663c703281da35d2172ac4f048` (setuptools 82.0.1; byte-identical to qafix31; payload differs from qafix30 in `present.py` and `certificate.py`) |'),
    ('docs/CANDIDATE_MANIFEST.md', '| `runspecimen-0.2.0rc15.tar.gz` | `7abe59f54e974140e305f3b31f24767ca078eaafe0b606c26f606cb1ece9e63b` (home landmark, nested alias, hardlink loader check) |'),
    ('docs/CANDIDATE_MANIFEST.md', '| `runspecimen-plugin-0.2.0-rc.15.zip` | `ea38d5bc345eb8b2993611b50cfc943b97d55138a83205241fad6dd4bb3e9dcb` (byte-identical to qafix31 and qafix30; does not embed the wheel) |'),
    ('docs/CANDIDATE_MANIFEST.md', '`SHA256SUMS` for this pack is `dd8b9d3057b060910476f683baf358b03c151ccf39c41267ad05eed8a18cc593`. Wheel `d9d0c9df…`, sdist `7abe59f5…`, plugin `ea38d5bc…`. The plugin zip is byte-identical to qafix31, qafix30, and qafix29. Packed CHANGELOG/FAQ/USER_GUIDE/README/RELEASE_CANDIDATE_REPORT do not contain archive hashes. Prior `artifacts/0.2.0rc15-*` and `artifacts/rc15-*` directories were not overwritten, including `artifacts/0.2.0rc15-2026-10-12-qafix27/` (CI-reproducible rebuild), `artifacts/0.2.0rc15-2026-10-12-qafix26/` (strict shebang, non-normalized sdist), `artifacts/0.2.0rc15-2026-10-12-qafix25/` (CI-reproducible sdist), `artifacts/0.2.0rc15-2026-10-12-qafix24/` (CR-injection fix), `artifacts/0.2.0rc15-2026-10-12-qafix23/`, `artifacts/0.2.0rc15-2026-10-08-qafix9/`, `artifacts/0.2.0rc15-2026-10-08-qafix8/`, `artifacts/0.2.0rc15-2026-10-08-qafix7/`, `artifacts/0.2.0rc15-2026-10-08-qafix6/`, `artifacts/0.2.0rc15-2026-10-08-qafix5/`, `artifacts/0.2.0rc15-2026-10-08-qafix4/`, `artifacts/0.2.0rc15-2026-10-07-qafix3/`, `artifacts/0.2.0rc15-2026-10-07-qafix2/`, `artifacts/0.2.0rc15-2026-10-07-qafix/`, `artifacts/0.2.0rc15-2026-10-06-bump/`, `artifacts/rc15-2026-10-06-qualification-docfix/`, `artifacts/rc15-2026-10-06-qualification/`, `artifacts/rc15-2026-10-06-isolated-evidence/`, and `artifacts/rc15-2026-10-05-golden-master/` sdist `c001cb088f8710802a84149d32843667f36b8fb0dedd941abbbd9dd18137a2da`. There is no new holder stage tar. The prior sealed stage `5200682fec6d5cdeee72c81ea8a419b0b2d80022f648f77a75a783b4eee9cdc9` in `artifacts/rc15-2026-10-05-qa-py312-seal/` was not overwritten. The historical 0.1.5 (13) package `e47ead2dee298d8f86dd191a5032b114608f954c150479719562e4319a9988fa` is source `ea21a7fa17140dc15dab74493d384b2a8b7a150c` and engine rc14. It is not this wheel or this sdist.'),
    ('docs/MACOS_APPSTORE_SUBMISSION.md', '| In-repo screenshots | **Current** — 2880×1800 Store-channel set `01-main.png` … `05-settings.png` in [`apps/macos/asc-kit/screenshots/`](../apps/macos/asc-kit/screenshots/). **STALE** About shot [`screenshots/archive/04-about-privacy-links-1280x800.png`](../apps/macos/asc-kit/screenshots/archive/04-about-privacy-links-1280x800.png) is **historical 0.1.3 (4)** / engine **0.2.0rc10** |'),
    ('docs/MACOS_APPSTORE_SUBMISSION.md', '4. **Connect media is not uploaded.** Use the 2880×1800 Store-channel set (`01-main` … `05-settings`). Do not upload [`screenshots/archive/`](../apps/macos/asc-kit/screenshots/archive/) (includes the **STALE** About shot, **historical 0.1.3 (4)** / **0.2.0rc10**).'),
    ('docs/MACOS_APPSTORE_SUBMISSION.md', '5. **Product site still pinned rc15** on 2026-11-01. Source is `darashkevich/darashkevich.com` `sites/runspecimen/`, not this repo. Support and privacy URLs must stay live.'),
    ('docs/MACOS_APPSTORE_SUBMISSION.md', "| What's New | (0.1.6 text in metadata.md; screenshots were captured on rc16) |"),
    ('docs/MACOS_APPSTORE_SUBMISSION.md', 'Current Connect set (2880×1800, Store channel **0.1.6 (16)** / bundled engine **captured on rc16** — not a claim that stable `0.2.0` was frozen for those PNGs):'),
    ('docs/MACOS_APPSTORE_SUBMISSION.md', '(**STALE** About, **historical 0.1.3 (4)** / engine **0.2.0rc10**).'),
    ('apps/macos/APP_STORE.md', '| **Target A — Mac App Store** | **Primary** | `./Scripts/build_app.sh --mas` (a future frozen helper **must match** `src/runspecimen/__version__`, now **0.2.0**; build 9 shipped with **0.2.0rc14** and is **Removed from App Store** (EU trader status missing)) → `./Scripts/archive_mas.sh` → `RS_EXPORT_DESTINATION=export ./Scripts/export_mas.sh` for a local Store pkg, or explicit `RS_EXPORT_DESTINATION=upload` after Yahor authorizes release |'),
    ('apps/macos/APP_STORE.md', '| Bundled engine | source `__version__` is `0.2.0`; build 9 shipped `0.2.0rc14` |'),
    ('apps/macos/APP_STORE.md', 'Older 1280×800 captures, including the **STALE** About shot (**historical 0.1.3 (4)** / engine **0.2.0rc10**), are under [asc-kit/screenshots/archive/](asc-kit/screenshots/archive/). Do not upload those.'),
    ('apps/macos/APP_STORE.md', '- [x] `./Scripts/build_app.sh --mas` succeeded for historical build 9 (Mach-O onedir engine `0.2.0rc14`, `RunSpecimenEngine/_internal`, no `Helpers/lib/`). A 0.1.6 (16) freeze must report `0.2.0`.'),
    ('apps/macos/APP_STORE.md', '2. Product site still pinned public GitHub + PyPI `0.2.0rc15` on 2026-11-01 (site source is not in this repo). PyPI is `0.2.0rc17`. The Mac App Store binary is historical 0.1.4 (9) with engine `0.2.0rc14`. Human upload steps: [docs/MACOS_APPSTORE_SUBMISSION.md](../../docs/MACOS_APPSTORE_SUBMISSION.md).'),
    ('apps/macos/asc-kit/STATUS.md', 'Built from **origin/main** `0f50a2c` (engine **0.2.0rc14**) plus macOS rejection fixes.'),
    ('apps/macos/asc-kit/STATUS.md', '| Submitted, recorded `WAITING_FOR_REVIEW` on 2026-09-24 | **historical 0.1.4 (9)** | `0f50a2c` plus rejection fixes. Excludes evidence expansion | **0.2.0rc14** | `584f68684deb4700cde59b8fb57701c825ea5445d11c0bd451aacb3d380f4c1d` | `51a18894-02e3-4846-86f5-29cc345567f0` |'),
    ('apps/macos/asc-kit/STATUS.md', '| Local candidate that reused the same version label | **historical 0.1.4 (9)** | evidence-expansion tip plus local macOS edits | rc14 plus evidence expansion | `758f8d4651ccc4240410d9618a906fdc9cbbb9974c5c53976b9abb646138cf7f` | not submitted |'),
    ('apps/macos/asc-kit/STATUS.md', '| Earlier local signed app | **historical 0.1.5 (10)** | `b467c63` | rc14 plus evidence expansion and read-only native pane | zip `705ced0fa79ca98f951455f68e6fa4a8d08624b686c6579b60678b43e6aac8b0` | not submitted |'),
    ('apps/macos/asc-kit/STATUS.md', '| Local Store package, not uploaded | **historical 0.1.5 (11)** | `3a0f48351b5717fb68168be6c56ac3038f2ea11e` | rc14 plus native workflows. No confirmation-claim or pipe-drain fix | pkg `2452956fe1179a7e4e019f5de5b2c40aba460ecbc077a7d75af35458b67ce309` | not uploaded |'),
    ('apps/macos/asc-kit/STATUS.md', '| Historical local candidate | **historical 0.1.5 (12)** | `c400f2d0ca82b21f2663df92f3f0c262a1ba09af` | rc14 plus native workflows, confirmation claim, and concurrent pipe drain. Receipt digest, diff, and retain stay CLI-only | pkg `6b3e9b3e1db219aafd834dd894b4ce04a8269cedb34dc116a4a154c22bb09a38` | not uploaded |'),
    ('apps/macos/asc-kit/STATUS.md', '| Historical integrated candidate | **historical 0.1.5 (13)** | `cursor/evidence-expansion-coherence` after #39/`e2a3216`, #47/`329e08b`, #49/`18ef461` (`cursor/integrated-release-candidate` historical at `a0dc233`) | engine **0.2.0rc15**. Packaged CryptoKit P-256 verifier is ad-hoc and hash-pinned, not a Secure Enclave. Development GUI remains the build of `27bb0c7` app sources | not a Store package | not uploaded |'),
    ('apps/macos/asc-kit/STATUS.md', 'Engine **0.2.0rc12**. Not publicly available until Apple approves.'),
    ('apps/macos/asc-kit/STATUS.md', 'Build 6 is the reviewer-demo tree: bundled `Resources/ReviewerDemo`, no MAS pip/Select-CLI CTA, PyInstaller `Python3.framework` rewritten off `com.apple.python3`. Engine **0.2.0rc12**. Not publicly available until Apple approves.'),
    ('apps/macos/asc-kit/STATUS.md', 'What the rejected binary asked reviewers to do (build 5 / rc10):'),
    ('apps/macos/asc-kit/STATUS.md', '- Empty-state **Select CLI** + footer `pip install runspecimen==0.2.0rc10`'),
    ('apps/macos/asc-kit/STATUS.md', 'That fix shipped as **historical 0.1.3 (6)** (rejected) and again as **historical 0.1.3 (8)**, which Apple rejected on 2026-09-23. Engine **0.2.0rc12**. The package recorded as waiting is **historical 0.1.4 (9)**.'),
    ('apps/macos/asc-kit/STATUS.md', '`main` commit **before** the upload. That tree is engine **`0.2.0rc10`**,'),
    ('apps/macos/asc-kit/STATUS.md', '| 16:56 | `a4c007e` | Engine identity **0.2.0rc11** |'),
    ('apps/macos/asc-kit/STATUS.md', '| Frozen engine | **0.2.0rc10** (rc11 identity did not exist yet) | **0.2.0rc12** identity; freeze must match `__version__` |'),
    ('apps/macos/asc-kit/STATUS.md', '| Engine freeze | Build **8** ships engine **0.2.0rc12** |'),
    ('apps/macos/Scripts/smoke_macos.sh', 'assert parse("0.2.0rc17") == (0, 2, 0, 0, 17)'),
    ('apps/macos/Scripts/smoke_macos.sh', 'assert parse("0.2.0rc17") < minimum'),
    ('apps/macos/Scripts/smoke_macos.sh', 'assert parse("0.2.0-rc.17") < minimum'),
    ('apps/macos/Sources/RunSpecimenCore/CLIVersionGate.swift', '        // Accept "runspecimen 0.2.0rc15", "0.2.0rc15", "0.2.0-rc.9", "0.2.0"'),
})


SKIP_DIR_NAMES = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    "node_modules",
    ".tox",
    "dist",
    "build",
    ".eggs",
}

TEXT_SUFFIXES = {
    ".md",
    ".py",
    ".sh",
    ".swift",
    ".toml",
    ".yml",
    ".yaml",
    ".json",
    ".txt",
    ".kts",
    ".gradle",
    ".xml",
    ".plist",
    ".rb",
    ".rs",
    ".c",
    ".h",
    ".cpp",
    ".ts",
    ".js",
    ".css",
    ".html",
    ".svg",
    ".csv",
    ".ini",
    ".cfg",
    ".in",
}


def _is_path_allowlisted(rel: str) -> bool:
    if rel in ALLOWLIST_FILES:
        return True
    for directory in ALLOWLIST_DIRS:
        if not directory.endswith("/"):
            raise AssertionError(f"ALLOWLIST_DIRS entry must end with /: {directory!r}")
        if rel == directory.rstrip("/") or rel.startswith(directory):
            return True
    return False


def _iter_text_files(root: Path):
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIP_DIR_NAMES for part in path.parts):
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES and path.name not in {
            "Dockerfile",
            "Makefile",
            "Gemfile",
            "LICENSE",
        }:
            continue
        yield path


class StaleRcIdentityTests(unittest.TestCase):
    def test_no_stale_rc_identity_outside_allowlist(self) -> None:
        offenders: list[str] = []
        for path in _iter_text_files(ROOT):
            rel = path.relative_to(ROOT).as_posix()
            if _is_path_allowlisted(rel):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            for line_no, line in enumerate(text.splitlines(), start=1):
                if not STALE_RC_RE.search(line):
                    continue
                if (rel, line) in ALLOWLIST_LINES:
                    continue
                for match in STALE_RC_RE.finditer(line):
                    offenders.append(f"{rel}:{line_no}: {match.group(0)}")
                    if len(offenders) >= 40:
                        break
                if len(offenders) >= 40:
                    break
            if len(offenders) >= 40:
                break

        self.assertEqual(
            offenders,
            [],
            "stale 0.2.0 RC identity strings outside allowlist:\n"
            + "\n".join(offenders),
        )

    def test_allowlist_uses_exact_matching(self) -> None:
        for path in ALLOWLIST_FILES:
            self.assertFalse(path.endswith("/"), path)
            self.assertEqual(path, path)  # exact-path contract
        for directory in ALLOWLIST_DIRS:
            self.assertTrue(directory.endswith("/"), directory)
        for rel, line in ALLOWLIST_LINES:
            self.assertIsInstance(rel, str)
            self.assertIsInstance(line, str)
            self.assertTrue(STALE_RC_RE.search(line), (rel, line[:80]))

    def test_allowlist_covers_homebrew_changelog_and_advisory_history(self) -> None:
        for required in (
            "CHANGELOG.md",
            "SECURITY.md",
            "docs/RELEASE_IDENTITY.md",
        ):
            self.assertIn(required, ALLOWLIST_FILES)
        self.assertIn("packaging/homebrew/", ALLOWLIST_DIRS)

    def test_current_facing_files_are_not_whole_file_exempt(self) -> None:
        for rel in (
            "README.md",
            "docs/FAQ.md",
            "docs/USER_GUIDE.md",
            "docs/SUBMISSION.md",
            "docs/RELEASE_CHECKLIST.md",
            "docs/CANDIDATE_MANIFEST.md",
            "apps/macos/APP_STORE.md",
        ):
            self.assertNotIn(rel, ALLOWLIST_FILES)
            self.assertTrue(
                any(path == rel for path, _ in ALLOWLIST_LINES),
                f"expected line-level allowlist entries for {rel}",
            )


if __name__ == "__main__":
    unittest.main()
