#if DEBUG && targetEnvironment(simulator)
import Foundation
import CryptoKit
import XCTest
@testable import AgentX

/// The manual workflow can supply an ephemeral, public test namespace. No
/// stored device, user data, real service endpoint or Apple account is involved.
final class LiveStreamTests: XCTestCase {
    func testTwoNetworkMobileSessionWhenRequested() async throws {
        guard let id = Bundle.main.object(forInfoDictionaryKey: "AgentXStreamFixture") as? String else {
            throw XCTSkip("Optional manual two-network fixture was not requested.")
        }
        let uuid = try XCTUnwrap(UUID(uuidString: id))
        XCTAssertEqual(uuid.uuidString.lowercased(), id)
        XCTAssertEqual(uuid.uuid.6 >> 4, 4)
        let digest = SHA256.hash(data: Data(("AgentX/simulator-only/v1/" + id).utf8))
        let demo = Data(digest).base64EncodedString().replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
        let device = PairedDevice(id: id, name: "Synthetic", urls: [], fingerprint: String(repeating: "0", count: 64))
        let entry = DeviceCredential(device: device, token: demo, streamEnabled: true)
        XCTAssertFalse(entry.hasRelay)
        let initial = try await DeviceConnection.sync(entry, active: nil, network: .cellular)
        XCTAssertTrue(initial.connection.isStream)
        XCTAssertEqual(initial.snapshot.name, "Synthetic 1")
        let payload = Data(#"{"action":"approve","revision":1}"#.utf8)
        let receipt = try await initial.connection.request(
            "/v1/tasks/" + id + "/decision", for: entry, method: "POST", body: payload
        )
        XCTAssertEqual(try JSONDecoder().decode([String: Bool].self, from: receipt), ["ok": true])
        let result = try await DeviceConnection.verifiedRelay(entry, only: .stream)
        XCTAssertTrue(result.connection.isStream)
        XCTAssertEqual(result.snapshot.name, "Synthetic 3")
        XCTAssertEqual(result.snapshot.deviceId, id)
    }
}
#endif
