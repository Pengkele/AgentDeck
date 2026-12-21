import Foundation

// Only counters and short display labels cross the extension boundary.
// Never add pairing secrets, task text, model responses, paths or prompts.
struct WidgetUsage: Codable, Hashable, Identifiable, Sendable {
    let id: String
    let name: String
    let detail: String
    let remaining: Double?
    var tokens: Int? = nil
    var cost: Double? = nil
}

struct WidgetActivity: Codable, Hashable, Sendable {
    let project: String
    let phase: String
    let role: String
    let number: Int
    let count: Int
    let title: String
    let harness: String
    let step: String
    let round: Int
    let startedAt: Int
    var tokens: Int? = nil
    var pinned: Bool? = nil
}

struct WidgetSnapshot: Codable, Hashable, Sendable {
    let updatedAt: Date
    let deviceName: String
    let decisions: Int
    let running: Int
    let usage: [WidgetUsage]
    // Additive fields keep snapshots written by earlier builds decodable.
    var activity: WidgetActivity? = nil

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
