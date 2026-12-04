import XCTest
@testable import RunSpecimenCore

final class CLIVersionGateTests: XCTestCase {
    func testGrokRejectsEarlierPrereleaseKinds() {
        for version in ["0.2.0a99", "0.2.0alpha99", "0.2.0b99", "0.2.0beta99", "0.2.0.dev99", "0.2.0rc15.dev1"] {
            if case .ok = CLIVersionGate.evaluate(versionOutput: version) { XCTFail("must reject \(version)") }
        }
    }

    func testParseFinal() {
        let v = CLIVersionGate.parse(from: "runspecimen 0.2.0")
        XCTAssertEqual(v, CLIVersionGate.ParsedVersion(major: 0, minor: 2, patch: 0, preKind: 1, preNum: 0))
    }

    func testParseRC() {
        let v = CLIVersionGate.parse(from: "runspecimen 0.2.0rc9")
        XCTAssertEqual(v, CLIVersionGate.ParsedVersion(major: 0, minor: 2, patch: 0, preKind: 0, preNum: 9))
    }

    func testParseDashedRC() {
        let v = CLIVersionGate.parse(from: "0.2.0-rc.9")
        XCTAssertEqual(v, CLIVersionGate.ParsedVersion(major: 0, minor: 2, patch: 0, preKind: 0, preNum: 9))
    }

    func testMinimumAccepted() {
        for version in ["0.2.0", "0.2.1"] {
            guard case .ok = CLIVersionGate.evaluate(versionOutput: version) else {
                XCTFail("\(version) should be accepted")
                continue
            }
        }
        for version in ["0.2.0rc9", "0.2.0rc16", "0.2.0rc17", "0.2.0-rc.17"] {
            guard case .tooOld = CLIVersionGate.evaluate(versionOutput: version) else {
                XCTFail("\(version) must not satisfy the 0.2.0 floor")
                continue
            }
        }
    }

    func testFinalNewerThanRC() {
        let rc = CLIVersionGate.parse(from: "0.2.0rc9")!
        let final = CLIVersionGate.parse(from: "0.2.0")!
        XCTAssertLessThan(rc, final)
        switch CLIVersionGate.evaluate(versionOutput: "0.2.0") {
        case .ok: break
        default: XCTFail("0.2.0 final should pass gate")
        }
    }

    func testTooOld() {
        switch CLIVersionGate.evaluate(versionOutput: "runspecimen 0.2.0rc8") {
        case .tooOld(let found, let required, _):
            XCTAssertEqual(found.preNum, 8)
            XCTAssertEqual(required.displayMinimum, "0.2.0")
        default:
            XCTFail("expected tooOld")
        }
        XCTAssertNotNil(CLIVersionGate.failureMessage(for: CLIVersionGate.evaluate(versionOutput: "0.2.0rc8")))
        let masMsg = CLIVersionGate.failureMessage(
            for: CLIVersionGate.evaluate(versionOutput: "0.2.0rc8"),
            channel: .mas
        ) ?? ""
        XCTAssertFalse(masMsg.contains("pip install"))
        XCTAssertTrue(masMsg.contains("bundled"))
    }

    func testPythonHelperUnparseableMessage() {
        let raw = "runspecimen helper: need Python 3.9+ on PATH (bundled package is stdlib-only)."
        let msg = CLIVersionGate.failureMessage(for: .unparseable(raw: raw)) ?? ""
        XCTAssertTrue(msg.lowercased().contains("python"))
        XCTAssertFalse(msg.contains("Could not parse runspecimen version"))
    }

    func testResolutionSourceLabels() {
        XCTAssertFalse(CLIResolutionSource.bundledHelper.label.isEmpty)
        XCTAssertEqual(CLIResolutionSource.bookmark.label, "Saved bookmark")
    }

    func testDistributionChannelParse() {
        XCTAssertEqual(DistributionChannel.parse("mas"), .mas)
        XCTAssertEqual(DistributionChannel.parse("app-store"), .mas)
        XCTAssertEqual(DistributionChannel.parse("developer-id"), .developerID)
        XCTAssertEqual(DistributionChannel.parse(nil), .local)
        XCTAssertEqual(DistributionChannel.parse("local"), .local)
        XCTAssertTrue(DistributionChannel.mas.requiresBundledHelper)
        XCTAssertFalse(DistributionChannel.mas.allowsPATHProbe)
        XCTAssertTrue(DistributionChannel.local.allowsPATHProbe)
    }

    func testVersionProbeRejectsACaptureFailureThatPrintedAVersion() throws {
        let clean = BoundedProcessCapture.Output(
            exitCode: 0,
            stdout: Data("runspecimen 0.2.0rc17\n".utf8),
            stderr: Data(),
            stdoutTruncated: false,
            stderrTruncated: false,
            timedOut: false,
            cancelled: false
        )
        XCTAssertEqual(try CLIVersionGate.acceptedVersion(from: clean), "runspecimen 0.2.0rc17")

        let failed = BoundedProcessCapture.Output(
            exitCode: 0,
            stdout: Data("runspecimen 0.2.0rc17\n".utf8),
            stderr: Data("child said hi".utf8),
            stdoutTruncated: false,
            stderrTruncated: false,
            timedOut: false,
            cancelled: false,
            streamReadError: EIO
        )
        XCTAssertThrowsError(try CLIVersionGate.acceptedVersion(from: failed)) { error in
            let message = (error as? EngineReportError)?.message ?? ""
            XCTAssertTrue(message.contains("could not be read"))
            XCTAssertTrue(message.contains("child said hi"))
            XCTAssertFalse(message == "runspecimen 0.2.0rc17")
        }
    }

    func testSecurityBoundaryInvariants() {
        XCTAssertTrue(SecurityBoundary.assertsInvariants())
        XCTAssertTrue(SecurityBoundary.neverAutoApprove)
        XCTAssertTrue(SecurityBoundary.notConfinedByAppUISandboxAlone.contains(where: {
            $0.localizedCaseInsensitiveContains("payload")
        }))
    }
}
