import Foundation
import XCTest
@testable import AgentX

/// No network or Keychain. The retry callback is also the test clock.
final class HeartbeatTests: XCTestCase {
    private actor Log {
        private(set) var calls = 0
        private(set) var delays: [Duration] = []

        func next() -> Int {
            calls += 1
            return calls
        }

        func record(_ delay: Duration) {
            delays.append(delay)
        }
    }

    private func device() -> DeviceCredential {
        let device = PairedDevice(id: UUID().uuidString.lowercased(), name: "PC",
                                  urls: ["https://192.168.1.2"], fingerprint: String(repeating: "a", count: 64))
        return DeviceCredential(device: device, token: String(repeating: "r", count: 43), streamEnabled: true)
    }

    func testRepeatedCellularAndVPNNotificationsKeepReadGeneration() {
        var route = NetworkRoute()
        for path in [DeviceNetwork.local, .cellular, .privateTunnel, .disconnected, .cellular, .cellularDenied] {
            let previous = route.revision
            XCTAssertTrue(route.move(to: path))
            XCTAssertNotEqual(previous, route.revision)
            let current = route.revision
            for _ in 0..<10 {
                XCTAssertFalse(route.move(to: path))
                XCTAssertEqual(route.revision, current)
            }
        }
        XCTAssertTrue(route.move(to: .unknown))
        let background = route.revision
        XCTAssertTrue(route.move(to: .unknown))
        XCTAssertNotEqual(background, route.revision)
    }

    func testCellularStateCanRecoverWithoutAnyLANProbes() async throws {
        let entry = device()
        let snapshot = Snapshot(deviceId: entry.device.id, name: "PC", version: "2.2.1",
                                protocolVersion: 1, updatedAt: 10, harnesses: [], projects: [], tasks: [], usage: [])
        let log = Log()
        let reading = try await DeviceConnection.pollState(
            entry, active: .relay, network: .cellular, preferStream: true,
            reader: { _, route, _ in
                XCTAssertEqual(route, .relay)
                switch await log.next() {
                case 1: throw AgentError.network(.streamTimeout)
                case 2: throw AgentError.network(.interrupted)
                default: return .init(connection: .stream, snapshot: snapshot)
                }
            }
        ) { delay in
            await log.record(delay)
            return true
        }
        let delays = await log.delays
        XCTAssertEqual(delays, [.milliseconds(900), .seconds(3)])
        XCTAssertEqual(reading.snapshot, snapshot)
        XCTAssertTrue(reading.connection.isStream)
    }

    func testPersistentFailureAndExpiredRecoveryAreBounded() async {
        for allowRetry in [true, false] {
            let log = Log()
            do {
                _ = try await DeviceConnection.pollState(
                    device(), active: .relay, network: .cellular, preferStream: true,
                    reader: { _, _, _ in
                        _ = await log.next()
                        throw AgentError.network(.streamUnavailable)
                    }
                ) { _ in allowRetry }
                XCTFail("A transport error must not count as a heartbeat")
            } catch AgentError.network(.streamUnavailable) {}
            catch { XCTFail("Lost original transport error") }
            let count = await log.calls
            XCTAssertEqual(count, allowRetry ? 3 : 1)
        }
    }

    func testProvenTunnelRelayGetsAQuickRetryBeforeLocalDiscovery() async throws {
        let entry = device()
        let snapshot = Snapshot(deviceId: entry.device.id, name: "PC", version: "2.2.1",
                                protocolVersion: 1, updatedAt: 11, harnesses: [], projects: [], tasks: [], usage: [])
        let log = Log()
        let reading = try await DeviceConnection.pollState(
            entry, active: .relay, network: .privateTunnel, preferStream: true,
            reader: { _, route, connected in
                XCTAssertEqual(route, .relay)
                XCTAssertTrue(connected)
                if await log.next() == 1 { throw AgentError.network(.streamUnavailable) }
                return .init(connection: .stream, snapshot: snapshot)
            }
        ) { _ in true }
        XCTAssertEqual(reading.snapshot, snapshot)
    }

    func testRevocationAndTrustFailuresAreNotRetried() async {
        for issue in [AgentError.identity, .credentials, .relayAuthorization, .rejected(401, ""),
                      .network(.cellularDenied), .network(.relayTLS), .invalidResponse] {
            do {
                _ = try await DeviceConnection.pollState(
                    device(), active: .relay, network: .cellular, preferStream: true,
                    reader: { _, _, _ in throw issue }
                ) { _ in
                    XCTFail("A hard failure opened a retry window")
                    return false
                }
                XCTFail("Unverified response")
            } catch {
                XCTAssertEqual(error.localizedDescription, issue.localizedDescription)
            }
        }
    }

    func testRevokedRelayCannotFallThroughToLAN() async {
        do {
            _ = try await DeviceConnection.firstVerified(preferRelay: true) { route in
                XCTAssertEqual(route, .relay)
                throw AgentError.rejected(401, "")
            }
            XCTFail("Accepted revoked credentials")
        } catch AgentError.rejected(401, _) {}
        catch { XCTFail("Lost the revocation") }
    }

    func testCancelledRecoveryCannotStartAnotherUpload() async {
        let log = Log()
        do {
            _ = try await DeviceConnection.pollState(
                device(), active: .relay, network: .cellular, preferStream: true,
                reader: { _, _, _ in
                    _ = await log.next()
                    throw AgentError.network(.interrupted)
                }
            ) { _ in throw CancellationError() }
            XCTFail("Cancelled read succeeded")
        } catch is CancellationError {}
        catch { XCTFail("Cancellation was replaced with a transport error") }
        let count = await log.calls
        XCTAssertEqual(count, 1)
    }
}
