import Foundation

/// Resolve only an already paired service. Its address is an untrusted hint;
/// the saved certificate pin remains mandatory before authenticating.
@MainActor
final class BonjourLookup: NSObject, NetServiceDelegate {
    private var service: NetService?
    private var waiting: CheckedContinuation<String?, Never>?

    func endpoint(for deviceID: String) async -> String? {
        guard UUID(uuidString: deviceID) != nil, !Task.isCancelled else { return nil }
        let result: String? = await withTaskCancellationHandler {
            await withCheckedContinuation { reply in
                guard !Task.isCancelled else { reply.resume(returning: nil); return }
                waiting = reply
                let local = NetService(domain: "local.", type: "_agentx._tcp.", name: deviceID)
                service = local
                local.delegate = self
                local.resolve(withTimeout: 2.0)
            }
        } onCancel: {
            self.complete(nil)
        }
        // NetService's delegate is weak. Keep this lookup alive until delivery.
        withExtendedLifetime(self) {}
        return result
    }

    nonisolated func netServiceDidResolveAddress(_ sender: NetService) {
        guard let host = sender.hostName?.trimmingCharacters(in: CharacterSet(charactersIn: ".")),
              host.lowercased().hasSuffix(".local"), (1...65535).contains(sender.port)
        else { complete(nil); return }
        complete("https://\(host):\(sender.port)")
    }

    nonisolated func netService(_ sender: NetService, didNotResolve errorDict: [String: NSNumber]) {
        complete(nil)
    }

    nonisolated func netServiceDidStop(_ sender: NetService) {
        complete(nil)
    }

    private nonisolated func complete(_ url: String?) {
        Task { @MainActor in self.finish(url) }
    }

    private func finish(_ url: String?) {
        service?.delegate = nil
        service?.stop()
        service = nil
        waiting?.resume(returning: url)
        waiting = nil
    }
}
