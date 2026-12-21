import Foundation
import XCTest
@testable import AgentX

final class ConnectionTests: XCTestCase {
    func testTeamEncodingDoesNotDropResponsibilitiesOnDowngrade() throws {
        let role = RoleBinding(harness: "codex", model: "", effort: "high")
        var team = Config(lead: role, supervisors: [role], executors: [role], scout: role,
                          minutes: 60, schedule: Schedule(unit: "off", every: 1))
        team.coLeads = []
        team.lead.title = ""
        let legacy = try XCTUnwrap(JSONSerialization.jsonObject(with: team.encoded(for: nil)) as? [String: Any])
        XCTAssertEqual(Set(legacy.keys), Set(["lead", "supervisors", "executors", "scout", "minutes", "schedule"]))
        let lead = try XCTUnwrap(legacy["lead"] as? [String: String])
        XCTAssertEqual(Set(lead.keys), Set(["harness", "model", "effort"]))
        let modern = try JSONDecoder().decode(Config.self, from: team.encoded(for: 2))
        XCTAssertEqual(modern.coLeads, [])
        XCTAssertEqual(modern.additionalScouts, [])
        XCTAssertEqual(modern.acceptors, [])
        team.lead.instructions = "审核交付内容"
        XCTAssertThrowsError(try team.encoded(for: 1))
        team.lead = role
        team.acceptors = [role]
        XCTAssertThrowsError(try team.encoded(for: nil))
        XCTAssertEqual(try JSONDecoder().decode(Config.self, from: team.encoded(for: 2)).acceptors, [role])
    }

    func testDirectProxyPolicyAndCredentialValidation() throws {
        let direct = AgentAPI.directConfiguration(timeout: 10)
        let policy = try XCTUnwrap(direct.connectionProxyDictionary)
        for key in ["HTTPEnable", "HTTPSEnable", "ProxyAutoConfigEnable"] {
            XCTAssertEqual(policy[key] as? Bool, false)
        }
        XCTAssertEqual(AgentAPI.timeout(for: "/v1/remote", method: "PUT"), 22)
        XCTAssertTrue(DeviceConnection.validAccess(String(repeating: "a", count: 41) + "_-"))
        XCTAssertFalse(DeviceConnection.validAccess(String(repeating: "a", count: 42) + "="))
        let json = Data(#"{"device":{"id":"d","name":"PC","urls":[],"fingerprint":"a"},"token":"old"}"#.utf8)
        let old = try JSONDecoder().decode(DeviceCredential.self, from: json)
        XCTAssertNil(old.mode)
        XCTAssertNil(old.relayAccess)
    }

    func testAutomaticReadsCanRecoverThroughRelay() async throws {
        let snapshot = Snapshot(deviceId: "d", name: "PC", version: "2.1.0", protocolVersion: 1,
                                updatedAt: 1, harnesses: [], projects: [], tasks: [], usage: [])
        let result = try await DeviceConnection.firstVerified(preferRelay: false) { route in
            guard route == .relay else { throw AgentError.offline }
            return DeviceConnection.Reading(connection: .relay, snapshot: snapshot)
        }
        XCTAssertEqual(result.connection.mode, .relay)
        XCTAssertEqual(result.snapshot.deviceId, "d")
    }

    func testModeMismatchCannotSendCommandsToEitherTransport() async throws {
        let pin = String(repeating: "a", count: 64)
        let api = try AgentAPI(baseURL: "https://10.0.0.1", fingerprint: pin)
        let device = PairedDevice(id: "d", name: "PC", urls: [], fingerprint: pin)
        for route in [DeviceConnection.local(api), .relay] {
            let credential = DeviceCredential(device: device, token: "fake", mode: route.mode == .local ? .relay : .local)
            do {
                _ = try await route.request("/v1/refresh", for: credential, method: "POST")
                XCTFail("A command used the wrong transport")
            } catch AgentError.offline {}
        }
    }
}
