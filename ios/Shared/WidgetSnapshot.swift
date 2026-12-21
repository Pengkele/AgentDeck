import Foundation

// Only aggregate counters and usage belong in the shared container.
// No pairing details, task text or file paths cross the extension boundary.
struct WidgetUsage: Codable, Hashable, Identifiable, Sendable {
    let id: String
    let name: String
    let detail: String
    let remaining: Double?
}

struct WidgetSnapshot: Codable, Hashable, Sendable {
    let updatedAt: Date
    let deviceName: String
    let decisions: Int
    let running: Int
    let usage: [WidgetUsage]

    private static var url: URL? {
        #if SHARED_WIDGETS
        return FileManager.default.containerURL(
            forSecurityApplicationGroupIdentifier: "group.com.pengkele.agentdeck.native"
        )?.appendingPathComponent("agentx-usage-v1.json")
        #else
        return nil
        #endif
    }

    static func load() -> WidgetSnapshot? {
        guard let url, let data = try? Data(contentsOf: url) else { return nil }
        return try? JSONDecoder().decode(Self.self, from: data)
    }

    func save() {
        guard let url = Self.url, let data = try? JSONEncoder().encode(self) else { return }
        try? data.write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
    }

    static func clear() {
        guard let url else { return }
        try? FileManager.default.removeItem(at: url)
    }
}
