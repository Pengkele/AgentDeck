import CryptoKit
import Foundation

/// Piping pairs one sender with one listener at a time. A device owns its
/// shared inbox only through the upload. Replies have unique independent URLs.
private actor StreamUploadQueue {
    static let shared = StreamUploadQueue()

    private struct Waiter {
        let id: UUID
        let continuation: CheckedContinuation<Void, Error>
    }

    // An empty array still means there is a current sender.
    private var waiters: [UUID: [Waiter]] = [:]

    func upload(for device: UUID, operation: @Sendable () async throws -> Void) async throws {
        let ticket = UUID()
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
                if Task.isCancelled {
                    continuation.resume(throwing: CancellationError())
                } else if waiters[device] == nil {
                    waiters[device] = []
                    continuation.resume()
                } else {
                    waiters[device]?.append(Waiter(id: ticket, continuation: continuation))
                }
            }
        } onCancel: {
            Task { await self.cancel(ticket, for: device) }
        }
        defer {
            if let next = waiters[device]?.first {
                waiters[device]?.removeFirst()
                next.continuation.resume()
            } else {
                waiters[device] = nil
            }
        }
        try Task.checkCancellation()
        try await operation()
    }

    private func cancel(_ ticket: UUID, for device: UUID) {
        guard let index = waiters[device]?.firstIndex(where: { $0.id == ticket }) else { return }
        waiters[device]?.remove(at: index).continuation.resume(throwing: CancellationError())
    }
}

/// An untrusted rendezvous carries authenticated ciphertext. Neither a
/// successful POST nor any text from the rendezvous can acknowledge a command.
struct StreamRelay: Sendable {
    struct Reply: Sendable {
        let status: Int
        let mimeType: String?
        let data: Data
    }
    typealias Transport = @Sendable (URLRequest) async throws -> Reply

    private static let site = URL(string: "https://ppng.io")!
    private static let maxRequest = 5 * 1_024 * 1_024
    private static let maxReply = 12 * 1_024 * 1_024 + 128
    private static let maxAcknowledgment = 16 * 1_024
    private let device: UUID
    private let token: String
    private let digest: SymmetricKey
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

    init(deviceID: String, token: String) throws {
        guard let uuid = UUID(uuidString: deviceID), DeviceConnection.validAccess(token) else {
            throw AgentError.credentials
        }
        let key = HKDF<SHA256>.deriveKey(
            inputKeyMaterial: SymmetricKey(data: SHA256.hash(data: Data(token.utf8))),
            salt: Data(uuid.uuidString.lowercased().utf8),
            info: Data("AgentX/relay/v2/stream/v1".utf8), outputByteCount: 32
        )
        self.device = uuid
        self.token = token
        digest = key
        boxes = RelayBoxes(deviceID: uuid, streamSeed: key)
    }

    private func endpoint(_ label: String, timeout: TimeInterval, upload: Data? = nil) -> URLRequest {
        let tag = HMAC<SHA256>.authenticationCode(
            for: Data(("AgentX/stream/v1/" + label).utf8), using: digest
        ).map { String(format: "%02x", $0) }.joined()
        var request = URLRequest(url: Self.site.appending(path: tag),
                                 cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: timeout)
        request.httpShouldHandleCookies = false
        request.allowsCellularAccess = true
        request.allowsExpensiveNetworkAccess = true
        request.allowsConstrainedNetworkAccess = true
        request.setValue("identity", forHTTPHeaderField: "Accept-Encoding")
        request.setValue("no-store", forHTTPHeaderField: "Cache-Control")
        if let upload {
            request.httpMethod = "POST"
            request.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
            request.httpBody = upload
        } else {
            request.setValue("application/octet-stream", forHTTPHeaderField: "Accept")
        }
        return request
    }

    func request(_ path: String, method: String = "GET", body: Data? = nil) async throws -> Data {
        try await exchange(path, method: method, body: body, id: UUID().uuidString.lowercased()) {
            try await Self.transmit($0)
        }
    }

    // Tests supply a deterministic clock and an isolated transport. The app
    // always chooses a fresh UUIDv4, which also authenticates the response.
    func exchange(
        _ path: String, method: String, body: Data?, id: String, now: Int? = nil,
        timeout: Duration? = nil, transport: @escaping Transport
    ) async throws -> Data {
        try Task.checkCancellation()
        guard RemoteRelay.permits(path, method: method), method != "GET" || body == nil,
              let uuid = UUID(uuidString: id), uuid.uuidString.lowercased() == id,
              (uuid.uuid.6 >> 4) == 4, (uuid.uuid.8 >> 6) == 2 else { throw AgentError.invalidResponse }
        guard (body?.count ?? 0) <= Self.maxRequest else {
            throw AgentError.message("请求过大，请缩短内容后再试。")
        }
        let operationTime = AgentAPI.timeout(for: path, method: method)
        let budget = timeout ?? .seconds(operationTime + 18)
        return try await withThrowingTaskGroup(of: Data.self) { group in
            group.addTask {
                try await StreamUploadQueue.shared.upload(for: device) {
                    // Delay computing the window and deadline until our turn.
                    let timestamp = now ?? Int(Date().timeIntervalSince1970)
                    let message = Message(token: token, method: method, path: path,
                                          body: body ?? Data(), expires: timestamp + 45)
                    let encoder = JSONEncoder()
                    encoder.outputFormatting = [.withoutEscapingSlashes]
                    let box = try boxes.seal(encoder.encode(message), id: id)
                    guard box.utf8.count <= Self.maxRequest else {
                        throw AgentError.message("请求过大，请缩短内容后再试。")
                    }
                    let payload = try encoder.encode(["id": id, "box": box])
                    let upload = endpoint("inbox/\(timestamp / 600)", timeout: 12, upload: payload)
                    _ = try await Self.receive(upload, transport: transport)
                }
                try Task.checkCancellation()
                let download = endpoint("reply/" + id, timeout: operationTime + 6)
                let data = try await Self.receive(download, transport: transport)
                return try decode(data, id: id, path: path)
            }
            group.addTask {
                try await Task.sleep(for: budget)
                throw AgentError.network(.streamTimeout)
            }
            defer { group.cancelAll() }
            guard let result = try await group.next() else { throw AgentError.network(.streamUnavailable) }
            try Task.checkCancellation()
            return result
        }
    }

    private func decode(_ data: Data, id: String, path: String) throws -> Data {
        let decoder = JSONDecoder()
        guard let envelope = try? decoder.decode([String: String].self, from: data),
              envelope.count == 1, let box = envelope["box"] else {
            throw AgentError.network(.streamUnavailable)
        }
        let verified = try boxes.open(box, id: id)
        guard let answer = try? decoder.decode(Answer.self, from: verified),
              (200...599).contains(answer.status) else { throw AgentError.invalidResponse }
        guard (200..<300).contains(answer.status) else {
            struct Failure: Decodable { let error: String }
            let detail = try? decoder.decode(Failure.self, from: answer.body)
            throw AgentError.rejected(answer.status, detail?.error ?? "")
        }
        if path == "/v1/state" {
            struct Header: Decodable { let deviceId: String }
            guard let header = try? decoder.decode(Header.self, from: answer.body),
                  header.deviceId == device.uuidString.lowercased() else { throw AgentError.identity }
        }
        return answer.body
    }

    private static func receive(_ request: URLRequest, transport: Transport) async throws -> Data {
        try Task.checkCancellation()
        let response: Reply
        do {
            response = try await transport(request)
        } catch {
            try Task.checkCancellation()
            if error is CancellationError { throw CancellationError() }
            if let failure = error as? URLError {
                let issue = AgentError.transport(failure, relay: true)
                switch issue {
                case .network(.relayTimeout): throw AgentError.network(.streamTimeout)
                case .network(.relayUnreachable): throw AgentError.network(.streamUnavailable)
                default: throw issue
                }
            }
            if let issue = error as? AgentError, case .network = issue { throw issue }
            throw AgentError.network(.streamUnavailable)
        }
        try Task.checkCancellation()
        switch response.status {
        case 200: break
        case 300...399: throw AgentError.network(.relayRedirect)
        case 407: throw AgentError.network(.relayProxy)
        case 408, 504: throw AgentError.network(.streamTimeout)
        default: throw AgentError.network(.streamUnavailable)
        }
        let uploading = request.httpMethod == "POST"
        guard !response.data.isEmpty, response.data.count <= (uploading ? maxAcknowledgment : maxReply),
              uploading ? String(data: response.data, encoding: .utf8) != nil
                        : response.mimeType?.lowercased() == "application/octet-stream"
        else { throw AgentError.network(.streamUnavailable) }
        return response.data
    }

    private static func transmit(_ request: URLRequest) async throws -> Reply {
        let config = RemoteRelay.configuration()
        config.httpAdditionalHeaders = nil
        config.timeoutIntervalForRequest = request.timeoutInterval
        config.timeoutIntervalForResource = request.timeoutInterval
        let limit = request.httpMethod == "POST" ? maxAcknowledgment : maxReply
        let (stream, sink) = AsyncThrowingStream<Reply, Error>.makeStream()
        let delegate = StreamReceiver(url: request.url, limit: limit, sink: sink)
        let session = URLSession(configuration: config, delegate: delegate, delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        try Task.checkCancellation()
        session.dataTask(with: request).resume()
        var iterator = stream.makeAsyncIterator()
        guard let reply = try await iterator.next() else {
            try Task.checkCancellation()
            throw AgentError.network(.streamUnavailable)
        }
        return reply
    }
}

/// URLSession's serial delegate queue owns the buffer. Bound chunked data as
/// well as Content-Length. The POST's initial progress text is not completion.
private final class StreamReceiver: NSObject, URLSessionDataDelegate, @unchecked Sendable {
    private let url: URL?
    private let limit: Int
    private let sink: AsyncThrowingStream<StreamRelay.Reply, Error>.Continuation
    private var response: HTTPURLResponse?
    private var buffer = Data()

    init(url: URL?, limit: Int, sink: AsyncThrowingStream<StreamRelay.Reply, Error>.Continuation) {
        self.url = url
        self.limit = limit
        self.sink = sink
    }

    func urlSession(
        _ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void
    ) {
        completionHandler(nil)
    }

    func urlSession(
        _ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
        completionHandler: @escaping (URLSession.ResponseDisposition) -> Void
    ) {
        guard let http = response as? HTTPURLResponse, http.url == url else {
            sink.finish(throwing: AgentError.network(.relayRedirect))
            completionHandler(.cancel)
            return
        }
        guard http.statusCode == 200 else {
            sink.yield(.init(status: http.statusCode, mimeType: nil, data: Data()))
            sink.finish()
            completionHandler(.cancel)
            return
        }
        guard http.expectedContentLength <= Int64(limit),
              (http.value(forHTTPHeaderField: "Content-Encoding") ?? "identity").lowercased() == "identity" else {
            sink.finish(throwing: AgentError.network(.streamUnavailable))
            completionHandler(.cancel)
            return
        }
        self.response = http
        completionHandler(.allow)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        guard data.count <= limit - buffer.count else {
            sink.finish(throwing: AgentError.network(.streamUnavailable))
            dataTask.cancel()
            return
        }
        buffer.append(data)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        if let error {
            sink.finish(throwing: error)
        } else if let response {
            sink.yield(.init(status: response.statusCode, mimeType: response.mimeType, data: buffer))
            sink.finish()
        } else {
            sink.finish(throwing: AgentError.network(.streamUnavailable))
        }
    }
}
