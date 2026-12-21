import Foundation

// Wire names follow docs/protocol.md. States and capability IDs are strings
// so an older client can still display an unfamiliar state without approving it.
struct Snapshot: Codable, Hashable, Sendable {
    var deviceId: String
    var name: String
    var version: String
    var protocolVersion: Int
    var updatedAt: Int
    var harnesses: [Harness]
    var projects: [Project]
    var tasks: [WorkItem]
    var usage: [Usage]
    var urls: [String]? = nil
}

struct Harness: Codable, Hashable, Identifiable, Sendable {
    var id: String
    var name: String
    var version: String
    var auth: String
    var models: [HarnessModel]
    var efforts: [String]
    var canRun: Bool
    var reason: String
}

struct HarnessModel: Codable, Hashable, Identifiable, Sendable {
    var id: String
    var efforts: [String]
}

struct Project: Codable, Hashable, Identifiable, Sendable {
    var id: String
    var name: String
    var path: String
    var harnesses: [String]
    var updatedAt: Int
    var config: Config?
}

struct Config: Codable, Hashable, Sendable {
    var lead: RoleBinding
    var supervisors: [RoleBinding]
    var executors: [RoleBinding]
    var scout: RoleBinding
    var minutes: Int
    var schedule: Schedule
}

struct RoleBinding: Codable, Hashable, Sendable {
    var harness: String
    var model: String
    var effort: String
}

struct Schedule: Codable, Hashable, Sendable {
    var unit: String
    var every: Int
}

struct WorkItem: Codable, Hashable, Identifiable, Sendable {
    var id: String
    var projectId: String
    var goal: String
    var phase: String
    var plan: String
    var report: String
    var revision: Int
    var updatedAt: Int
    var createdAt: Int
    var round: Int
}

struct Usage: Codable, Hashable, Identifiable, Sendable {
    var harness: String
    var label: String
    var usedPercent: Double?
    var resetsAt: Int?
    var tokens: Int?
    var cost: Double?
    var detail: String

    var id: String { harness + "/" + label + "/" + detail }
}

struct PairedDevice: Codable, Hashable, Identifiable, Sendable {
    var id: String
    var name: String
    var urls: [String]
    var fingerprint: String
}

struct NotificationRoute: Hashable, Sendable {
    let deviceID: String
    let taskID: String
}

struct ServiceUpdate: Codable, Hashable, Sendable {
    var version: String
    var available: Bool
}
