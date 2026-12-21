import Foundation
import XCTest
@testable import AgentX

/// No Keychain data, real addresses or network services are used by these tests.
final class RoamingRecoveryTests: XCTestCase {
    private let now = Date(timeIntervalSince1970: 1_800_000_000)
    private let host = RemoteState(enabled: true, status: "online", provisioned: true)

    private func entry(access: Bool = true) -> DeviceCredential {
        let device = PairedDevice(id: "550e8400-e29b-41d4-a716-446655440000", name: "PC",
                                  urls: ["https://192.168.2.10:47261"], fingerprint: String(repeating: "a", count: 64))
        return DeviceCredential(device: device, token: String(repeating: "p", count: 43),
                                relayAccess: access ? String(repeating: "r", count: 43) : nil)
    }

    private func snapshot(_ id: String) -> Snapshot {
        Snapshot(deviceId: id, name: "PC", version: "2.1.1", protocolVersion: 1,
                 updatedAt: 1, harnesses: [], projects: [], tasks: [], usage: [])
    }

    func testOldPairingsRepairOnlyWithConsentAndProvisioning() throws {
        let data = try JSONEncoder().encode(entry(access: false))
        var legacy = try JSONDecoder().decode(DeviceCredential.self, from: data)
        XCTAssertNil(legacy.relayOptOut)
        XCTAssertNil(legacy.relayVersion)
        XCTAssertEqual(legacy.maintenance(remote: host, check: nil, now: now), .provision)
        var disabled = RemoteState(enabled: false, status: "disabled", provisioned: true)
        XCTAssertEqual(entry().maintenance(remote: disabled, check: nil, now: now), .provision)
        disabled.autoDisabled = true
        XCTAssertNil(legacy.maintenance(remote: disabled, check: nil, now: now))
        XCTAssertNil(legacy.maintenance(remote: RemoteState(enabled: true, status: "online"), check: nil, now: now))
        legacy.mode = .local
        XCTAssertNil(legacy.maintenance(remote: host, check: nil, now: now))
        legacy.mode = .automatic
        legacy.relayOptOut = true
        XCTAssertNil(legacy.maintenance(remote: host, check: nil, now: now))
    }

    func testMismatchAndAuthorizationRequireRepairButTimeoutDoesNotReplaceSecrets() {
        var current = entry()
        var updated = host
        updated.transportVersion = 2
        XCTAssertEqual(current.maintenance(remote: updated, check: nil, now: now), .provision)
        current.relayVersion = 2
        XCTAssertEqual(current.maintenance(remote: updated, check: nil, now: now), .verify)
        XCTAssertEqual(current.maintenance(remote: host, check: nil, now: now), .provision)
        let revoked = RelayCheck.failure(AgentError.relayAuthorization, at: now)
        XCTAssertEqual(current.maintenance(remote: updated, check: revoked, now: now), .provision)
        let slow = RelayCheck.failure(AgentError.network(.relayTimeout), at: now)
        XCTAssertNil(current.maintenance(remote: updated, check: slow, now: now))
        XCTAssertEqual(current.maintenance(remote: updated, check: slow, now: now.addingTimeInterval(121)), .verify)
        let unsafe = RelayCheck.failure(AgentError.rejected(500, "sensitive body"), at: now)
        XCTAssertFalse(unsafe.message.contains("sensitive"))
    }

    func testCellularAndVPNPreferRelayDespitePreviousWiFiRoute() async throws {
        let current = entry()
        let state = snapshot(current.device.id)
        for network in [DeviceNetwork.cellular, .privateTunnel] {
            let reading = try await DeviceConnection.sync(current, active: .local, network: network) {
                _, route, connected in
                XCTAssertEqual(route, .relay)
                XCTAssertFalse(connected)
                return .init(connection: .relay, snapshot: state)
            }
            XCTAssertEqual(reading.connection.mode, .relay)
        }
    }

    func testNoLANDiscoveryOnUnconfiguredCellularExceptForPrivateVPN() async throws {
        var current = entry(access: false)
        do {
            _ = try await DeviceConnection.sync(current, active: .local, network: .cellular) { _, _, _ in
                XCTFail("An ordinary local address was probed on the carrier network")
                throw AgentError.offline
            }
            XCTFail("A missing relay should trigger recovery guidance")
        } catch {
            XCTAssertTrue(error.localizedDescription.contains("外网码"))
        }
        current.device.urls = ["https://100.64.0.10:47261"]
        let api = try AgentAPI.preferred(current)
        let state = snapshot(current.device.id)
        let reading = try await DeviceConnection.sync(current, active: nil, network: .cellular) { _, route, _ in
            XCTAssertEqual(route, .local)
            return .init(connection: .local(api), snapshot: state)
        }
        XCTAssertEqual(reading.connection.mode, .local)
    }

    func testStandaloneCheckForcesRelayAndRejectsLANOrWrongComputer() async throws {
        var current = entry()
        current.mode = .local
        current.relayVersion = 2
        let api = try AgentAPI.preferred(current)
        let state = snapshot(current.device.id)
        let success = try await DeviceConnection.verifiedRelay(current) { candidate, route, connected in
            XCTAssertEqual(candidate.mode, .relay)
            XCTAssertEqual(candidate.relayVersion, 2)
            XCTAssertEqual(route, .relay)
            XCTAssertFalse(connected)
            return .init(connection: .relay, snapshot: state)
        }
        XCTAssertEqual(success.snapshot.deviceId, current.device.id)
        XCTAssertEqual(current.mode, .local)
        for invalid in [
            DeviceConnection.Reading(connection: .local(api), snapshot: state),
            DeviceConnection.Reading(connection: .relay, snapshot: snapshot("another-device"))
        ] {
            do {
                _ = try await DeviceConnection.verifiedRelay(current) { _, _, _ in invalid }
                XCTFail("Wrong route or wrong computer accepted")
            } catch AgentError.identity {}
        }
    }

    func testRaceRetainsRelayDiagnosticAndHonorsRevocation() async throws {
        for revoked in [false, true] {
            do {
                _ = try await DeviceConnection.firstVerified(preferRelay: false) { route in
                    if route == .relay { throw AgentError.relayAuthorization }
                    if revoked { throw AgentError.rejected(401, "") }
                    throw AgentError.network(.localRoute)
                }
                XCTFail("Both routes failed")
            } catch AgentError.rejected(401, _) {
                XCTAssertTrue(revoked)
            } catch AgentError.relayAuthorization {
                XCTAssertFalse(revoked)
            }
        }
    }

    func testWorkingLANSurvivesRelayFailure() async throws {
        let current = entry()
        let api = try AgentAPI.preferred(current)
        let state = snapshot(current.device.id)
        let valid = try await DeviceConnection.firstVerified(preferRelay: false) { route in
            if route == .relay { throw AgentError.relayAuthorization }
            try await Task.sleep(for: .milliseconds(800))
            return .init(connection: .local(api), snapshot: state)
        }
        XCTAssertEqual(valid.connection.mode, .local)
        XCTAssertTrue(valid.relayIssue?.isRelayAuthorizationError == true)
    }

    func testCancelledReadCannotReturnAnOldPath() async {
        let task = Task {
            try await DeviceConnection.firstVerified(preferRelay: false) { _ in
                try await Task.sleep(for: .seconds(10))
                throw AgentError.offline
            }
        }
        task.cancel()
        do {
            _ = try await task.value
            XCTFail("A cancelled path must not be published")
        } catch is CancellationError {
        } catch {
            XCTFail("Unexpected cancellation error \(error)")
        }
    }

    func testComputerHeartbeatAloneCannotShowVerified() {
        XCTAssertEqual(RelayReadiness.resolve(remote: host, authorized: true, online: true,
                                              checking: false, passed: nil), .untested)
        XCTAssertEqual(RelayReadiness.resolve(remote: host, authorized: true, online: true,
                                              checking: false, passed: true), .verified)
        XCTAssertEqual(RelayReadiness.resolve(remote: host, authorized: true, online: true,
                                              checking: false, passed: false), .failed)
    }
}
