import CryptoKit
import Foundation
import Security

enum AgentError: LocalizedError {
    case invalidCode, identity, offline, incompatible, noDevice, credentials, stale, invalidResponse
    case rejected(Int, String)
    case message(String)

    var errorDescription: String? {
        switch self {
        case .invalidCode: return "请扫描 Windows 服务显示的配对码。"
        case .identity: return "电脑身份验证失败，请核对配对码。"
        case .offline: return "暂时无法连接电脑，请检查网络和 Windows 服务。"
        case .incompatible: return "服务协议版本不兼容，请更新 AgentX。"
        case .noDevice: return "请先连接电脑。"
        case .credentials: return "无法访问设备凭据，请解锁 iPhone 后再试。"
        case .stale: return "任务状态有变化，请刷新后再操作。"
        case .invalidResponse: return "无法读取服务返回的数据，请检查服务版本。"
        case .rejected(let status, let detail):
            if !detail.isEmpty { return detail }
            if status == 401 { return "授权已失效，请重新配对。" }
            if status == 409 { return "任务状态有变化，请刷新后再操作。" }
            return "服务拒绝了这次操作（\(status)）。"
        case .message(let text): return text
        }
    }
}

struct PairingCode: Decodable, Sendable {
    let version: Int
    let deviceId: String
    let name: String
    let urls: [String]
    let fingerprint: String
    let code: String

    static func parse(_ text: String) throws -> PairingCode {
        guard text.utf8.count <= 16_384,
              let value = try? JSONDecoder().decode(Self.self, from: Data(text.utf8)),
              UUID(uuidString: value.deviceId) != nil,
              !value.code.isEmpty, !value.name.isEmpty,
              (1...32).contains(value.urls.count) else { throw AgentError.invalidCode }
        guard value.version == 1 else { throw AgentError.incompatible }
        for url in value.urls {
            _ = try AgentAPI(baseURL: url, fingerprint: value.fingerprint)
        }
        return value
    }
}

// Each session handles precisely one origin and one pinned leaf certificate.
// No redirect, system credential or cookie may forward a pairing secret.
private final class DeviceTrust: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    let host: String
    let fingerprint: String

    init(host: String, fingerprint: String) {
        self.host = host
        self.fingerprint = fingerprint
    }

    private func normalized(_ value: String) -> String {
        value.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "[]."))
    }

    func urlSession(
        _ session: URLSession, didReceive challenge: URLAuthenticationChallenge,
        completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void
    ) {
        let space = challenge.protectionSpace
        guard space.authenticationMethod == NSURLAuthenticationMethodServerTrust,
              normalized(space.host) == normalized(host),
              let trust = space.serverTrust,
              let chain = SecTrustCopyCertificateChain(trust) as? [SecCertificate],
              let leaf = chain.first else {
            completionHandler(.cancelAuthenticationChallenge, nil)
            return
        }
        let digest = SHA256.hash(data: SecCertificateCopyData(leaf) as Data)
        let actual = digest.map { String(format: "%02x", $0) }.joined()
        guard actual == fingerprint else {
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

struct AgentAPI: Sendable {
    let baseURL: String
    let fingerprint: String
    private let host: String

    init(baseURL: String, fingerprint: String) throws {
        guard let parts = URLComponents(string: baseURL),
              parts.scheme?.lowercased() == "https",
              let host = parts.host, Self.isPrivate(host), parts.url != nil,
              parts.user == nil, parts.password == nil,
              parts.query == nil, parts.fragment == nil,
              parts.path.isEmpty || parts.path == "/",
              (1...65535).contains(parts.port ?? 443),
              fingerprint.utf8.count == 64,
              fingerprint.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) })
        else { throw AgentError.invalidCode }
        self.baseURL = baseURL.hasSuffix("/") ? String(baseURL.dropLast()) : baseURL
        self.fingerprint = fingerprint
        self.host = host
    }

    private static func isPrivate(_ host: String) -> Bool {
        if host.lowercased().hasSuffix(".local") {
            let labels = host.dropLast(6).split(separator: ".", omittingEmptySubsequences: false)
            return !labels.isEmpty && labels.allSatisfy { label in
                (1...63).contains(label.count) && label.allSatisfy {
                    $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "-")
                }
            }
        }
        let parts = host.split(separator: ".", omittingEmptySubsequences: false)
        guard parts.count == 4 else { return false }
        let octets = parts.compactMap { UInt8($0) }
        guard octets.count == 4, octets.map({ String($0) }).joined(separator: ".") == host
        else { return false }
        #if DEBUG && targetEnvironment(simulator)
        if host == "127.0.0.1" { return true }
        #endif
        let (first, second) = (octets[0], octets[1])
        return first == 10 || (first == 172 && (16...31).contains(second)) ||
            (first == 192 && second == 168) || (first == 100 && (64...127).contains(second))
    }

    static func timeout(for path: String, method: String) -> TimeInterval {
        switch path {
        case "/v1/update": return method == "POST" ? 195 : 16
        case "/v1/refresh": return 40
        case "/v1/remote": return 22
        default: return 10
        }
    }

    // Reserved to already validated, pinned private endpoints. Do not reuse
    // this configuration for a relay: its HTTPS session uses system proxies.
    static func directConfiguration(timeout: TimeInterval) -> URLSessionConfiguration {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.connectionProxyDictionary = [
            "HTTPEnable": false, "HTTPSEnable": false, "SOCKSEnable": false,
            "ProxyAutoConfigEnable": false, "ProxyAutoDiscoveryEnable": false
        ]
        configuration.urlCredentialStorage = nil
        configuration.httpShouldSetCookies = false
        configuration.httpCookieStorage = nil
        configuration.urlCache = nil
        configuration.tlsMinimumSupportedProtocolVersion = .TLSv12
        configuration.timeoutIntervalForRequest = timeout
        configuration.timeoutIntervalForResource = timeout + 2
        return configuration
    }

    func request(
        _ path: String, method: String = "GET", token: String? = nil, body: Data? = nil
    ) async throws -> Data {
        guard path.hasPrefix("/v1/"),
              path.utf8.allSatisfy({ ascii in
                  (48...57).contains(ascii) || (65...90).contains(ascii) ||
                  (97...122).contains(ascii) || [45, 47, 95].contains(ascii)
              }),
              let url = URL(string: baseURL + path) else { throw AgentError.invalidResponse }
        try Task.checkCancellation()
        let timeout = Self.timeout(for: path, method: method)
        let configuration = Self.directConfiguration(timeout: timeout)
        let session = URLSession(
            configuration: configuration,
            delegate: DeviceTrust(host: host, fingerprint: fingerprint), delegateQueue: nil
        )
        defer { session.finishTasksAndInvalidate() }
        var request = URLRequest(url: url)
        request.timeoutInterval = timeout
        request.httpMethod = method
        request.httpBody = body
        if body != nil { request.setValue("application/json", forHTTPHeaderField: "Content-Type") }
        if let token { request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization") }
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: request)
        } catch let error as URLError {
            try Task.checkCancellation()
            switch error.code {
            case .cancelled, .serverCertificateUntrusted, .serverCertificateHasBadDate,
                 .serverCertificateHasUnknownRoot, .userCancelledAuthentication,
                 .secureConnectionFailed, .serverCertificateNotYetValid:
                throw AgentError.identity
            default: throw AgentError.offline
            }
        }
        guard let http = response as? HTTPURLResponse else { throw AgentError.invalidResponse }
        guard (200..<300).contains(http.statusCode) else {
            struct Failure: Decodable { let error: String }
            let failure = try? JSONDecoder().decode(Failure.self, from: data)
            throw AgentError.rejected(http.statusCode, failure?.error ?? "")
        }
        return data
    }

    static func preferred(_ entry: DeviceCredential) throws -> Self {
        guard let first = entry.device.urls.first else { throw AgentError.invalidCode }
        return try Self(baseURL: first, fingerprint: entry.device.fingerprint)
    }

    // Re-resolve the paired Bonjour identity only after the saved private
    // routes fail. Never try a second route when an authenticated PC rejected
    // this token. A redirected or invalid response isn't a successful probe.
    static func localState(_ entry: DeviceCredential, connected: Bool) async throws -> (AgentAPI, Data) {
        let first = try preferred(entry)
        let device = entry.device
        let multiRoute = !connected && device.urls.count > 1
        do {
            let api: AgentAPI
            if multiRoute {
                api = try await reachable(urls: device.urls, pin: device.fingerprint)
            } else {
                api = first
            }
            return (api, try await api.request("/v1/state", token: entry.token))
        } catch let error as AgentError {
            try Task.checkCancellation()
            switch error {
            case .offline, .identity: break
            default: throw error
            }
            var urls: Set<String> = multiRoute ? [] : Set(device.urls.dropFirst())
            if let local = await BonjourLookup().endpoint(for: device.id) { urls.insert(local) }
            try Task.checkCancellation()
            urls.remove(first.baseURL)
            guard !urls.isEmpty else { throw error }
            let api = try await reachable(urls: Array(urls), pin: device.fingerprint)
            return (api, try await api.request("/v1/state", token: entry.token))
        }
    }

    // Probe without credentials. Only one winner gets the one-time pairing
    // code; actions are never automatically replayed across alternate routes.
    static func reachable(urls: [String], pin: String) async throws -> Self {
        let outcome = await withTaskGroup(of: Result<Self, AgentError>.self) { group in
            for url in Set(urls) {
                group.addTask {
                    do {
                        let api = try AgentAPI(baseURL: url, fingerprint: pin)
                        do {
                            _ = try await api.request("/v1/state")
                        } catch AgentError.rejected(401, _) {
                            return .success(api)
                        }
                    } catch AgentError.identity { return .failure(.identity) }
                    catch { return .failure(.offline) }
                    return .failure(.invalidResponse)
                }
            }
            var failure = AgentError.offline
            for await attempt in group {
                switch attempt {
                case .success:
                    group.cancelAll()
                    return attempt
                case .failure(.identity): failure = .identity
                default: break
                }
            }
            return .failure(failure)
        }
        try Task.checkCancellation()
        return try outcome.get()
    }
}
