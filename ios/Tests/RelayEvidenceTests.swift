import Foundation
import XCTest
@testable import AgentX

/// Device status presentation only. No network access or persisted pairing.
final class RelayEvidenceTests: XCTestCase {
    private let now = Date(timeIntervalSince1970: 1_800_000_000)
    private let host = RemoteState(enabled: true, status: "online", streamEnabled: true, streamStatus: "waiting")

    private var passed: RelayCheck {
        RelayCheck(checkedAt: now, success: true, message: "已收到电脑应答")
    }

    private func evidence(
        remote: RemoteState? = nil,
        siteAllowed: Bool = true,
        streamAllowed: Bool = true,
        optedOut: Bool = false,
        online: Bool = true,
        site: RelayCheck? = nil,
        stream: RelayCheck? = nil,
        lastSync: Date? = nil
    ) -> RelayEvidence {
        RelayEvidence(
            remote: remote ?? host, siteAllowed: siteAllowed, streamAllowed: streamAllowed,
            optedOut: optedOut, online: online, checking: false, site: site, stream: stream,
            lastSync: lastSync ?? now
        )
    }

    func testBlockedSiteCannotInvalidateAnAuthenticatedBackup() {
        for issue in [NetworkIssue.relayBlocked, .relayTLS] {
            let blocked = RelayCheck.failure(AgentError.network(issue), at: now.addingTimeInterval(10))
            let result = evidence(site: blocked, stream: passed)
            XCTAssertEqual(result.readiness, .verified)
            XCTAssertTrue(result.verifiedByStream)
            XCTAssertEqual(result.check, passed)
            XCTAssertFalse(result.offerRecovery)
        }
    }

    func testOnlyBackupIsConfiguredAndDedicatedHostIsOffline() {
        var remote = host
        remote.status = "offline"
        XCTAssertEqual(evidence(remote: remote, stream: passed).readiness, .verified)
        remote.enabled = false
        remote.status = "disabled"
        let result = evidence(remote: remote, siteAllowed: false, stream: passed)
        XCTAssertEqual(result.readiness, .verified)
        XCTAssertFalse(result.offerRecovery)
        let awaitingConsent = evidence(remote: remote, siteAllowed: false, streamAllowed: false, online: false)
        XCTAssertEqual(awaitingConsent.readiness, .needsPhone)
        XCTAssertFalse(awaitingConsent.offerRecovery)
    }

    func testComputerHeartbeatIsNotAnEncryptedResponse() {
        for state in ["waiting", "online"] {
            var remote = host
            remote.streamStatus = state
            XCTAssertEqual(evidence(remote: remote, siteAllowed: false).readiness, .untested)
            let stopped = evidence(remote: remote, streamAllowed: false, stream: passed)
            XCTAssertFalse(stopped.verifiedByStream)
            XCTAssertNil(stopped.check)
            XCTAssertEqual(stopped.readiness, .untested)
        }
    }

    func testNewerComputerStateAndPhoneOptOutSupersedeOldVerification() {
        for state in ["disabled", "offline"] {
            var remote = host
            remote.streamStatus = state
            remote.streamEnabled = state != "disabled"
            let result = evidence(remote: remote, stream: passed, lastSync: now.addingTimeInterval(20))
            XCTAssertFalse(result.verifiedByStream)
            XCTAssertNotEqual(result.readiness, .verified)
        }
        let disabled = evidence(optedOut: true, site: passed, stream: passed)
        XCTAssertEqual(disabled.readiness, .disabled)
        XCTAssertNil(disabled.check)
        XCTAssertFalse(disabled.offerRecovery)
    }

    func testFailedBackupDoesNotHideAWorkingDedicatedRoute() {
        let failed = RelayCheck.failure(AgentError.network(.streamTimeout), at: now.addingTimeInterval(20))
        let result = evidence(site: passed, stream: failed)
        XCTAssertEqual(result.readiness, .verified)
        XCTAssertFalse(result.verifiedByStream)
        XCTAssertEqual(result.check, passed)
    }

    func testOnlyAnAccessProblemSuggestsRescanning() {
        for issue in [NetworkIssue.relayBlocked, .relayTLS, .relayTimeout] {
            let failure = RelayCheck.failure(AgentError.network(issue), at: now)
            for allowed in [true, false] {
                let result = evidence(siteAllowed: allowed, streamAllowed: false, site: failure)
                XCTAssertFalse(result.offerRecovery)
                XCTAssertEqual(result.readiness, .failed)
            }
        }
        let missing = RelayCheck.failure(AgentError.relayAuthorization, at: now)
        XCTAssertTrue(evidence(streamAllowed: false, site: missing).offerRecovery)
        XCTAssertFalse(evidence(site: missing, stream: passed).offerRecovery)
    }

    func testCachedCheckCannotClaimCurrentConnectivity() {
        let result = evidence(online: false, stream: passed)
        XCTAssertEqual(result.readiness, .disconnected)
        XCTAssertEqual(result.check?.checkedAt, now)
        XCTAssertFalse(result.offerRecovery)
    }

    func testRetryWindowDoesNotClaimSuccessOrSuggestRepairing() {
        var result = evidence(online: false, stream: passed)
        result.reconnecting = true
        XCTAssertEqual(result.readiness, .reconnecting)
        XCTAssertFalse(result.offerRecovery)
        result.reconnecting = false
        XCTAssertEqual(result.readiness, .disconnected)
    }
}
