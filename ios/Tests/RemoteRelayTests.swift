import CryptoKit
import Foundation
import XCTest
@testable import AgentX

/// Scripted peer. Tests never contact the real relay or use a real credential.
private actor RelayPeer {
    private var replies: [(Int, Data)]
    private(set) var requests: [URLRequest] = []

    init(_ replies: [(Int, String)]) {
        self.replies = replies.map { ($0.0, Data($0.1.utf8)) }
    }

    func post(_ request: URLRequest) throws -> (Int, Data) {
        requests.append(request)
        guard !replies.isEmpty else { throw AgentError.invalidResponse }
        return replies.removeFirst()
    }
}

final class RemoteRelayTests: XCTestCase {
    private let deviceID = "550e8400-e29b-41d4-a716-446655440000"
    private let id = "12345678-abcd-4321-8765-123456789abc"
    private let project = "0123456789abcdef01234567"
    private let token = String(repeating: "a", count: 43)
    private let access = String(repeating: "b", count: 41) + "_-"
    private let route = "7255a4201c3058f09bd91e45b080365eebeb7c308b922f3e6f43f64cd4823654"

    func testWindowsVectorsBindDirectionRouteAndID() throws {
        // Generated with Python cryptography for the all-'a' dummy token.
        let boxes = RelayBoxes(deviceID: try XCTUnwrap(UUID(uuidString: deviceID)), token: token)
        XCTAssertEqual(boxes.route, route)
        let nonce = try AES.GCM.Nonce(data: Data((0..<12).map { UInt8($0) }))
        let message = Data("hello".utf8)
        let request = try boxes.seal(message, id: id, nonce: nonce)
        XCTAssertEqual(request, "AAECAwQFBgcICQoLjcwfgYh81E+17MWOTp6wjMvjrq6o")
        let response = "AAECAwQFBgcICQoL/TB7b0BnQWhqDvvYk9ub9GHaskgC"
        XCTAssertEqual(try boxes.open(response, id: id), message)
        XCTAssertThrowsError(try boxes.open(request, id: id))
        XCTAssertThrowsError(try boxes.open(response, id: UUID().uuidString))
        XCTAssertThrowsError(try boxes.open(String(response.dropLast()) + "D", id: id))
        XCTAssertThrowsError(try RelayBoxes(deviceID: UUID(), token: token).open(response, id: id))
        XCTAssertNotEqual(try boxes.seal(message, id: id), try boxes.seal(message, id: id))
    }

    func testSystemProxyAndCellularConfiguration() {
        let config = RemoteRelay.configuration()
        XCTAssertTrue(config.allowsCellularAccess)
        XCTAssertTrue(config.allowsExpensiveNetworkAccess)
        XCTAssertEqual(NSDictionary(dictionary: config.connectionProxyDictionary ?? [:]),
                       NSDictionary(dictionary: URLSessionConfiguration.ephemeral.connectionProxyDictionary ?? [:]))
        XCTAssertNil(config.httpCookieStorage)
        XCTAssertFalse(config.httpShouldSetCookies)
        XCTAssertNil(config.urlCache)
        XCTAssertNil(config.urlCredentialStorage)
    }

    func testInvalidCredentialsAndProvisioningAreRejected() {
        for invalid in ["", token, access + "a", String(access.dropLast()) + "\n", String(access.dropLast()) + "="] {
            XCTAssertThrowsError(try RemoteRelay(deviceID: deviceID, token: token, access: invalid))
        }
        XCTAssertThrowsError(try RemoteRelay(deviceID: "bad", token: token, access: access))
        for (method, path) in [
            ("POST", "/v1/pair"), ("GET", "/v1/remote"), ("POST", "/v1/remote"),
            ("PUT", "/v1/projects/../config"), ("POST", "/v1/tasks//decision"),
            ("GET", "https://host/v1/state"), ("GET", "/v1/state?x"),
            ("POST", "/v1/tasks/nonsense/decision"), ("POST", "/v1/projects/123/tasks")
        ] {
            XCTAssertFalse(RemoteRelay.permits(path, method: method))
        }
        for (method, path) in [
            ("GET", "/v1/state"), ("DELETE", "/v1/pair"), ("POST", "/v1/refresh"),
            ("GET", "/v1/update"), ("POST", "/v1/update"), ("PUT", "/v1/projects/\(project)/config"),
            ("POST", "/v1/projects/\(project)/tasks"), ("POST", "/v1/tasks/\(id)/decision")
        ] {
            XCTAssertTrue(RemoteRelay.permits(path, method: method))
        }
    }

    func testOnlyEncryptedRequestReachesFixedSiteAndPollingDoesNotResend() async throws {
        let relay = try RemoteRelay(deviceID: deviceID.uppercased(), token: token, access: access)
        let peer = RelayPeer([
            (200, #"{"ok":true}"#), (200, "{}"),
            (200, #"{"box":"DA0ODxAREhMUFRYXRxnmXgL7zDwQ+DiohrBAzwf3LBdCcYhQ1BVYHsdClURZlmFL874RFakhFt/3XE1ydgNPkKtU0qo="}"#)
        ])
        let start = Int(Date.now.timeIntervalSince1970)
        let payload = Data(#"{"goal":"验证项目"}"#.utf8)
        let path = "/v1/projects/\(project)/tasks"
        let data = try await relay.exchange(path, method: "POST", body: payload, id: id) {
            try await peer.post($0)
        }
        XCTAssertEqual(data, Data(#"{"ok":true}"#.utf8))
        let requests = await peer.requests
        XCTAssertEqual(requests.compactMap { $0.url?.path }, ["/v1/send", "/v1/result", "/v1/result"])
        for (index, req) in requests.enumerated() {
            XCTAssertEqual(req.url?.scheme, "https")
            XCTAssertEqual(req.url?.host, "agentx-bridge-7f9cb3.nutmeg-poppy-5938.chatgpt.site")
            XCTAssertEqual(req.httpMethod, "POST")
            XCTAssertFalse(req.httpShouldHandleCookies)
            XCTAssertTrue(req.allowsCellularAccess)
            XCTAssertEqual(req.value(forHTTPHeaderField: "OAI-Sites-Authorization"), "Bearer " + access)
            XCTAssertNil(req.value(forHTTPHeaderField: "Authorization"))
            let encoded = try XCTUnwrap(req.httpBody)
            let envelope = try JSONDecoder().decode([String: String].self, from: encoded)
            XCTAssertEqual(envelope["route"], route)
            XCTAssertEqual(envelope["id"], id)
            XCTAssertEqual(Set(envelope.keys), index == 0 ? Set(["route", "id", "box"]) : Set(["route", "id"]))
            if index != 0 { continue }
            // Independent fixture key generated by the Windows-side algorithm.
            let key = try XCTUnwrap(Data(base64Encoded: "cZbMMoX9tePIeCwjq3h3rx9yNBuAiTCTGQyrOlyBL/c="))
            let encrypted = try XCTUnwrap(Data(base64Encoded: envelope["box"] ?? ""))
            let plain = try AES.GCM.open(AES.GCM.SealedBox(combined: encrypted),
                                         using: SymmetricKey(data: key),
                                         authenticating: Data("AgentX/relay/v1/request/\(route)/\(id)".utf8))
            let message = try XCTUnwrap(JSONSerialization.jsonObject(with: plain) as? [String: Any])
            XCTAssertEqual(message["token"] as? String, token)
            XCTAssertEqual(message["path"] as? String, path)
            XCTAssertEqual(message["body"] as? String, payload.base64EncodedString())
            XCTAssertEqual(message["method"] as? String, "POST")
            let expiry = try XCTUnwrap(message["expires"] as? Int)
            XCTAssertGreaterThanOrEqual(expiry, start + 45)
            XCTAssertLessThanOrEqual(expiry, Int(Date.now.timeIntervalSince1970) + 45)
        }
    }

    func testOnlyAuthenticatedBusinessErrorBecomesDecisionConflict() async throws {
        let relay = try RemoteRelay(deviceID: deviceID, token: token, access: access)
        let path = "/v1/tasks/\(id)/decision"
        for status in [302, 401, 409, 503] {
            let peer = RelayPeer([(status, #"{"error":"untrusted site error"}"#)])
            do {
                _ = try await relay.exchange(path, method: "POST", body: nil, id: id) {
                    try await peer.post($0)
                }
                XCTFail("Unexpected success")
            } catch AgentError.rejected(_, _) {
                XCTFail("An outer HTTP response became a computer error")
            } catch let error as AgentError {
                XCTAssertFalse(error.localizedDescription.contains("untrusted"))
            }
            let count = await peer.requests.count
            XCTAssertEqual(count, 1)
        }
        let peer = RelayPeer([
            (200, #"{"ok":true}"#),
            (200, #"{"box":"GBkaGxwdHh8gISIj5Ucpcsh8y1rWdsWr0iCDmovI9LH7QGAt3U5iJ/MK8EA1fbe1Mpf66hnRFyK6mYqw2EszgA3s6apl9alw+Pxvzix0H7A="}"#)
        ])
        do {
            _ = try await relay.exchange(path, method: "POST", body: nil, id: id) {
                try await peer.post($0)
            }
            XCTFail("Authenticated conflict was ignored")
        } catch AgentError.rejected(409, let detail) {
            XCTAssertEqual(detail, "outdated")
        }
    }
}
