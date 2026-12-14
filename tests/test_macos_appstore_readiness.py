"""Mac App Store preparation locks for the 0.2.0 (17) / engine 0.2.0 cut."""
from pathlib import Path
import plistlib
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
MACOS = ROOT / "apps/macos"


class MacosAppStoreReadinessTests(unittest.TestCase):
    def test_submission_doc_lists_human_only_steps(self) -> None:
        text = (ROOT / "docs/MACOS_APPSTORE_SUBMISSION.md").read_text(encoding="utf-8")
        self.assertIn("0.2.0 (17)", text)
        self.assertIn("0.2.0", text)
        self.assertIn("Never pass `-allowProvisioningUpdates`", text)
        self.assertIn("Export compliance", text)
        self.assertIn("Privacy nutrition labels", text)
        self.assertIn("Screenshots", text)
        self.assertIn("EU trader status", text)
        self.assertIn("archive_unsigned_release.sh", text)
        self.assertIn("**STALE**", text)
        self.assertIn("0.1.3 (4)", text)
        self.assertIn("0.2.0rc10", text)
        self.assertIn("01-main.png", text)
        self.assertIn("02-doctor.png", text)
        self.assertIn("03-approve.png", text)
        self.assertIn("04-dashboard.png", text)
        self.assertIn("05-settings.png", text)
        self.assertIn("screenshots/archive/04-about-privacy-links-1280x800.png", text)
        self.assertNotIn("listing is now live", text)
        self.assertNotIn("apps/macos/asc-kit/screenshots/04-about-privacy-links-1280x800.png", text)

    def test_store_listing_is_removed_not_live(self) -> None:
        submission = (ROOT / "docs/SUBMISSION.md").read_text(encoding="utf-8")
        kit = (MACOS / "asc-kit/README.md").read_text(encoding="utf-8")
        checklist = (ROOT / "docs/MACOS_APPSTORE_SUBMISSION.md").read_text(encoding="utf-8")
        for text in (submission, kit, checklist):
            self.assertIn("Removed from App Store", text)
            self.assertNotIn("listing is now live", text)
        self.assertNotIn("READY_FOR_SALE", submission)
        self.assertIn("mas-python312", submission)
        self.assertNotIn("freeze312", submission)
        self.assertIn("DiskSpace", submission)

    def test_submission_archives_via_archive_mas_and_refuses_existing_prefix(self) -> None:
        submission = (ROOT / "docs/SUBMISSION.md").read_text(encoding="utf-8")
        checklist = (ROOT / "docs/MACOS_APPSTORE_SUBMISSION.md").read_text(encoding="utf-8")
        builder = (MACOS / "Scripts/build_mas_python.sh").read_text(encoding="utf-8")
        working = submission.split("## 3b. Mac App Store")[1].split("## 4. Website")[0]
        self.assertIn("./Scripts/archive_mas.sh", working)
        self.assertIn("Do not run a bare `xcodebuild archive`", working)
        self.assertEqual(
            [line.strip() for line in working.splitlines() if line.strip().startswith("xcodebuild archive")],
            [],
        )
        self.assertIn("Never pass `-allowProvisioningUpdates`", working)
        self.assertIn("**Never use `-allowProvisioningUpdates`.**", working)
        self.assertIn("refuses an existing prefix", working)
        self.assertIn("Reuse a finished prefix", working)
        self.assertIn('if [[ ! -x "$PREFIX/bin/python3.12" ]]; then', working)
        self.assertIn("bash apps/macos/Scripts/build_mas_python.sh", working)
        self.assertIn("./Scripts/archive_mas.sh", checklist)
        self.assertIn("refuses an existing prefix", checklist)
        self.assertIn('[[ ! -e "$PREFIX" ]]', checklist)
        self.assertIn("Do not change that safety check", checklist)
        self.assertIn('[[ ! -e "$PREFIX" ]]', builder)
        self.assertIn("Refusing existing prefix", builder)
        self.assertNotIn("-allowProvisioningUpdates", builder)

    def test_unsigned_archive_script_is_ad_hoc_only(self) -> None:
        script = MACOS / "Scripts/archive_unsigned_release.sh"
        text = script.read_text(encoding="utf-8")
        self.assertTrue(script.is_file())
        self.assertIn("CODE_SIGN_IDENTITY=-", text)
        self.assertIn("AD_HOC_CODE_SIGNING_ALLOWED=YES", text)
        self.assertIn("allowProvisioningUpdates is forbidden", text)
        xcodebuild = text[text.index("xcodebuild") :]
        self.assertNotIn("allowProvisioningUpdates", xcodebuild)
        smoke = (MACOS / "Scripts/smoke_macos.sh").read_text(encoding="utf-8")
        self.assertIn("archive_unsigned_release.sh", smoke)

    def test_mas_entitlements_and_privacy_surface(self) -> None:
        mas = plistlib.loads((MACOS / "Entitlements/RunSpecimen.mas.entitlements").read_bytes())
        helper = plistlib.loads((MACOS / "Entitlements/RunSpecimen.helper.entitlements").read_bytes())
        privacy = plistlib.loads((MACOS / "Resources/PrivacyInfo.xcprivacy").read_bytes())
        info_mas = plistlib.loads((MACOS / "Config/Info-mas.plist").read_bytes())
        info_local = plistlib.loads((MACOS / "Resources/Info.plist").read_bytes())
        self.assertTrue(mas["com.apple.security.app-sandbox"])
        self.assertNotIn("com.apple.security.network.server", mas)
        self.assertTrue(helper["com.apple.security.app-sandbox"])
        self.assertTrue(helper["com.apple.security.inherit"])
        self.assertFalse(privacy["NSPrivacyTracking"])
        self.assertEqual(privacy["NSPrivacyCollectedDataTypes"], [])
        self.assertFalse(info_mas["ITSAppUsesNonExemptEncryption"])
        self.assertFalse(info_local["ITSAppUsesNonExemptEncryption"])
        self.assertEqual(info_mas["CFBundleShortVersionString"], "0.2.0")
        self.assertEqual(str(info_mas["CFBundleVersion"]), "17")
        project = (MACOS / "project.yml").read_text(encoding="utf-8")
        self.assertIn("ENABLE_HARDENED_RUNTIME: YES", project)
        self.assertIn('CFBundleShortVersionString: "0.2.0"', project)
        self.assertIn('CFBundleVersion: "17"', project)

    def test_asc_metadata_is_current(self) -> None:
        metadata = (MACOS / "asc-kit/metadata.md").read_text(encoding="utf-8")
        self.assertIn("| Short version | 0.2.0 |", metadata)
        self.assertIn("| Build | 17 |", metadata)
        self.assertIn("| Bundled engine | 0.2.0 source", metadata)
        self.assertIn("## What's New (0.2.0)", metadata)
        self.assertIn("GHSA-8357-m9wf-gjh9", metadata)
        self.assertIn("https://runspecimen.darashkevich.com/support/", metadata)
        self.assertIn("https://runspecimen.darashkevich.com/privacy/", metadata)
        self.assertFalse((MACOS / "fastlane").exists())
        self.assertFalse((ROOT / "fastlane").exists())

    def test_asc_metadata_lists_required_reason_apis_and_honest_export(self) -> None:
        metadata = (MACOS / "asc-kit/metadata.md").read_text(encoding="utf-8")
        info_mas = plistlib.loads((MACOS / "Config/Info-mas.plist").read_bytes())
        checklist = (ROOT / "docs/MACOS_APPSTORE_SUBMISSION.md").read_text(encoding="utf-8")
        self.assertIn("UserDefaults `CA92.1`", metadata)
        self.assertIn("SystemBootTime `35F9.1`", metadata)
        self.assertIn("FileTimestamp `C617.1` and `3B52.1`", metadata)
        self.assertIn("HMAC-SHA256", metadata)
        self.assertIn("authentication and integrity", metadata)
        self.assertIn("Category 5 Part 2", metadata)
        self.assertIn("Yahor must make the final App Store Connect answer", metadata)
        self.assertIn("`ITSAppUsesNonExemptEncryption` stays **false**", metadata)
        self.assertFalse(info_mas["ITSAppUsesNonExemptEncryption"])
        self.assertIn("CA92.1", checklist)
        self.assertIn("35F9.1", checklist)
        self.assertIn("C617.1", checklist)
        self.assertIn("3B52.1", checklist)
        self.assertIn("Yahor must make the final", checklist)
        self.assertIn("`ITSAppUsesNonExemptEncryption` stays `false`", checklist)

    def test_screenshot_doc_links_resolve(self) -> None:
        current = ("01-main.png", "02-doctor.png", "03-approve.png", "04-dashboard.png", "05-settings.png")
        shots = MACOS / "asc-kit/screenshots"
        for name in current:
            self.assertTrue((shots / name).is_file(), name)
        app_store = (MACOS / "APP_STORE.md").read_text(encoding="utf-8")
        for name in current:
            self.assertIn(f"asc-kit/screenshots/{name}", app_store)
        self.assertNotIn("asc-kit/screenshots/01-main-console-1280x800.png", app_store)
        self.assertIn("asc-kit/screenshots/archive/", app_store)
        docs = (
            MACOS / "APP_STORE.md",
            ROOT / "docs/MACOS_APPSTORE_SUBMISSION.md",
            shots / "README.md",
            shots / "archive/2026-11-02-local-channel/README.md",
        )
        for path in docs:
            text = path.read_text(encoding="utf-8")
            for target in re.findall(r"\[[^\]]*\]\(([^)]+)\)", text):
                if target.startswith(("http://", "https://", "mailto:")):
                    continue
                dest = (path.parent / target.split("#", 1)[0]).resolve()
                self.assertTrue(dest.exists(), f"{path.name}: {target} -> {dest}")
        evidence = shots / "archive/mas-build-evidence-2026-11-02"
        for name in ("mas-build.log", "final-dimensions.txt", "prepare.swift"):
            leaked = (evidence / name).read_text(encoding="utf-8")
            self.assertNotIn("/Users/yahor/", leaked, name)
            self.assertIn("~/runspecimen/", leaked, name)
        local_readme = (shots / "archive/2026-11-02-local-channel/README.md").read_text(encoding="utf-8")
        self.assertIn("/tmp demo paths", local_readme)
        self.assertIn("PNGs were not edited", local_readme)

from tests.platform_markers import posix_only_module
posix_only_module('macOS')
