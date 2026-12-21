import Foundation
import XCTest
@testable import AgentX

final class RemoteRouteTests: XCTestCase {
    private let computer = "3a097827-c72d-44bf-8b0a-467c551770fd"

    private func paired() -> DeviceCredential {
        let device = PairedDevice(id: computer, name: "test", urls: [], fingerprint: String(repeating: "9", count: 64))
        return DeviceCredential(device: device, token: String(repeating: "r", count: 43),
                                relayAccess: String(repeating: "T", count: 43))
    }

    private func state() -> Snapshot {
        Snapshot(deviceId: computer, name: "fixture", version: "2.1.3", protocolVersion: 1,
                 updatedAt: 5, harnesses: [], projects: [], tasks: [], usage: [])
    }

    func testOlderKeychainNeverImpliesThirdPartyConsent() async throws {
        let raw = try JSONEncoder().encode(paired())
        var current = try JSONDecoder().decode(DeviceCredential.self, from: raw)
        XCTAssertNil(current.streamEnabled)
        do {
            _ = try await DeviceConnection.external(current) { path in
                XCTAssertTrue(path == .site)
                throw AgentError.network(.relayBlocked)
            }
            XCTFail("A blocked gateway was accepted")
        } catch AgentError.network(.relayBlocked) {}
        current.streamEnabled = true
        current.relayOptOut = true
        do {
            _ = try await DeviceConnection.external(current) { _ in
                XCTFail("A disabled remote must not send a request")
                throw AgentError.offline
            }
            XCTFail("Unexpected external route")
        } catch {}
    }

    func testStreamIsIndependentOfThePrivateSiteAndAcceptsNoSiteCredentials() async throws {
        var current = paired()
        current.relayAccess = nil
        current.streamEnabled = true
        let good = state()
        let result = try await DeviceConnection.external(current) { path in
            XCTAssertTrue(path == .stream)
            return .init(connection: .stream, snapshot: good)
        }
        XCTAssertTrue(result.connection.isStream)
        XCTAssertEqual(result.connection.mode, .relay)
        do {
            _ = try await DeviceConnection.external(current, only: .site) { _ in
                XCTFail("Forced site diagnostics must not use a backup")
                throw AgentError.identity
            }
            XCTFail("No site credential")
        } catch {}
    }

    func testSite403AndTLSErrorBothAllowVerifiedBackupWithoutPairingReset() async throws {
        var current = paired()
        current.streamEnabled = true
        let good = state()
        for issue in [NetworkIssue.relayBlocked, .relayTLS] {
            let result = try await DeviceConnection.external(current, preferStream: false) { path in
                if path == .site { throw AgentError.network(issue) }
                return .init(connection: .stream, snapshot: good)
            }
            XCTAssertTrue(result.connection.isStream)
            XCTAssertEqual(result.snapshot.deviceId, computer)
        }
    }

    func testWrongDeviceOrTransportNeverVerifies() async throws {
        var current = paired()
        current.streamEnabled = true
        let good = state()
        var other = state()
        other.deviceId = UUID().uuidString.lowercased()
        for wrong in [DeviceConnection.Reading(connection: .relay, snapshot: good),
                      DeviceConnection.Reading(connection: .stream, snapshot: other)] {
            do {
                _ = try await DeviceConnection.external(current, only: .stream) { _ in wrong }
                XCTFail("Mismatched remote accepted")
            } catch AgentError.identity {}
        }
        do {
            _ = try await DeviceConnection.external(current) { _ in throw AgentError.rejected(401, "") }
            XCTFail("Revocation ignored")
        } catch AgentError.rejected(401, _) {}
    }

    func testStreamPermissionWithdrawnBeforeSendingCommand() async throws {
        var current = paired()
        current.streamEnabled = false
        do {
            _ = try await DeviceConnection.stream.request("/v1/refresh", for: current, method: "POST")
            XCTFail("Disabled transport used")
        } catch AgentError.message {}
        current.streamEnabled = true
        current.mode = .local
        do {
            _ = try await DeviceConnection.stream.request("/v1/refresh", for: current, method: "POST")
            XCTFail("Direct-only mode ignored")
        } catch AgentError.offline {}
    }
}
