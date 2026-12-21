import CryptoKit
import Foundation

/// Only the native app and the paired computer possess these keys. The relay
/// receives a route, a random message ID and authenticated ciphertext.
struct RelayBoxes: Sendable {
    private static let prefix = "AgentX/relay/v1/"
    private let requestKey: SymmetricKey
    private let responseKey: SymmetricKey
    let route: String

    init(deviceID: UUID, token: String, roamingAccess: String? = nil) {
        // Version 2 changes only the seed. The rest of the mailbox protocol,
        // including the directional labels and AAD, stays on version 1.
        let seed: SymmetricKey
        if let roamingAccess {
            seed = HKDF<SHA256>.deriveKey(
                inputKeyMaterial: SymmetricKey(data: SHA256.hash(data: Data(token.utf8))),
                salt: Data(roamingAccess.utf8), info: Data("AgentX/relay/v2/roaming".utf8),
                outputByteCount: 32
            )
        } else {
            seed = SymmetricKey(data: SHA256.hash(data: Data((Self.prefix + "seed/" + token).utf8)))
        }
        self.init(deviceID: deviceID, streamSeed: seed)
    }

    /// Reuse only the directional message format. Each transport supplies
    /// its own independently derived key, never a shared site credential.
    init(deviceID: UUID, streamSeed seed: SymmetricKey) {
        let salt = Data(deviceID.uuidString.lowercased().utf8)
        func key(_ label: String) -> SymmetricKey {
            HKDF<SHA256>.deriveKey(
                inputKeyMaterial: seed, salt: salt,
                info: Data((Self.prefix + label).utf8), outputByteCount: 32
            )
        }
        let host = key("host").withUnsafeBytes { Data($0) }
        route = SHA256.hash(data: host).map { String(format: "%02x", $0) }.joined()
        requestKey = key("request")
        responseKey = key("response")
    }

    private func associatedData(_ direction: String, id: String) -> Data {
        Data("\(Self.prefix)\(direction)/\(route)/\(id)".utf8)
    }

    // The production caller always leaves nonce nil so CryptoKit generates it.
    func seal(_ message: Data, id: String, nonce: AES.GCM.Nonce? = nil) throws -> String {
        guard let box = try? AES.GCM.seal(
            message, using: requestKey, nonce: nonce,
            authenticating: associatedData("request", id: id)
        ), let bytes = box.combined else { throw AgentError.identity }
        return bytes.base64EncodedString()
    }

    func open(_ encoded: String, id: String) throws -> Data {
        guard encoded.utf8.count <= 12 * 1_024 * 1_024,
              let bytes = Data(base64Encoded: encoded),
              let box = try? AES.GCM.SealedBox(combined: bytes),
              let message = try? AES.GCM.open(
                box, using: responseKey, authenticating: associatedData("response", id: id)
              ) else { throw AgentError.identity }
        return message
    }
}

private final class RelayDelegate: NSObject, URLSessionTaskDelegate, Sendable {
    // Keep system certificate validation. Never forward the site credential.
    func urlSession(
        _ session: URLSession, task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void
    ) {
        completionHandler(nil)
    }
}

struct RemoteRelay: Sendable {
    typealias Transport = @Sendable (URLRequest) async throws -> (Int, Data)

    private static let site = URL(string: "https://agentx-bridge-7f9cb3.nutmeg-poppy-5938.chatgpt.site")!
    static var siteHost: String { site.host ?? "" }
    private static let maxRequest = 5 * 1_024 * 1_024
    private let token: String
    private let access: String
    private let boxes: RelayBoxes

    private struct Message: Encodable {
        let token: String
        let method: String
        let path: String
        let body: Data
        let expires: Int
    }

    private struct Answer: Decodable {
        let status: Int
        let body: Data
    }

    init(deviceID: String, token: String, access: String, version: Int = 1) throws {
        guard version == 1 || version == 2 else { throw AgentError.incompatible }
        guard let uuid = UUID(uuidString: deviceID),
              Self.validCredential(access), Self.validCredential(token), access != token
        else { throw AgentError.credentials }
        self.access = access
        self.token = token
        boxes = RelayBoxes(deviceID: uuid, token: token, roamingAccess: version == 2 ? access : nil)
    }

    private static func validCredential(_ value: String) -> Bool {
        value.utf8.count == 43 && value.utf8.allSatisfy {
            (65...90).contains($0) || (97...122).contains($0) ||
            (48...57).contains($0) || $0 == 45 || $0 == 95
        }
    }

    static func configuration() -> URLSessionConfiguration {
        let config = URLSessionConfiguration.ephemeral
        // Unlike local, pinned connections, this uses the system proxy policy.
        config.allowsCellularAccess = true
        config.allowsExpensiveNetworkAccess = true
        config.allowsConstrainedNetworkAccess = true
        config.urlCredentialStorage = nil
        config.httpCookieStorage = nil
        config.httpShouldSetCookies = false
        config.urlCache = nil
        config.tlsMinimumSupportedProtocolVersion = .TLSv12
        config.timeoutIntervalForRequest = 12
        config.timeoutIntervalForResource = 18
        return config
    }

    private static func siteRequest(_ path: String, access: String?, body: Data? = nil) throws -> URLRequest {
        var request = URLRequest(url: site.appending(path: path), cachePolicy: .reloadIgnoringLocalCacheData)
        request.allowsCellularAccess = true
        request.allowsExpensiveNetworkAccess = true
        request.allowsConstrainedNetworkAccess = true
        request.httpShouldHandleCookies = false
        if let access {
            guard validCredential(access) else { throw AgentError.relayAuthorization }
            request.setValue("Bearer " + access, forHTTPHeaderField: "OAI-Sites-Authorization")
        }
        if let body {
            request.httpMethod = "POST"
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = body
        }
        return request
    }

    private static func transport(_ session: URLSession) -> Transport {
        { request in
            let (data, response) = try await session.data(for: request)
            guard let http = response as? HTTPURLResponse else { throw AgentError.network(.relayContent) }
            guard http.url == request.url else { throw AgentError.network(.relayRedirect) }
            return (http.statusCode, data)
        }
    }

    // A network switch may break a lookup. Never resend an envelope, even
    // when an acknowledgement is lost. A result lookup uses the original ID.
    private static func siteResponse(
        _ request: URLRequest, post: Transport
    ) async throws -> Data {
        let lookup = request.url?.path == "/v1/result"
        let probe = request.url?.path == "/health"
        let anonymous = request.value(forHTTPHeaderField: "OAI-Sites-Authorization") == nil
        var mayRetry = probe || lookup
        while true {
            try Task.checkCancellation()
            do {
                let (status, data) = try await post(request)
                try Task.checkCancellation()
                switch status {
                case 200 where data.isEmpty: throw AgentError.network(.relayContent)
                case 200: return data
                case 300...399: throw AgentError.network(.relayRedirect)
                case 403:
                    // The gateway can reject the connection before it even
                    // sees a sign-in attempt. Re-pairing cannot fix a 403.
                    throw AgentError.network(.relayBlocked)
                case 401:
                    // An anonymous health check reaches the private gateway
                    // without transmitting a device ID or either credential.
                    if probe && anonymous { return Data() }
                    throw AgentError.relayAuthorization
                case 407: throw AgentError.network(.relayProxy)
                case 408, 504: throw AgentError.network(.relayTimeout)
                case 410 where lookup: throw AgentError.relayNoReply
                case 413: throw AgentError.message("远程数据过大，请在同一网络下同步。")
                case 429, 500...599: throw AgentError.network(.relayBusy)
                default: throw AgentError.network(.relayContent)
                }
            } catch let error as URLError {
                try Task.checkCancellation()
                let reason = AgentError.transport(error, relay: true)
                switch reason {
                case .network(.interrupted), .network(.disconnected), .network(.relayUnreachable):
                    guard mayRetry else { throw reason }
                    mayRetry = false
                    try await Task.sleep(for: .milliseconds(400))
                default: throw reason
                }
            }
        }
    }

    static func checkNetwork() async throws {
        try await checkSite(access: nil)
    }

    static func checkAccess(_ access: String) async throws {
        try await checkSite(access: access)
    }

    private static func checkSite(access: String?) async throws {
        let session = URLSession(configuration: configuration(), delegate: RelayDelegate(), delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        try await probe(access: access, post: transport(session))
    }

    static func probe(access: String?, post: Transport) async throws {
        struct Health: Decodable { let service: String; let version: Int }
        let request = try siteRequest("health", access: access)
        let data = try await siteResponse(request, post: post)
        if access == nil && data.isEmpty { return }
        guard let health = try? JSONDecoder().decode(Health.self, from: data),
              health.service == "AgentX", health.version == 1 else {
            throw AgentError.network(.relayContent)
        }
    }

    static func permits(_ path: String, method: String) -> Bool {
        switch (method, path) {
        case ("GET", "/v1/state"), ("GET", "/v1/update"), ("POST", "/v1/update"),
             ("POST", "/v1/refresh"), ("DELETE", "/v1/pair"):
            return true
        default: break
        }
        let parts = path.split(separator: "/", omittingEmptySubsequences: false)
        guard parts.count == 5, parts[0].isEmpty, parts[1] == "v1" else { return false }
        // Mirror the Windows relay's strict project and task identifiers.
        let id = String(parts[3])
        switch (method, parts[2], parts[4]) {
        case ("PUT", "projects", "config"), ("POST", "projects", "tasks"):
            return id.utf8.count == 24 && id.utf8.allSatisfy {
                (48...57).contains($0) || (97...102).contains($0)
            }
        case ("POST", "tasks", "decision"), ("GET", "tasks", "team"):
            guard let uuid = UUID(uuidString: id), uuid.uuidString.lowercased() == id else { return false }
            return (uuid.uuid.6 >> 4) == 4 && (uuid.uuid.8 >> 6) == 2
        default: return false
        }
    }

    func request(_ path: String, method: String = "GET", body: Data? = nil) async throws -> Data {
        let session = URLSession(configuration: Self.configuration(), delegate: RelayDelegate(), delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        return try await exchange(path, method: method, body: body, id: UUID().uuidString.lowercased(),
                                  post: Self.transport(session))
    }

    // A single send, including on a timeout or lost acknowledgement. Only
    // result lookups may repeat, always carrying the same message ID.
    func exchange(
        _ path: String, method: String, body: Data?, id: String,
        timeout: Duration? = nil, post: @escaping Transport
    ) async throws -> Data {
        try Task.checkCancellation()
        let budget = timeout ?? .seconds(AgentAPI.timeout(for: path, method: method) + 18)
        let deadline = ContinuousClock().now.advanced(by: budget)
        guard Self.permits(path, method: method) else { throw AgentError.invalidResponse }
        guard (body?.count ?? 0) <= Self.maxRequest else {
            throw AgentError.message("请求过大，请缩短内容后再试。")
        }
        let message = Message(token: token, method: method, path: path, body: body ?? Data(),
                              expires: Int(Date.now.timeIntervalSince1970) + 45)
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.withoutEscapingSlashes]
        let box = try boxes.seal(encoder.encode(message), id: id)
        guard box.utf8.count <= Self.maxRequest else {
            throw AgentError.message("请求过大，请缩短内容后再试。")
        }

        let send = try Self.siteRequest("v1/send", access: access,
                                        body: encoder.encode(["route": boxes.route, "id": id, "box": box]))
        let ack = try await Self.siteResponse(send, post: post)
        guard (try? JSONDecoder().decode([String: Bool].self, from: ack))?["ok"] == true else {
            throw AgentError.network(.relayContent)
        }
        let lookup = try Self.siteRequest("v1/result", access: access,
                                          body: encoder.encode(["route": boxes.route, "id": id]))
        // Only the gateway acknowledged delivery. Report an unanswered
        // message separately from an unreachable gateway or invalid access.
        return try await withThrowingTaskGroup(of: Data.self) { group in
            group.addTask { try await poll(lookup, id: id, post: post) }
            group.addTask {
                try await Task.sleep(until: deadline, clock: .continuous)
                throw AgentError.relayNoReply
            }
            defer { group.cancelAll() }
            guard let data = try await group.next() else { throw AgentError.relayNoReply }
            return data
        }
    }

    private func poll(_ request: URLRequest, id: String, post: Transport) async throws -> Data {
        let decoder = JSONDecoder()
        while true {
            try await Task.sleep(for: .milliseconds(Int.random(in: 650...1_000)))
            let data = try await Self.siteResponse(request, post: post)
            guard data.count <= 12 * 1_024 * 1_024 + 256,
                  let result = try? decoder.decode([String: String].self, from: data)
            else { throw AgentError.network(.relayContent) }
            if result.isEmpty { continue }
            guard let encoded = result["box"] else { throw AgentError.network(.relayContent) }
            let message = try boxes.open(encoded, id: id)
            guard let answer = try? decoder.decode(Answer.self, from: message),
                  (200...599).contains(answer.status) else { throw AgentError.invalidResponse }
            guard (200..<300).contains(answer.status) else {
                struct Failure: Decodable { let error: String }
                let error = try? decoder.decode(Failure.self, from: answer.body)
                throw AgentError.rejected(answer.status, error?.error ?? "")
            }
            return answer.body
        }
    }
}
