import XCTest
@testable import AgentX

final class AgentXTests: XCTestCase {
    private let pin = String(repeating: "ab", count: 32)

    private func pairingText(version: Int = 1, address: String = "https://10.0.0.5:47261") -> String {
        """
        {"version":\(version),"deviceId":"328856ea-f4a7-4aad-acdd-85d5cdeefa7d",
         "name":"Workstation","urls":["\(address)"],"fingerprint":"\(pin)",
         "code":"\(UUID().uuidString)","optionalFutureKey":true}
        """
    }

    func testPairingAcceptsAdditiveChangesAndRejectsUnknownProtocols() throws {
        let parsed = try PairingCode.parse(pairingText())
        XCTAssertEqual(parsed.fingerprint, pin)
        XCTAssertEqual(parsed.urls, ["https://10.0.0.5:47261"])
        XCTAssertThrowsError(try PairingCode.parse(pairingText(version: 2)))
        XCTAssertThrowsError(try PairingCode.parse(pairingText().replacingOccurrences(of: pin, with: "ab")))
        XCTAssertThrowsError(try PairingCode.parse(pairingText().replacingOccurrences(of: pin, with: String(repeating: "z", count: 64))))
    }

    func testPairingOnlyAcceptsHTTPSOrigins() {
        for invalid in [
            "http://10.0.0.5", "https://user:pass@host.local", "https://host.local:0",
            "https://host.local/v1", "https://host.local/?x", "https://host.local#fragment",
            "https://host.local.example.com", "https://example.com", "https://169.254.169.254",
            "https://100.63.255.254", "https://100.128.0.1", "https://172.15.0.1",
            "https://172.32.0.1", "https://192.169.0.1"
        ] {
            XCTAssertThrowsError(try PairingCode.parse(pairingText(address: invalid)), invalid)
        }
        for host in [
            "host.local", "10.0.0.5", "172.16.0.1", "172.31.255.254", "192.168.0.5",
            "100.64.0.1", "100.127.255.254"
        ] {
            XCTAssertNoThrow(try PairingCode.parse(pairingText(address: "https://\(host):47261")), host)
        }
    }

    func testForwardCompatibleStateAndUnknownUsage() throws {
        let json = """
        {"deviceId":"d","name":"Workstation","version":"2.0.0","protocolVersion":1,
         "updatedAt":1720000000,"harnesses":[],
         "projects":[{"id":"p","name":"Work","path":"D:/Work","harnesses":["codex"],
                      "updatedAt":1720000000,"config":null}],
         "tasks":[{"id":"t","projectId":"p","goal":"Test","phase":"future_phase",
                   "plan":"","report":"","revision":7,"createdAt":1,"updatedAt":2,"round":3}],
         "usage":[{"harness":"codex","label":"API","usedPercent":null,"resetsAt":null,
                   "tokens":0,"cost":null,"detail":"local"}],"additional":1}
        """
        let data = Data(json.utf8)
        let state = try AgentStore.decodeSnapshot(data, expectedID: "d")
        XCTAssertThrowsError(try AgentStore.decodeSnapshot(data, expectedID: "different-device"))
        XCTAssertNil(state.projects.first?.config)
        XCTAssertEqual(state.tasks.first?.phase, "future_phase")
        XCTAssertEqual(state.tasks.first?.revision, 7)
        XCTAssertEqual(state.usage.first?.tokens, 0)
        XCTAssertNil(state.usage.first?.usedPercent)
        XCTAssertNil(state.usage.first?.cost)
    }

    func testReconnectLearnsPrivateNetworkAddressAndKeepsFallback() throws {
        let current = try AgentAPI(baseURL: "https://192.168.0.3:47261", fingerprint: pin)
        let routes = AgentStore.routes(
            via: current,
            advertised: ["https://100.98.0.4:47261/", "https://example.com", "http://10.1.1.2"],
            saved: ["https://192.168.0.3:47261/", "https://home.local:47261"]
        )
        XCTAssertEqual(routes, [current.baseURL, "https://100.98.0.4:47261", "https://home.local:47261"])
    }

    func testMajorVersionMismatchExposesOnlyServiceHeader() throws {
        let json = """
        {"deviceId":"d","name":"Workstation","version":"3.0.0","protocolVersion":2,
         "updatedAt":1720000000,"tasks":{"unrecognized":"format"}}
        """
        let state = try AgentStore.decodeSnapshot(Data(json.utf8), expectedID: "d")
        XCTAssertEqual(state.version, "3.0.0")
        XCTAssertEqual(state.protocolVersion, 2)
        XCTAssertTrue(state.tasks.isEmpty)
        XCTAssertTrue(state.projects.isEmpty)
        XCTAssertTrue(state.harnesses.isEmpty)
        XCTAssertTrue(state.usage.isEmpty)
    }

    func testSharedWidgetPayloadContainsOnlySummaryFields() throws {
        let value = WidgetSnapshot(
            updatedAt: Date(timeIntervalSince1970: 1_720_000_000), deviceName: "Office",
            decisions: 2, running: 1,
            usage: [WidgetUsage(id: "u", name: "Claude", detail: "2k tokens", remaining: nil)]
        )
        let data = try JSONEncoder().encode(value)
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        XCTAssertEqual(Set(json.keys), Set(["updatedAt", "deviceName", "decisions", "running", "usage"]))
        XCTAssertEqual(try JSONDecoder().decode(WidgetSnapshot.self, from: data), value)
    }

    #if targetEnvironment(simulator)
    func testRestoringMultipleDeviceKeysAndRemovingJustOne() throws {
        func device(_ name: String) -> DeviceCredential {
            DeviceCredential(
                device: PairedDevice(id: UUID().uuidString, name: name,
                                     urls: ["https://\(name).local"], fingerprint: pin),
                token: UUID().uuidString
            )
        }
        let first = device("first")
        let second = device("second")
        defer {
            try? DeviceStorage.remove(first.device.id)
            try? DeviceStorage.remove(second.device.id)
        }
        try DeviceStorage.save(first)
        try DeviceStorage.save(second)
        let restored = try DeviceStorage.credentials()
        XCTAssertEqual(restored.first { $0.device.id == first.device.id }?.token, first.token)
        XCTAssertEqual(restored.first { $0.device.id == second.device.id }?.token, second.token)
        try DeviceStorage.remove(first.device.id)
        let retained = try DeviceStorage.credentials()
        XCTAssertFalse(retained.contains { $0.device.id == first.device.id })
        XCTAssertEqual(retained.first { $0.device.id == second.device.id }?.token, second.token)
    }
    #endif

    func testPinnedTLSAndRedirectRejection() async throws {
        struct Peer: Decodable {
            let origin: String
            let pin: String
        }
        guard let url = Bundle(for: AgentXTests.self).url(forResource: "PinTest", withExtension: "json") else {
            throw XCTSkip("Run bash scripts/ios-test.sh for the temporary TLS peer.")
        }
        let fixture = try JSONDecoder().decode(Peer.self, from: Data(contentsOf: url))
        let api = try await AgentAPI.reachable(urls: [fixture.origin], pin: fixture.pin)
        let response = try await api.request("/v1/state", token: "simulator-test")
        XCTAssertEqual(try JSONDecoder().decode([String: Bool].self, from: response)["test"], true)
        do {
            _ = try await api.request("/v1/redirect", token: "simulator-test")
            XCTFail("The request followed an unexpected redirect.")
        } catch AgentError.rejected(302, _) { }

        let mismatch = try AgentAPI(baseURL: fixture.origin, fingerprint: pin)
        do {
            _ = try await mismatch.request("/v1/state", token: "simulator-test")
            XCTFail("A different certificate pin was accepted.")
        } catch AgentError.identity { }
    }
}
