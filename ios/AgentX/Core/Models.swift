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
    var teamVersion: Int? = nil
    var remote: RemoteState? = nil
    var gitVersion: Int? = nil
}

struct RemoteState: Codable, Hashable, Sendable {
    var enabled: Bool
    var status: String
    var provisioned: Bool? = nil
    var autoDisabled: Bool? = nil
    var lastError: String? = nil
    var transportVersion: Int? = nil
    var streamEnabled: Bool? = nil
    var streamStatus: String? = nil
}

enum ConnectionMode: String, Codable, CaseIterable, Identifiable, Sendable {
    case automatic = "auto"
    case local
    case relay

    var id: String { rawValue }
    var title: String {
        switch self {
        case .automatic: return "自动"
        case .local: return "仅本地"
        case .relay: return "仅中继"
        }
    }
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
    var gitRepository: String? = nil
}

struct Config: Codable, Hashable, Sendable {
    var lead: RoleBinding
    var supervisors: [RoleBinding]
    var executors: [RoleBinding]
    var scout: RoleBinding
    var minutes: Int
    var schedule: Schedule
    var coLeads: [RoleBinding]? = nil
    var additionalScouts: [RoleBinding]? = nil
    var acceptors: [RoleBinding]? = nil
    var gitDelivery: GitPolicy? = nil
    var interpreter: RoleBinding? = nil

    // Windows 2.0 accepts exactly the original six team keys and three role
    // keys. Empty extension fields are harmless, but never drop an actual
    // responsibility or team member because a host was rolled back.
    func encoded(for teamVersion: Int?, gitVersion: Int? = nil) throws -> Data {
        if interpreter != nil && (teamVersion ?? 1) < 3 {
            throw AgentError.message("请升级 Windows 服务后再配置翻译员。")
        }
        if gitDelivery != nil && ((gitVersion ?? 0) < 1 || (teamVersion ?? 1) < 2) {
            throw AgentError.message("请先升级 Windows 服务，再设置 Git 交付。")
        }
        if (teamVersion ?? 1) >= 2 {
            var team = self
            team.coLeads = coLeads ?? []
            team.additionalScouts = additionalScouts ?? []
            team.acceptors = acceptors ?? []
            let data = try JSONEncoder().encode(team)
            if (gitVersion ?? 0) >= 1 && gitDelivery == nil {
                // Distinguish an explicit opt-out from an older client which
                // does not understand the project policy and omits the key.
                guard var value = try JSONSerialization.jsonObject(with: data) as? [String: Any]
                else { throw AgentError.invalidResponse }
                value["gitDelivery"] = NSNull()
                return try JSONSerialization.data(withJSONObject: value)
            }
            return data
        }
        let legacyMembers = [lead, scout] + supervisors + executors
        let extended = [coLeads, additionalScouts, acceptors].contains { $0?.isEmpty == false }
        guard !extended, !legacyMembers.contains(where: { member in
            [member.title, member.instructions].contains {
                $0?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false
            }
        }) else {
            throw AgentError.message("请先升级 Windows 服务，再保存自定义团队。")
        }
        func legacy(_ member: RoleBinding) -> RoleBinding {
            RoleBinding(harness: member.harness, model: member.model, effort: member.effort)
        }
        let team = Config(lead: legacy(lead), supervisors: supervisors.map(legacy),
                          executors: executors.map(legacy), scout: legacy(scout),
                          minutes: minutes, schedule: schedule)
        return try JSONEncoder().encode(team)
    }
}

struct RoleBinding: Codable, Hashable, Sendable {
    var harness: String
    var model: String
    var effort: String
    var title: String? = nil
    var instructions: String? = nil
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
    var activity: TaskActivity? = nil
    var tokens: Int? = nil
    var tokenBreakdown: [TaskTokenUsage]? = nil
    var delivery: GitDelivery? = nil
    var brief: DecisionBrief? = nil
    var reviewPass: Int? = nil
    var recovery: TaskRecovery? = nil

    // Only the host can offer recovery. Never infer permission from a stale
    // report, or mistake a scheduled retry for a new decision.
    var currentRecovery: TaskRecovery? {
        switch phase {
        case "recovering", "internal_hold", "failed": return recovery
        default: return nil
        }
    }

    var needsAction: Bool {
        if phase == "recovering" { return false }
        if canResume { return true }
        return ["awaiting_plan", "awaiting_result", "failed", "delivery_failed"].contains(phase)
    }

    var canResume: Bool {
        guard let recovery = currentRecovery, recovery.canResume else { return false }
        return ["research", "planning", "executing", "verifying"].contains(recovery.stage)
    }

    var closed: Bool { ["completed", "cancelled"].contains(phase) }
}

struct TaskRecovery: Codable, Hashable, Sendable {
    var stage: String
    var reason: String
    var retryAt: Int?
    var canResume: Bool
    var needsTime: Bool

    var stageLabel: String {
        switch stage {
        case "research": return "前沿调研"
        case "planning": return "制定方案"
        case "executing": return "执行方案"
        case "verifying": return "测试验收"
        case "delivering": return "代码交付"
        case "merging": return "合并到 dev"
        default: return "当前任务"
        }
    }

    var retryDate: Date? {
        retryAt.map { Date(timeIntervalSince1970: TimeInterval($0)) }
    }
}

struct TaskTokenUsage: Codable, Hashable, Sendable {
    var role: String
    var number: Int
    var harness: String
    var model: String
    var tokens: Int
    var calls: Int
    var nickname: String? = nil
}

struct TaskActivity: Codable, Hashable, Sendable {
    var role: String
    var number: Int
    var count: Int
    var title: String
    var harness: String
    var step: String
    var round: Int
    var startedAt: Int
    var nickname: String? = nil

    var roleLabel: String {
        switch role {
        case "lead": return number > 1 ? "协同负责人" : "负责人"
        case "scout": return "调研"
        case "supervisor": return "监督"
        case "executor": return "执行"
        case "acceptor": return "验收"
        case "interpreter": return "翻译员"
        default: return "成员"
        }
    }

    var stepLabel: String {
        switch step {
        case "survey": return "前沿调研"
        case "synthesize": return "汇总方向"
        case "screen": return "评估立项"
        case "draft": return "制定方案"
        case "review": return "审核方案"
        case "execute": return "执行方案"
        case "resolve": return "协调问题"
        case "inspect": return "核对已完成的工作"
        case "reconcile": return "协调分歧"
        case "verify": return "测试验收"
        case "rework": return "安排返工"
        case "report": return "总结反馈"
        case "interpret": return "整理决策简报"
        default: return "处理中"
        }
    }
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
