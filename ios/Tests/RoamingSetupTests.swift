import XCTest
@testable import AgentX

final class RoamingSetupTests: XCTestCase {
    // Fixed fixtures emitted by agentx.remote.roaming_code with a dummy owner.
    private let id = "b969b1d8-4c59-4773-808b-e55e422ea7a7"
    private let v1 = "agentx-roam:1:b969b1d8-4c59-4773-808b-e55e422ea7a7:AAECAwQFBgcICQoLkyzxgGjiizhAQvuQ_A9_10yIU0iPI8IikqVs7i3z826Ip9iyj4G1F2z-UmYJaZSsiIai0xMMFf-1VCaISPUhvxMU7s8"
    private let v2 = "agentx-roam:1:b969b1d8-4c59-4773-808b-e55e422ea7a7:AAECAwQFBgcICQoLkCzxgGjiizhAQvuQ_A9_10yIU0iPI8IikqVs7i3z826Ip9iyj4G1F2z-UmYJaZSsiIai0_e_u4AViN_Z1iNth2VmZSw"
    private let now = Date(timeIntervalSince1970: 1_800_000_000)

    private func owner(token: String = "T", pin: String = "ba") -> DeviceCredential {
        DeviceCredential(device: PairedDevice(id: id, name: "Test", urls: [],
            fingerprint: String(repeating: pin, count: 32)), token: String(repeating: token, count: 43))
    }

    func testWindowsEnvelopesDoNotNeedALocalAddress() throws {
        for (version, code) in [(1, v1), (2, v2)] {
            XCTAssertEqual(RoamingSetup.deviceID(in: code), id)
            let result = try RoamingSetup.open(code, for: owner(), now: now)
            XCTAssertEqual(result.device, owner().device)
            XCTAssertEqual(result.token, owner().token)
            XCTAssertEqual(result.relayAccess, String(repeating: "A", count: 43))
            XCTAssertEqual(result.relayVersion, version)
        }
    }

    func testOnlyMatchingOwnerCanOpenCurrentCode() {
        XCTAssertNil(RoamingSetup.deviceID(in: v2 + "x"))
        XCTAssertNil(RoamingSetup.deviceID(in: "{}"))
        XCTAssertThrowsError(try RoamingSetup.open(v2, for: owner(token: "U"), now: now))
        XCTAssertThrowsError(try RoamingSetup.open(v2, for: owner(pin: "ab"), now: now))
        XCTAssertThrowsError(try RoamingSetup.open(v2, for: owner(), now: now.addingTimeInterval(600)))
        XCTAssertThrowsError(try RoamingSetup.open(v2, for: owner(), now: now.addingTimeInterval(-91)))
        XCTAssertThrowsError(try RoamingSetup.open(
            v2.replacingOccurrences(of: "AAE", with: "BAE"),
            for: owner(), now: now
        ))
    }
}
