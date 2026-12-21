import CryptoKit
import Foundation
import XCTest
@testable import AgentX

private actor StreamCalls {
    private(set) var requests: [URLRequest] = []

    func append(_ request: URLRequest) {
        requests.append(request)
    }
}

private let progress = StreamRelay.Reply(status: 200, mimeType: "text/plain", data: Data("sent".utf8))

private func encrypted(_ box: String) throws -> StreamRelay.Reply {
    StreamRelay.Reply(status: 200, mimeType: "application/octet-stream",
                      data: try JSONEncoder().encode(["box": box]))
}

/// An upload and a response can be released independently. Simulated replies
/// deliberately fail here so no request ever needs a reused message ID.
private actor StreamOrdering {
    private(set) var events: [String] = []
    private var holdPost = true
    private var holdReply = true

    func releasePost() { holdPost = false }
    func releaseReplies() { holdReply = false }

    func send(_ request: URLRequest, label: String) async throws -> StreamRelay.Reply {
        let uploading = request.httpMethod == "POST"
        events.append(label + (uploading ? ".post" : ".get"))
        if uploading {
            while holdPost { try await Task.sleep(for: .milliseconds(5)) }
            return progress
        }
        while holdReply { try await Task.sleep(for: .milliseconds(5)) }
        throw URLError(.networkConnectionLost)
    }

    func wait(for event: String) async throws {
        let clock = ContinuousClock()
        let limit = clock.now.advanced(by: .seconds(2))
        while !events.contains(event) {
            if clock.now >= limit { throw URLError(.timedOut) }
            try await Task.sleep(for: .milliseconds(5))
        }
    }
}

final class StreamRelayTests: XCTestCase {
    private let device = "550e8400-e29b-41d4-a716-446655440000"
    private let token = String(repeating: "a", count: 43)
    private let id = "12345678-abcd-4321-8765-123456789abc"
    private let now = 1_800_000_000

    // Python cryptography vectors using the stream HKDF label, the dummy
    // token above, and independent request/response keys and associated data.
    private let state = "CAgICAgICAgICAgIXQw/NjXfRFrSrrJ9uA0CRdTnJY2gjTy5pHXT/NIMMRANvL33uTRZtp1QZTUKZ2dARfrOHUx4UHG1/+XDrj/WbBaAweHMqydBsGH6IoRe18ZxrBvrf5tUDBXNGDsbMXJiMdTWDYnrFs7FRBsg"
    private let wrongDevice = "CQkJCQkJCQkJCQkJc3OI0+5hzCRgpW2XeHqIShmEuYvQo4FZAacsKmeH5Oc7g43qo/kSYtKWhmcnqKZOrY5vcSV35C/CO/22iwpXy8higaasbCi8v1xn0E9qCeNm8JIq"
    private let wrongDirection = "BgYGBgYGBgYGBgYGbfmh0bJjadk+93xV284wm/pFcOd4J5wYqWux6DSMUAtNvcKS2Y5n9NjwBlRCLx97zYoTevEEUq0="
    private let rejection = "CgoKCgoKCgoKCgoK1bTpDz49/YO3lPcbHmBCHt6oeNLfFU4742jan/saXZJUmxtQlnzhngXPiweF1lS6w6Cmjteke1UIF+Sz2HghSQ=="

    func testWindowsVectorsAndPrivateWireFormat() async throws {
        struct Message: Decodable {
            let token: String
            let method: String
            let path: String
            let body: Data
            let expires: Int
        }
        let relay = try StreamRelay(deviceID: device.uppercased(), token: token)
        let calls = StreamCalls()
        let reply = try encrypted(state)
        let bytes = try await relay.exchange("/v1/state", method: "GET", body: nil, id: id, now: now) { request in
            await calls.append(request)
            return request.httpMethod == "POST" ? progress : reply
        }
        XCTAssertEqual(try JSONDecoder().decode([String: String].self, from: bytes), ["deviceId": device])
        let sent = await calls.requests
        XCTAssertEqual(sent.compactMap(\.httpMethod), ["POST", "GET"])
        XCTAssertEqual(sent.compactMap { $0.url?.absoluteString }, [
            "https://ppng.io/cbe292ab549a3ea72048ac5b8f08da99eb29baa19363d0dd3d7e37829494d3d1",
            "https://ppng.io/d1649839b03a5864a373e0c74a87322e215882bf7ba538d7dd9ca0f5cf18cca4"
        ])
        for request in sent {
            XCTAssertNil(request.value(forHTTPHeaderField: "Authorization"))
            XCTAssertNil(request.value(forHTTPHeaderField: "OAI-Sites-Authorization"))
            XCTAssertNil(request.value(forHTTPHeaderField: "Cookie"))
            XCTAssertFalse(request.httpShouldHandleCookies)
            XCTAssertTrue(request.allowsCellularAccess)
        }
        XCTAssertEqual(sent.first?.value(forHTTPHeaderField: "Content-Type"), "application/octet-stream")
        XCTAssertEqual(sent.last?.value(forHTTPHeaderField: "Accept"), "application/octet-stream")
        XCTAssertNil(sent.last?.httpBody)
        let outer = try XCTUnwrap(sent.first?.httpBody)
        XCTAssertFalse(String(decoding: outer, as: UTF8.self).contains(token))
        let wire = try JSONDecoder().decode([String: String].self, from: outer)
        XCTAssertEqual(Set(wire.keys), Set(["id", "box"]))
        XCTAssertEqual(wire["id"], id)
        let combined = try XCTUnwrap(Data(base64Encoded: try XCTUnwrap(wire["box"])))
        let key = try XCTUnwrap(Data(base64Encoded: "MNV3z121jQL7yOnT5Lf4rjaL52+YZzZfU8nA9NzFsHY="))
        let route = "6a25ef36cb4d7fda4defb64280f7ad749c1945eceb319ad38c2f97e6abefbb4d"
        let aad = Data("AgentX/relay/v1/request/\(route)/\(id)".utf8)
        let plain = try AES.GCM.open(AES.GCM.SealedBox(combined: combined),
                                     using: SymmetricKey(data: key), authenticating: aad)
        let request = try JSONDecoder().decode(Message.self, from: plain)
        XCTAssertEqual(request.token, token)
        XCTAssertEqual(request.path, "/v1/state")
        XCTAssertEqual(request.method, "GET")
        XCTAssertTrue(request.body.isEmpty)
        XCTAssertEqual(request.expires, now + 45)
    }

    func testRejectsOtherDeviceDirectionTamperingAndOldID() async throws {
        let relay = try StreamRelay(deviceID: device, token: token)
        let changed = "A" + String(state.dropFirst())
        for (box, message) in [(wrongDevice, id), (wrongDirection, id), (changed, id),
                               (state, UUID().uuidString.lowercased()), ("bad-nonce", id)] {
            let reply = try encrypted(box)
            do {
                _ = try await relay.exchange("/v1/state", method: "GET", body: nil, id: message, now: now) {
                    $0.httpMethod == "POST" ? progress : reply
                }
                XCTFail("Unverified answer accepted")
            } catch AgentError.identity {}
        }
    }

    func testWindowRotationAndAuthenticatedBusinessError() async throws {
        let relay = try StreamRelay(deviceID: device, token: token)
        let response = try encrypted(rejection)
        let calls = StreamCalls()
        do {
            _ = try await relay.exchange("/v1/refresh", method: "POST", body: Data("{}".utf8),
                                         id: id, now: now + 600) { request in
                await calls.append(request)
                return request.httpMethod == "POST" ? progress : response
            }
            XCTFail("The computer rejected the command")
        } catch AgentError.rejected(409, _) {}
        let requests = await calls.requests
        XCTAssertEqual(requests.count, 2)
        XCTAssertEqual(requests.first?.url?.path, "/402eb8bdddf10929d2fbafe61eaeb737c78747b34092f24cc19707e348a024aa")
    }

    func testInvalidEndpointsAndOversizedPayloadsNeverReachTransport() async throws {
        XCTAssertThrowsError(try StreamRelay(deviceID: "wrong", token: token))
        XCTAssertThrowsError(try StreamRelay(deviceID: device, token: token + "="))
        let relay = try StreamRelay(deviceID: device, token: token)
        let denied: [(String, String, Data?)] = [
            ("PUT", "/v1/stream", nil), ("PUT", "/v1/remote", nil), ("POST", "/v1/pair", nil),
            ("GET", "/v1/state?debug", nil), ("GET", "/v1/state", Data([1])),
            ("POST", "/v1/refresh", Data(count: 5 * 1_024 * 1_024 + 1))
        ]
        for (method, path, data) in denied {
            do {
                _ = try await relay.exchange(path, method: method, body: data, id: id) { _ in
                    XCTFail("Forbidden operation reached the network")
                    throw URLError(.networkConnectionLost)
                }
                XCTFail("Invalid request accepted")
            } catch AgentError.invalidResponse {
            } catch AgentError.message(_) {}
        }
    }

    func testPublicErrorsNeverBecomeAnAuthorizationFailureOrCommandReceipt() async throws {
        let relay = try StreamRelay(deviceID: device, token: token)
        for (code, expected) in [(302, NetworkIssue.relayRedirect), (401, .streamUnavailable),
                                 (403, .streamUnavailable), (504, .streamTimeout), (407, .relayProxy)] {
            let calls = StreamCalls()
            do {
                _ = try await relay.exchange("/v1/update", method: "POST", body: nil, id: id) { request in
                    await calls.append(request)
                    return .init(status: code, mimeType: "text/html", data: Data("untrusted error".utf8))
                }
                XCTFail("An unauthenticated response was accepted")
            } catch AgentError.network(let issue) {
                XCTAssertEqual(issue, expected)
                XCTAssertFalse(issue.rawValue.contains("untrusted"))
            }
            let count = await calls.requests.count
            XCTAssertEqual(count, 1)
        }
    }

    func testLostReceiptAndBadContentNeverResendWrites() async throws {
        let relay = try StreamRelay(deviceID: device, token: token)
        for failure in 0...3 {
            let calls = StreamCalls()
            do {
                _ = try await relay.exchange("/v1/tasks/\(id)/decision", method: "POST",
                                             body: Data("{}".utf8), id: id) { request in
                    await calls.append(request)
                    if failure == 0 { throw URLError(.networkConnectionLost) }
                    if request.httpMethod == "POST" { return progress }
                    if failure == 1 { throw URLError(.timedOut) }
                    if failure == 2 { return progress }
                    return .init(status: 200, mimeType: "application/octet-stream", data: Data(count: 13 * 1_024 * 1_024))
                }
                XCTFail("Lost or invalid reply accepted")
            } catch AgentError.network(let issue) {
                XCTAssertEqual(issue, [NetworkIssue.interrupted, .streamTimeout, .streamUnavailable, .streamUnavailable][failure])
            }
            let requests = await calls.requests
            XCTAssertEqual(requests.compactMap(\.httpMethod), failure == 0 ? ["POST"] : ["POST", "GET"])
        }
    }

    func testUploadQueueAcrossInstancesReleasesBeforeDownloadAndSkipsCanceledWaiters() async throws {
        let peer = StreamOrdering()
        let first = try StreamRelay(deviceID: device, token: token)
        let second = try StreamRelay(deviceID: device, token: token)
        func send(_ client: StreamRelay, _ label: String) -> Task<Data, Error> {
            Task {
                try await client.exchange("/v1/state", method: "GET", body: nil,
                                          id: UUID().uuidString.lowercased(), timeout: .seconds(5)) {
                    try await peer.send($0, label: label)
                }
            }
        }
        let a = send(first, "a")
        defer { a.cancel() }
        try await peer.wait(for: "a.post")
        let b = send(second, "b")
        let c = send(second, "c")
        defer { b.cancel(); c.cancel() }
        try await Task.sleep(for: .milliseconds(60))
        let blocked = await peer.events
        XCTAssertEqual(blocked, ["a.post"])
        b.cancel()
        do { _ = try await b.value; XCTFail("Cancelled upload was accepted") }
        catch is CancellationError {}
        await peer.releasePost()
        try await peer.wait(for: "a.get")
        try await peer.wait(for: "c.get")
        let events = await peer.events
        XCTAssertEqual(events.filter { $0.hasSuffix(".post") }, ["a.post", "c.post"])
        await peer.releaseReplies()
        for task in [a, c] {
            do { _ = try await task.value; XCTFail("Lost response was accepted") }
            catch AgentError.network(.interrupted) {}
        }
    }

    func testDeadlineReleasesMailboxAfterStalledUpload() async throws {
        let relay = try StreamRelay(deviceID: device, token: token)
        do {
            _ = try await relay.exchange("/v1/state", method: "GET", body: nil, id: id,
                                         timeout: .milliseconds(80)) { _ in
                try await Task.sleep(for: .seconds(20))
                return progress
            }
            XCTFail("The stalled upload should time out")
        } catch AgentError.network(.streamTimeout) {}
        let response = try encrypted(state)
        let body = try await relay.exchange("/v1/state", method: "GET", body: nil,
                                            id: id, timeout: .seconds(1)) {
            $0.httpMethod == "POST" ? progress : response
        }
        XCTAssertFalse(body.isEmpty)
    }
}
