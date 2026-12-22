import Foundation

struct AgentMember: Codable, Hashable, Sendable, Identifiable {
    var role: String
    var number: Int
    var title: String
    var harness: String
    var model: String
    var effort: String
    var state: String
    var step: String
    var detail: String
    var calls: Int
    var elapsedSeconds: Int
    var startedAt: Int? = nil
    var updatedAt: Int? = nil
    var tokens: Int? = nil
    var passedChecks: Int? = nil
    var totalChecks: Int? = nil
    var nickname: String? = nil
    var nameCategory: String? = nil
    var costume: Int? = nil

    var id: String { role + "-" + String(number) }
}

struct TaskTeam: Codable, Hashable, Sendable {
    var taskId: String
    var revision: Int
    var round: Int
    var phase: String
    var members: [AgentMember]

    private static let unsupported = AgentError.message("请先升级 Windows 服务，再查看成员状态。")

    // Activity and token counters can advance without changing the task's
    // revision. Only require the same task, project, round and workflow stage.
    static func validate(_ item: WorkItem, in snapshot: Snapshot, deviceID: String) throws {
        guard snapshot.deviceId == deviceID else { throw AgentError.identity }
        guard snapshot.protocolVersion == 1 else { throw AgentError.incompatible }
        guard let task = snapshot.tasks.first(where: { $0.id == item.id }),
              task.projectId == item.projectId, task.revision == item.revision,
              task.round == item.round, task.phase == item.phase else { throw AgentError.stale }
        // Older relay workers discard unrecognized requests without a reply.
        guard snapshot.version.compare("2.1.1", options: .numeric) != .orderedAscending else {
            throw unsupported
        }
    }

    static func read(
        for item: WorkItem, in snapshot: Snapshot, deviceID: String,
        get: @Sendable (String) async throws -> Data
    ) async throws -> Self {
        try Task.checkCancellation()
        try validate(item, in: snapshot, deviceID: deviceID)
        let path = "/v1/tasks/\(item.id)/team"
        // Enforce the same canonical UUIDv4 restriction on local requests.
        guard RemoteRelay.permits(path, method: "GET") else { throw AgentError.invalidResponse }
        let data: Data
        do {
            data = try await get(path)
        } catch AgentError.rejected(let status, _) where status == 405 || status == 501 {
            throw unsupported
        } catch AgentError.rejected(let status, _) where status == 404 || status == 409 {
            throw AgentError.stale
        }
        try Task.checkCancellation()
        guard let team = try? JSONDecoder().decode(Self.self, from: data) else {
            throw AgentError.invalidResponse
        }
        guard team.taskId == item.id, team.revision == item.revision,
              team.round == item.round, team.phase == item.phase else { throw AgentError.stale }
        var ids = Set<String>()
        for member in team.members {
            guard !member.role.isEmpty, member.number > 0, ids.insert(member.id).inserted,
                  member.calls >= 0, member.elapsedSeconds >= 0, (member.tokens ?? 0) >= 0,
                  (member.passedChecks ?? 0) >= 0, (member.totalChecks ?? 0) >= 0,
                  (member.passedChecks ?? 0) <= (member.totalChecks ?? Int.max) else {
                throw AgentError.invalidResponse
            }
        }
        try Task.checkCancellation()
        return team
    }
}
