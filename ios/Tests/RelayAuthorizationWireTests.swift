#if DEBUG && targetEnvironment(simulator)
import CryptoKit
import Foundation
import Security
import XCTest
@testable import AgentX

/// Only the disposable simulator from scripts/ios-test.sh has this certificate
/// pin. It is never added to a trust store or used by the production relay.
private final class LoopbackTrust: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    private let pin: String
    init(pin: String) { self.pin = pin }

    func urlSession(
        _ session: URLSession, didReceive challenge: URLAuthenticationChallenge,
        completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void
    ) {
        let space = challenge.protectionSpace
        guard space.authenticationMethod == NSURLAuthenticationMethodServerTrust, space.host == "127.0.0.1",
              let trust = space.serverTrust,
              let chain = SecTrustCopyCertificateChain(trust) as? [SecCertificate],
              let leaf = chain.first else {
            completionHandler(.cancelAuthenticationChallenge, nil)
            return
        }
        let digest = SHA256.hash(data: SecCertificateCopyData(leaf) as Data)
        guard digest.map({ String(format: "%02x", $0) }).joined() == pin else {
            completionHandler(.cancelAuthenticationChallenge, nil)
            return
        }
        completionHandler(.useCredential, URLCredential(trust: trust))
    }

    func urlSession(
        _ session: URLSession, task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void
    ) {
        completionHandler(nil)
    }
}

/// The real request builder supplies method, headers and body. Replace the
/// origin before giving anything to CFNetwork. The Python peer checks exactly
/// one case-sensitive bearer value on every request that needs it.
private struct RelayLoopback: Sendable {
    let origin: String
    let session: URLSession

    func send(_ request: URLRequest) async throws -> (Int, Data) {
        guard let original = request.url, original.scheme == "https", original.host == RemoteRelay.siteHost,
              original.user == nil, original.password == nil, original.query == nil, original.fragment == nil,
              ["/health", "/v1/send", "/v1/result"].contains(original.path),
              let local = URL(string: origin + original.path), local.scheme == "https",
              local.host == "127.0.0.1", local.port != nil else { throw AgentError.invalidResponse }
        var copy = request
        copy.url = local
        let (body, response) = try await session.data(for: copy)
        guard let http = response as? HTTPURLResponse, http.url == local else { throw AgentError.identity }
        return (http.statusCode, body)
    }
}

final class RelayAuthorizationWireTests: XCTestCase {
    func testProvisionedBearerSurvivesKeychainAndActualURLSessionTransmission() async throws {
        struct Pair: Decodable { let deviceId: String; let token: String }
        struct Receipt: Decodable { let enabled: Bool; let access: String }
        guard let fixture = Bundle.main.object(forInfoDictionaryKey: "AgentXTLSFixture") as? [String: String] else {
            throw XCTSkip("Run scripts/ios-test.sh to create the disposable simulator and TLS peer.")
        }
        let origin = try XCTUnwrap(fixture["origin"])
        let pin = try XCTUnwrap(fixture["pin"])
        guard let url = URL(string: origin), url.scheme == "https", url.host == "127.0.0.1",
              url.port != nil, url.path.isEmpty, url.user == nil, url.password == nil,
              url.query == nil, url.fragment == nil else { throw AgentError.invalidCode }

        // Do not enumerate, overwrite or delete keys in an existing simulator.
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: "com.pengkele.agentx.v1.devices",
            kSecAttrSynchronizable as String: false
        ]
        let status = SecItemCopyMatching(query as CFDictionary, nil)
        if status == errSecSuccess { throw XCTSkip("This test needs an empty simulator Keychain.") }
        guard status == errSecItemNotFound else { throw AgentError.credentials }

        let api = try await AgentAPI.reachable(urls: [origin], pin: pin)
        let pairing = try await api.request("/v1/pair", method: "POST",
            body: JSONEncoder().encode(["code": "simulator-pair", "clientName": "iPhone"]))
        let pair = try JSONDecoder().decode(Pair.self, from: pairing)
        let device = PairedDevice(id: pair.deviceId, name: "Fixture", urls: [origin], fingerprint: pin)
        // Even an app-hosted background poll must stay on the local test peer.
        var saved = DeviceCredential(device: device, token: pair.token, mode: .local)
        try DeviceStorage.save(saved)
        defer { try? DeviceStorage.remove(device.id) }
        let before = try XCTUnwrap(DeviceStorage.credentials().first { $0.device.id == device.id })
        XCTAssertFalse(before.hasRelay)
        let setup = try await api.request("/v1/remote", method: "PUT", token: before.token,
            body: JSONEncoder().encode(["access": "automatic"]))
        let receipt = try JSONDecoder().decode(Receipt.self, from: setup)
        XCTAssertTrue(receipt.enabled)
        XCTAssertTrue(DeviceConnection.validAccess(receipt.access))
        saved.relayAccess = receipt.access
        try DeviceStorage.save(saved)
        let restored = try XCTUnwrap(DeviceStorage.credentials().first { $0.device.id == device.id })
        let access = try XCTUnwrap(restored.relayAccess)
        XCTAssertTrue(access == receipt.access && access != restored.token)

        let session = URLSession(configuration: RemoteRelay.configuration(),
                                 delegate: LoopbackTrust(pin: pin), delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        let peer = RelayLoopback(origin: origin, session: session)
        try await RemoteRelay.probe(access: nil) { request in
            XCTAssertNil(request.value(forHTTPHeaderField: "OAI-Sites-Authorization"))
            let response = try await peer.send(request)
            XCTAssertEqual(response.0, 401)
            return response
        }
        try await RemoteRelay.probe(access: access) { request in
            let response = try await peer.send(request)
            XCTAssertEqual(response.0, 200)
            return response
        }
        do {
            try await RemoteRelay.probe(access: access.lowercased()) { request in
                let response = try await peer.send(request)
                XCTAssertEqual(response.0, 401)
                return response
            }
            XCTFail("A different bearer was accepted")
        } catch AgentError.relayAuthorization {}

        let relay = try RemoteRelay(deviceID: restored.device.id, token: restored.token, access: access)
        let body = try await relay.exchange("/v1/state", method: "GET", body: nil,
                                            id: "12345678-abcd-4321-8765-123456789abc") { request in
            let response = try await peer.send(request)
            XCTAssertEqual(response.0, 200)
            return response
        }
        let state = try AgentStore.decodeSnapshot(body, expectedID: restored.device.id)
        XCTAssertEqual(state.name, "Fixture")
        XCTAssertEqual(state.protocolVersion, 1)
    }
}
#endif
