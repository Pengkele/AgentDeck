import CryptoKit
import Foundation

/// Only the native app and the paired computer possess these keys. The relay
/// receives a route, a random message ID and authenticated ciphertext.
struct RelayBoxes: Sendable {
    private static let prefix = "AgentX/relay/v1/"
    private let requestKey: SymmetricKey
    private let responseKey: SymmetricKey
    let route: String

    init(deviceID: UUID, token: String) {
        let seed = SHA256.hash(data: Data((Self.prefix + "seed/" + token).utf8))
        let salt = Data(deviceID.uuidString.lowercased().utf8)
        func key(_ label: String) -> SymmetricKey {
            HKDF<SHA256>.deriveKey(
                inputKeyMaterial: SymmetricKey(data: seed), salt: salt,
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
    private static let site = URL(string: "https://agentx-bridge-7f9cb3.nutmeg-poppy-5938.chatgpt.site")!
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

    init(deviceID: String, token: String, access: String) throws {
        guard let uuid = UUID(uuidString: deviceID),
              Self.validCredential(access), Self.validCredential(token), access != token
        else { throw AgentError.credentials }
        self.access = access
        self.token = token
        boxes = RelayBoxes(deviceID: uuid, token: token)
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
        config.urlCredentialStorage = nil
        config.httpCookieStorage = nil
        config.httpShouldSetCookies = false
        config.urlCache = nil
        config.tlsMinimumSupportedProtocolVersion = .TLSv12
        config.timeoutIntervalForRequest = 12
        config.timeoutIntervalForResource = 18
        return config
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
        case ("POST", "tasks", "decision"):
            guard let uuid = UUID(uuidString: id), uuid.uuidString.lowercased() == id else { return false }
            return (uuid.uuid.6 >> 4) == 4 && (uuid.uuid.8 >> 6) == 2
        default: return false
        }
    }

    func request(_ path: String, method: String = "GET", body: Data? = nil) async throws -> Data {
        let session = URLSession(configuration: Self.configuration(), delegate: RelayDelegate(), delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        let budget = AgentAPI.timeout(for: path, method: method) + 18
        return try await withThrowingTaskGroup(of: Data.self) { group in
            group.addTask {
                try await exchange(path, method: method, body: body, id: UUID().uuidString.lowercased()) { req in
                    do {
                        let (data, response) = try await session.data(for: req)
                        guard let http = response as? HTTPURLResponse, http.url == req.url else {
                            throw AgentError.invalidResponse
                        }
                        return (http.statusCode, data)
                    } catch let error as URLError {
                        try Task.checkCancellation()
                        switch error.code {
                        case .serverCertificateUntrusted, .serverCertificateHasBadDate,
                             .serverCertificateHasUnknownRoot, .serverCertificateNotYetValid,
                             .secureConnectionFailed: throw AgentError.identity
                        default: throw AgentError.offline
                        }
                    }
                }
            }
            group.addTask {
                try await Task.sleep(for: .seconds(budget))
                throw AgentError.offline
            }
            defer { group.cancelAll() }
            guard let data = try await group.next() else { throw AgentError.offline }
            return data
        }
    }

    // A single send, including on a timeout or lost acknowledgement. Only
    // result lookups may repeat, always carrying the same message ID.
    func exchange(
        _ path: String, method: String, body: Data?, id: String,
        post: @Sendable (URLRequest) async throws -> (Int, Data)
    ) async throws -> Data {
        try Task.checkCancellation()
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

        func submit(_ box: String?) async throws -> Data {
            let url = Self.site.appending(path: box == nil ? "v1/result" : "v1/send")
            var req = URLRequest(url: url)
            req.httpMethod = "POST"
            req.allowsCellularAccess = true
            req.httpShouldHandleCookies = false
            req.setValue("Bearer " + access, forHTTPHeaderField: "OAI-Sites-Authorization")
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            var envelope = ["route": boxes.route, "id": id]
            envelope["box"] = box
            req.httpBody = try encoder.encode(envelope)
            try Task.checkCancellation()
            let (status, data) = try await post(req)
            switch status {
            case 200: return data
            case 401, 403: throw AgentError.message("远程连接授权失效，请在同一网络下重新开启。")
            case 408, 410, 429, 500...599: throw AgentError.offline
            case 413: throw AgentError.message("远程数据过大，请在同一网络下同步。")
            default: throw AgentError.invalidResponse
            }
        }
        let ack = try await submit(box)
        let decoder = JSONDecoder()
        guard (try? decoder.decode([String: Bool].self, from: ack))?["ok"] == true else {
            throw AgentError.invalidResponse
        }
        while true {
            try await Task.sleep(for: .milliseconds(Int.random(in: 650...1_000)))
            let data = try await submit(nil)
            guard data.count <= 12 * 1_024 * 1_024 + 256,
                  let result = try? decoder.decode([String: String].self, from: data)
            else { throw AgentError.invalidResponse }
            if result.isEmpty { continue }
            guard let encoded = result["box"] else { throw AgentError.invalidResponse }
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
