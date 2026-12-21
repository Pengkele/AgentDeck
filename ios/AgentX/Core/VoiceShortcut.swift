import Combine
import Foundation
import UIKit

enum VoiceShortcutError: LocalizedError, Equatable {
    case invalidName, busy, unavailable, expired, failed, empty, tooLong

    var errorDescription: String? {
        switch self {
        case .invalidName: return "请输入要运行的快捷指令名称。"
        case .busy: return "已有快捷指令正在运行。"
        case .unavailable: return "无法打开快捷指令，请检查是否已安装。"
        case .expired: return "等待快捷指令超时，请重试。"
        case .failed: return "快捷指令运行失败，请检查名称和操作。"
        case .empty: return "快捷指令没有返回文字，请检查最后一步的输出。"
        case .tooLong: return "返回内容超过 8000 字，请缩短后重试。"
        }
    }
}

/// An invocation is kept only in memory. No draft, project data, clipboard
/// contents, account information or connection token is supplied to Shortcuts.
struct VoiceShortcutCall: Sendable {
    let launchURL: URL
    let expires: ContinuousClock.Instant
    let nonce: UUID

    init(name: String, now: ContinuousClock.Instant = ContinuousClock().now) throws {
        guard VoiceShortcutController.validName(name) else { throw VoiceShortcutError.invalidName }
        let id = UUID()
        let base = "agentx-voice://shortcuts/\(id.uuidString.lowercased())/"
        var parts = URLComponents()
        parts.scheme = "shortcuts"
        parts.host = "x-callback-url"
        parts.path = "/run-shortcut"
        let allowed = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~")
        let parameters = [
            ("name", name), ("x-success", base + "success"),
            ("x-cancel", base + "cancel"), ("x-error", base + "error")
        ]
        parts.percentEncodedQuery = try parameters.map { key, value -> String in
            guard let encoded = value.addingPercentEncoding(withAllowedCharacters: allowed)
            else { throw VoiceShortcutError.invalidName }
            return key + "=" + encoded
        }.joined(separator: "&")
        guard let url = parts.url else { throw VoiceShortcutError.invalidName }
        launchURL = url
        nonce = id
        expires = now.advanced(by: .seconds(180))
    }

    // nil means an unrelated or malformed URL. Do not consume the real call.
    func response(_ url: URL, now: ContinuousClock.Instant = ContinuousClock().now) -> Result<String, Error>? {
        guard url.absoluteString.utf8.count <= 100_000,
              let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              parts.scheme == "agentx-voice", parts.percentEncodedHost == "shortcuts",
              parts.user == nil, parts.password == nil, parts.port == nil, parts.fragment == nil
        else { return nil }
        let base = "/" + nonce.uuidString.lowercased() + "/"
        let path = parts.percentEncodedPath
        guard [base + "success", base + "cancel", base + "error"].contains(path) else { return nil }
        guard now < expires else { return .failure(VoiceShortcutError.expired) }
        let items = parts.queryItems ?? []
        if path == base + "cancel" {
            guard items.isEmpty else { return nil }
            return .failure(CancellationError())
        }
        if path == base + "error" {
            let fields = Set(items.map(\.name))
            guard fields.count == items.count,
                  fields.isSubset(of: ["errorMessage", "errorCode", "errorDomain"]) else { return nil }
            // Error strings from another app can contain sensitive text.
            return .failure(VoiceShortcutError.failed)
        }
        if items.isEmpty { return .failure(VoiceShortcutError.empty) }
        guard items.count == 1, items[0].name == "result" else { return nil }
        guard let text = items[0].value,
              !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              !text.utf8.contains(0) else { return .failure(VoiceShortcutError.empty) }
        guard text.unicodeScalars.count <= 8_000 else { return .failure(VoiceShortcutError.tooLong) }
        return .success(text)
    }
}

/// A result can only resume the editor that initiated a live call. It cannot
/// navigate, approve, launch a task or replace text in a different editor.
@MainActor
final class VoiceShortcutController: ObservableObject {
    typealias Open = @MainActor (URL) async -> Bool
    private static var active: VoiceShortcutController?
    private var pending: (call: VoiceShortcutCall, reply: CheckedContinuation<String, Error>)?
    private var timer: Task<Void, Never>?
    private var opening: Task<Void, Never>?
    private let open: Open
    @Published private(set) var isRunning = false

    init(open: @escaping Open = { url in await UIApplication.shared.open(url, options: [:]) }) {
        self.open = open
    }

    nonisolated static func validName(_ name: String) -> Bool {
        !name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty &&
            !name.unicodeScalars.contains {
                $0.properties.generalCategory == .control || CharacterSet.newlines.contains($0)
            }
    }

    func run(name: String) async throws -> String {
        try Task.checkCancellation()
        guard Self.active == nil else { throw VoiceShortcutError.busy }
        let call = try VoiceShortcutCall(name: name)
        let result: String = try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { reply in
                guard !Task.isCancelled else { reply.resume(throwing: CancellationError()); return }
                guard Self.active == nil else { reply.resume(throwing: VoiceShortcutError.busy); return }
                pending = (call, reply)
                Self.active = self
                isRunning = true
                timer = Task { [weak self] in
                    do { try await Task.sleep(until: call.expires, clock: ContinuousClock()) }
                    catch { return }
                    self?.finish(call.nonce, .failure(VoiceShortcutError.expired))
                }
                opening = Task { [weak self, open] in
                    guard !Task.isCancelled else { return }
                    if !(await open(call.launchURL)) {
                        self?.finish(call.nonce, .failure(VoiceShortcutError.unavailable))
                    }
                }
            }
        } onCancel: { [weak self] in
            Task { @MainActor in self?.finish(call.nonce, .failure(CancellationError())) }
        }
        try Task.checkCancellation()
        return result
    }

    func cancel() {
        guard let pending else { return }
        finish(pending.call.nonce, .failure(CancellationError()))
    }

    @discardableResult
    static func handle(_ url: URL) -> Bool {
        guard let active, let call = active.pending?.call, let response = call.response(url) else {
            return false
        }
        active.finish(call.nonce, response)
        return true
    }

    private func finish(_ nonce: UUID, _ result: Result<String, Error>) {
        guard let pending, pending.call.nonce == nonce else { return }
        self.pending = nil
        Self.active = nil
        timer?.cancel()
        timer = nil
        opening?.cancel()
        opening = nil
        isRunning = false
        pending.reply.resume(with: result)
    }
}
